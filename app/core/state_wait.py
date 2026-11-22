"""状态驱动等待（v0.19）：wait_until(predicate, timeout) + 像素/窗口就绪谓词。

替代固定 ``sleep``：动作前等界面稳定/就绪，动作后等界面变化完成，用可观测
状态而不是猜时间。设计红线：

- **严格只读**：只抓屏（screen_mss 单 capture 线程）与 win32 只读查询；
  绝不移动鼠标、不点击、不切前台——对隐私账号窗口也可安全采样像素；
- **单调时钟**：所有超时用 time.monotonic()，不受系统时间调整影响；
- **指数退避**：轮询间隔按 backoff 递增到 max_interval，降低 CPU/抓屏压力；
- **诚实结果**：超时返回 ok=False + 最后观测，绝不把"不知道"写成"就绪"；
- **可审计**：每次等待写一条 ``wait_state`` 审计（trace_id 自动注入），
  含阶段/模式/耗时/帧数/超时参数，供事后解释"为什么等/为什么没等到"。

支持的模式：
- ``pixel_stable``：连续 N 帧画面差异低于阈值 → 页面渲染/动画已稳定；
- ``pixel_change``：画面相对基线出现显著变化 → 加载开始/字幕换行；
- ``window_ready``：IsWindow + Visible + 非最小化 + Enabled + 非无响应。

区域表达（三种，二选一）：
- ``region: [x, y, w, h]`` 屏幕物理像素；
- ``region_frac: [x, y, w, h]`` 相对目标窗口客户区（或显示器）的比例；
- 都不给 = 整个目标窗口客户区（有 hwnd）或整个显示器。
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import win32gui
from PIL import Image, ImageChops

from . import audit_sink, config, screen_mss

LOG = logging.getLogger("moray-ghost.state_wait")

MODES = ("pixel_stable", "pixel_change", "window_ready")

# 允许的键（白名单；拼错参数直接报错而不是静默忽略）
_SPEC_KEYS = frozenset({
    "mode", "timeout", "interval", "max_interval", "backoff",
    "stable_frames", "pixel_tol", "min_changed_px", "min_ratio", "min_mean",
    "thumb_max_side", "region", "region_frac", "monitor", "hwnd",
    "required", "audit",
})


class WaitSpecError(ValueError):
    """等待参数非法（配置错误，应在产生任何输入前拒绝）。"""


def parse_spec(raw: Any, phase: str = "wait") -> Dict[str, Any]:
    """规范化等待规格；非法抛 WaitSpecError。

    raw 可以是 dict / 模式字符串 / True（= 默认 pixel_stable）。
    """
    if raw is True:
        raw = {"mode": "pixel_stable"}
    elif isinstance(raw, str):
        raw = {"mode": raw}
    if not isinstance(raw, dict):
        raise WaitSpecError(phase + ": wait spec must be an object, got "
                            + type(raw).__name__)
    unknown = set(raw) - _SPEC_KEYS
    if unknown:
        raise WaitSpecError(phase + ": unknown wait spec keys: "
                            + repr(sorted(unknown)))
    mode = str(raw.get("mode") or "pixel_stable").strip().lower()
    if mode not in MODES:
        raise WaitSpecError(phase + ": mode must be one of " + repr(MODES)
                            + ", got " + repr(mode))

    def _num(key: str, default: float, low: float, high: float) -> float:
        try:
            value = float(raw.get(key, default))
        except (TypeError, ValueError) as exc:
            raise WaitSpecError(phase + ": " + key + " must be a number") from exc
        if not (low <= value <= high):
            raise WaitSpecError(phase + ": " + key + " out of range ["
                                + str(low) + ", " + str(high) + "]: " + str(value))
        return value

    timeout = _num("timeout", config.WAIT_TIMEOUT, 0.01, 120.0)
    interval = _num("interval", config.WAIT_INTERVAL, 0.01, 5.0)
    max_interval = _num("max_interval", config.WAIT_MAX_INTERVAL, 0.01, 10.0)
    if max_interval < interval:
        raise WaitSpecError(phase + ": max_interval must be >= interval")
    backoff = _num("backoff", config.WAIT_BACKOFF, 1.0, 4.0)
    stable_frames = int(_num("stable_frames", config.WAIT_STABLE_FRAMES, 1, 10))
    pixel_tol = int(_num("pixel_tol", config.WAIT_PIXEL_TOL, 0, 255))
    min_changed_px = int(_num("min_changed_px", config.WAIT_MIN_CHANGED_PX,
                              1, 100000))
    min_ratio = _num("min_ratio", 0.0008, 0.0, 1.0)
    min_mean = _num("min_mean", 0.35, 0.0, 255.0)
    thumb_max_side = int(_num("thumb_max_side", config.WAIT_THUMB_MAX_SIDE,
                              32, 1024))
    monitor = int(_num("monitor", 0, 0, 64))
    hwnd_raw = raw.get("hwnd")
    hwnd: Optional[int] = None
    if hwnd_raw not in (None, ""):
        try:
            hwnd = int(hwnd_raw)
        except (TypeError, ValueError) as exc:
            raise WaitSpecError(phase + ": hwnd must be an integer") from exc
        if hwnd <= 0:
            raise WaitSpecError(phase + ": hwnd must be positive")

    region = raw.get("region")
    region_frac = raw.get("region_frac")
    if region is not None and region_frac is not None:
        raise WaitSpecError(phase + ": use either region or region_frac")
    if region is not None:
        if (not isinstance(region, (list, tuple)) or len(region) != 4
                or not all(isinstance(v, (int, float)) for v in region)):
            raise WaitSpecError(phase + ": region must be [x, y, w, h] numbers")
        region = [int(v) for v in region]
        if region[2] <= 0 or region[3] <= 0:
            raise WaitSpecError(phase + ": region width/height must be positive")
    if region_frac is not None:
        if (not isinstance(region_frac, (list, tuple)) or len(region_frac) != 4
                or not all(isinstance(v, (int, float)) for v in region_frac)):
            raise WaitSpecError(phase + ": region_frac must be [x, y, w, h] "
                                "numbers in 0..1")
        region_frac = [max(0.0, min(1.0, float(v))) for v in region_frac]
        if region_frac[2] <= 0 or region_frac[3] <= 0:
            raise WaitSpecError(phase + ": region_frac width/height must be > 0")

    return {
        "mode": mode,
        "timeout": timeout,
        "interval": interval,
        "max_interval": max_interval,
        "backoff": backoff,
        "stable_frames": stable_frames,
        "pixel_tol": pixel_tol,
        "min_changed_px": min_changed_px,
        "min_ratio": min_ratio,
        "min_mean": min_mean,
        "thumb_max_side": thumb_max_side,
        "region": region,
        "region_frac": region_frac,
        "monitor": monitor,
        "hwnd": hwnd,
        "required": bool(raw.get("required", True)),
        "audit": bool(raw.get("audit", True)),
        "phase": str(phase),
    }


# ---------------------------------------------------------------------------
# 区域解析与抓屏（全部只读）
# ---------------------------------------------------------------------------

def _client_rect(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    """窗口客户区的屏幕物理 rect (l,t,r,b)；无窗口/最小化 → None。"""
    try:
        if not hwnd or not win32gui.IsWindow(int(hwnd)):
            return None
        if win32gui.IsIconic(int(hwnd)):
            return None
        left, top = win32gui.ClientToScreen(int(hwnd), (0, 0))
        _l, _t, w, h = win32gui.GetClientRect(int(hwnd))
        if w < 4 or h < 4:
            return None
        return (int(left), int(top), int(left) + int(w), int(top) + int(h))
    except Exception:  # noqa: BLE001
        return None


def resolve_region(spec: Dict[str, Any], default_hwnd: Optional[int] = None,
                   default_monitor: int = 1) -> Dict[str, Any]:
    """把等待规格解析成屏幕物理矩形 + 显示器索引。

    返回 {"left","top","width","height","monitor","source","hwnd"}。
    局部超出显示器时裁剪；完全在屏外/过小 → WaitSpecError。
    """
    hwnd = spec.get("hwnd") or default_hwnd
    monitor = int(spec.get("monitor") or default_monitor or 1)
    base_rect: Optional[Tuple[int, int, int, int]] = None
    source = "monitor"
    if hwnd:
        base_rect = _client_rect(int(hwnd))
        if base_rect is None:
            if spec["mode"] == "window_ready":
                # 窗口就绪模式不需要像素区域；给一个占位区域即可
                return {"left": 0, "top": 0, "width": 1, "height": 1,
                        "monitor": monitor, "source": "window_ready",
                        "hwnd": int(hwnd)}
            raise WaitSpecError(
                "target window " + repr(hwnd)
                + " is minimized/closed: cannot sample pixels "
                "(restore it or use mode=window_ready)")
        source = "window_client"
    else:
        mon = screen_mss.monitor_rect(monitor)
        base_rect = (int(mon["left"]), int(mon["top"]),
                     int(mon["left"] + mon["width"]),
                     int(mon["top"] + mon["height"]))

    if spec.get("region") is not None:
        x, y, w, h = spec["region"]
        rect = (x, y, x + w, y + h)
        source = "region"
    elif spec.get("region_frac") is not None:
        fx, fy, fw, fh = spec["region_frac"]
        bw, bh = base_rect[2] - base_rect[0], base_rect[3] - base_rect[1]
        rect = (base_rect[0] + int(round(fx * bw)),
                base_rect[1] + int(round(fy * bh)),
                base_rect[0] + int(round((fx + fw) * bw)),
                base_rect[1] + int(round((fy + fh) * bh)))
        source = "region_frac"
    else:
        rect = base_rect

    mon = screen_mss.monitor_at((rect[0] + rect[2]) // 2,
                                (rect[1] + rect[3]) // 2) \
        or screen_mss.monitor_rect(monitor)
    idx = int(mon.get("index") or monitor or 1)
    ml, mt = int(mon["left"]), int(mon["top"])
    mr, mb = ml + int(mon["width"]), mt + int(mon["height"])
    left, top = max(ml, rect[0]), max(mt, rect[1])
    right, bottom = min(mr, rect[2]), min(mb, rect[3])
    if right - left < 4 or bottom - top < 4:
        raise WaitSpecError(
            "wait region " + repr(list(rect)) + " is outside monitor "
            + str(idx) + " " + repr([ml, mt, mr, mb]))
    return {"left": left, "top": top, "width": right - left,
            "height": bottom - top, "monitor": idx, "source": source,
            "hwnd": int(hwnd) if hwnd else None}


def capture_region(region: Dict[str, Any]) -> Image.Image:
    """抓取区域（全屏抓取后裁剪；走 screen_mss 单 capture 线程）。只读。"""
    img, origin = screen_mss.grab(int(region["monitor"]))
    left = int(region["left"]) - int(origin["left"])
    top = int(region["top"]) - int(origin["top"])
    right = left + int(region["width"])
    bottom = top + int(region["height"])
    left, top = max(0, left), max(0, top)
    right = min(img.width, right)
    bottom = min(img.height, bottom)
    if right - left < 4 or bottom - top < 4:
        raise WaitSpecError("captured region is empty after clamping")
    crop = img.crop((left, top, right, bottom))
    # 统一 RGB：JPEG 来源可能与 RGBA/BGR 混用，灰度比较前抹平通道差异。
    return crop.convert("RGB")


def signature(img: Image.Image, max_side: int = 192) -> Image.Image:
    """灰度缩略图签名：像素比较前的统一尺度（降低噪声与 CPU）。"""
    gray = img.convert("L")
    if max(gray.size) > max_side:
        scale = float(max_side) / float(max(gray.size))
        gray = gray.resize((max(1, int(gray.width * scale)),
                            max(1, int(gray.height * scale))),
                           Image.BILINEAR)
    return gray


def compare_signatures(a: Image.Image, b: Image.Image, pixel_tol: int = 12,
                       min_changed_px: int = 12, min_ratio: float = 0.0008,
                       min_mean: float = 0.35) -> Dict[str, Any]:
    """两帧灰度签名差异；任一判据成立即 significant=True。

    判据（与 v0.17 虚拟通道校验同源）：变化像素数、变化比例、平均差。
    统计全部来自灰度直方图，O(256) 且不依赖 numpy。
    """
    if a.size != b.size:
        b = b.resize(a.size, Image.BILINEAR)
    diff = ImageChops.difference(a, b)
    hist = diff.histogram()
    total = max(1, a.width * a.height)
    changed = sum(hist[max(0, int(pixel_tol)) + 1:])
    mean = sum(i * n for i, n in enumerate(hist)) / float(total)
    ratio = changed / float(total)
    significant = (changed >= int(min_changed_px)
                   or ratio >= float(min_ratio)
                   or mean >= float(min_mean))
    return {"changed_px": int(changed), "total_px": int(total),
            "ratio": round(ratio, 6), "mean_delta": round(mean, 3),
            "pixel_tol": int(pixel_tol), "significant": bool(significant)}


def _is_quiet(delta: Dict[str, Any]) -> bool:
    return not bool(delta.get("significant"))


# ---------------------------------------------------------------------------
# 通用 wait_until + 三种谓词
# ---------------------------------------------------------------------------

def wait_until(predicate: Callable[[], Any], timeout: float = 5.0,
               interval: float = 0.12, max_interval: float = 0.6,
               backoff: float = 1.35, label: str = "") -> Dict[str, Any]:
    """轮询 predicate 直到真值/超时；间隔按指数退避增长。

    predicate 可返回 bool / (bool, detail) / {"ok": bool, ...}。
    返回 {"ok","reason","attempts","elapsed_ms","last"}；不抛超时异常——
    由调用方按 required 语义决定是否拒绝（等待本身绝不产生输入）。
    """
    started = time.monotonic()
    attempts = 0
    last: Dict[str, Any] = {}
    delay = max(0.01, float(interval))
    while True:
        attempts += 1
        try:
            value = predicate()
        except WaitSpecError:
            raise
        except Exception as exc:  # noqa: BLE001  采样本就可能是瞬态的
            last = {"error": type(exc).__name__ + ": " + str(exc)[:200]}
            value = False
        if isinstance(value, tuple) and len(value) == 2:
            ok, detail = bool(value[0]), value[1]
            if isinstance(detail, dict):
                last = detail
        elif isinstance(value, dict):
            ok = bool(value.get("ok"))
            last = value
        else:
            ok = bool(value)
        if ok:
            return {"ok": True, "reason": "ok", "attempts": attempts,
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "last": last, "label": label}
        elapsed = time.monotonic() - started
        if elapsed >= float(timeout):
            return {"ok": False, "reason": "timeout", "attempts": attempts,
                    "elapsed_ms": int(elapsed * 1000), "last": last,
                    "label": label}
        remaining = float(timeout) - elapsed
        time.sleep(min(delay, remaining))
        delay = min(float(max_interval), delay * max(1.0, float(backoff)))


def window_ready(hwnd: Optional[int]) -> Tuple[bool, Dict[str, Any]]:
    """控件/窗口就绪判定（只读）：存在、可见、非最小化、启用、非无响应。"""
    if not hwnd:
        return False, {"ready": False, "reason": "no_hwnd"}
    h = int(hwnd)
    try:
        if not win32gui.IsWindow(h):
            return False, {"ready": False, "reason": "window_gone", "hwnd": h}
        info = {"hwnd": h,
                "visible": bool(win32gui.IsWindowVisible(h)),
                "minimized": bool(win32gui.IsIconic(h)),
                "enabled": bool(win32gui.IsWindowEnabled(h))}
        hung = getattr(win32gui, "IsHungAppWindow", None)
        if hung is not None:
            info["hung"] = bool(hung(h))
        if info.get("hung"):
            return False, {**info, "ready": False, "reason": "not_responding"}
        if not info["visible"]:
            return False, {**info, "ready": False, "reason": "invisible"}
        if info["minimized"]:
            return False, {**info, "ready": False, "reason": "minimized"}
        if not info["enabled"]:
            return False, {**info, "ready": False, "reason": "disabled"}
        return True, {**info, "ready": True, "reason": "ok"}
    except Exception as exc:  # noqa: BLE001
        return False, {"ready": False, "hwnd": h,
                       "reason": "query_failed",
                       "error": type(exc).__name__ + ": " + str(exc)[:200]}


def wait_state(raw_spec: Any, default_hwnd: Optional[int] = None,
               default_monitor: int = 1, phase: str = "wait",
               abort: Optional[Any] = None) -> Dict[str, Any]:
    """执行一次状态等待并落审计；返回可 JSON 序列化的结果（绝不含图像）。"""
    spec = parse_spec(raw_spec, phase=phase)
    started = time.monotonic()
    region: Dict[str, Any] = {}
    result: Dict[str, Any]
    try:
        if spec["mode"] == "window_ready":
            hwnd = spec.get("hwnd") or default_hwnd

            def _ready() -> Tuple[bool, Dict[str, Any]]:
                if abort is not None and getattr(abort, "is_set", None) \
                        and abort.is_set():
                    return True, {"aborted": True}
                return window_ready(hwnd)

            result = wait_until(
                _ready,
                timeout=spec["timeout"], interval=spec["interval"],
                max_interval=spec["max_interval"], backoff=spec["backoff"],
                label="window_ready")
            if result["ok"] and result.get("last", {}).get("aborted"):
                result["ok"] = False
                result["reason"] = "aborted"
            region = {"hwnd": hwnd, "source": "window_ready"}
        else:
            region = resolve_region(spec, default_hwnd=default_hwnd,
                                    default_monitor=default_monitor)
            max_side = spec["thumb_max_side"]
            if spec["mode"] == "pixel_stable":
                state: Dict[str, Any] = {"prev": None, "quiet": 0}

                def _stable() -> Tuple[bool, Dict[str, Any]]:
                    if abort is not None and getattr(abort, "is_set", None) \
                            and abort.is_set():
                        return True, {"aborted": True}
                    sig = signature(capture_region(region), max_side)
                    prev = state["prev"]
                    state["prev"] = sig
                    if prev is None:
                        return False, {"frame": "first", "quiet": 0}
                    delta = compare_signatures(
                        prev, sig, pixel_tol=spec["pixel_tol"],
                        min_changed_px=spec["min_changed_px"],
                        min_ratio=spec["min_ratio"],
                        min_mean=spec["min_mean"])
                    state["quiet"] = state["quiet"] + 1 \
                        if _is_quiet(delta) else 0
                    return (state["quiet"] >= spec["stable_frames"],
                            {"quiet": state["quiet"], "delta": delta})

                result = wait_until(
                    _stable, timeout=spec["timeout"],
                    interval=spec["interval"],
                    max_interval=spec["max_interval"],
                    backoff=spec["backoff"], label="pixel_stable")
                if result["ok"] and result.get("last", {}).get("aborted"):
                    result["ok"] = False
                    result["reason"] = "aborted"
            else:  # pixel_change
                baseline = signature(capture_region(region), max_side)

                def _changed() -> Tuple[bool, Dict[str, Any]]:
                    if abort is not None and getattr(abort, "is_set", None) \
                            and abort.is_set():
                        return True, {"aborted": True}
                    sig = signature(capture_region(region), max_side)
                    delta = compare_signatures(
                        baseline, sig, pixel_tol=spec["pixel_tol"],
                        min_changed_px=spec["min_changed_px"],
                        min_ratio=spec["min_ratio"],
                        min_mean=spec["min_mean"])
                    return bool(delta["significant"]), {"delta": delta}

                result = wait_until(
                    _changed, timeout=spec["timeout"],
                    interval=spec["interval"],
                    max_interval=spec["max_interval"],
                    backoff=spec["backoff"], label="pixel_change")
                if result["ok"] and result.get("last", {}).get("aborted"):
                    result["ok"] = False
                    result["reason"] = "aborted"
    except WaitSpecError:
        raise
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "reason": "error", "attempts": 0,
                  "elapsed_ms": int((time.monotonic() - started) * 1000),
                  "last": {"error": type(exc).__name__ + ": "
                           + str(exc)[:200]}, "label": spec["mode"]}

    summary = {
        "phase": phase,
        "mode": spec["mode"],
        "ok": bool(result.get("ok")),
        "reason": result.get("reason"),
        "attempts": int(result.get("attempts") or 0),
        "elapsed_ms": int(result.get("elapsed_ms") or 0),
        "timeout_s": spec["timeout"],
        "interval_s": spec["interval"],
        "backoff": spec["backoff"],
        "region": region,
        "last": _compact_last(result.get("last")),
    }
    result.update({
        "phase": phase,
        "mode": spec["mode"],
        "timeout_s": spec["timeout"],
        "region": region,
        "required": spec["required"],
    })
    if spec.get("audit", True):
        try:
            audit_sink.write("wait_state", **summary)
        except Exception:  # noqa: BLE001  审计失败绝不打断等待语义
            LOG.warning("wait_state audit failed", exc_info=True)
    return result


def _compact_last(last: Any) -> Any:
    """审计里只保留可解释的小字段（避免把整页 OCR/图像塞进 JSONL）。"""
    if not isinstance(last, dict):
        return last
    out: Dict[str, Any] = {}
    for key in ("error", "reason", "quiet", "frame", "aborted",
                "visible", "minimized", "enabled", "hung", "delta"):
        if key in last:
            value = last[key]
            if key == "delta" and isinstance(value, dict):
                value = {k: value.get(k) for k in
                         ("changed_px", "ratio", "mean_delta", "significant")}
            out[key] = value
    return out


def wait_region_stable(region: List[int], timeout: float = 5.0,
                       monitor: int = 1, **kwargs: Any) -> Dict[str, Any]:
    """便捷入口（脚本用）：等指定屏幕区域稳定。"""
    spec = dict(kwargs)
    spec.update({"mode": "pixel_stable", "region": region,
                 "timeout": timeout, "monitor": monitor})
    return wait_state(spec)
