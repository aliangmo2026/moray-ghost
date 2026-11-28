"""视口感知（v0.20）：GPU 感知的窗口画面捕获 + 像素差异断言。

为什么 mss / PrintWindow 不够（v0.20 探针实证，见 scripts/_v20_probe_capture.py）：
- OpenGL/DX 双缓冲视口在「窗口刚显示」的合成窗口期，mss（BitBlt 桌面 DC）
  可能抓到**窗口背后的桌面**（GL 窗口对 GDI 透明）；
- ``PrintWindow(PW_RENDERFULLCONTENT)`` 对双缓冲窗口常返回**陈旧帧**
  （实测标题已转 132° 后仍抓到初始帧）；
- 只有 **WGC**（Windows Graphics Capture，按 hwnd 抓 GPU 合成结果）在
  窗口被遮挡 / 不在前台时仍能抓到当前 3D 画面（品红遮挡窗下 ratio=0.0000）。

后端优先级（backend="auto"）：wgc → dxcam → mss。printwindow 仅显式诊断用。
全部后端只读（不产生任何输入），受保护/隐私窗口也可安全采样（与 v0.19
「只读 OCR 例外」同一边界：采样像素可以，输入绝不行）。

诚实边界：WGC 不可用（未安装 windows-capture / WinRT 初始化失败 / 窗口
最小化）→ auto 自动落到下一后端并在结果里如实标注 backend 与局限；
显式指定后端失败 → ViewportError（绝不把「不知道」写成「没变化」。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image

from . import config, screen_mss, virtual_input

LOG = logging.getLogger("moray-ghost.viewport")

BACKENDS = ("wgc", "dxcam", "mss", "printwindow")
AUTO_ORDER = ("wgc", "dxcam", "mss")


class ViewportError(Exception):
    def __init__(self, detail: str, code: str = "VIEWPORT_ERROR", **data: Any):
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.data = data


# ---------------------------------------------------------------------------
# WinRT / 后端可用性探测
# ---------------------------------------------------------------------------

_winrt_lock = threading.Lock()
_winrt_done = False


def _ensure_winrt() -> None:
    """WGC 需要 WinRT apartment；STA(0) 与 comtypes/uiautomation 兼容。

    进程里 comtypes 可能已初始化过 apartment（RoInitialize/CoInitializeEx
    返回 RPC_E_CHANGED_MODE）——那也是「已就绪」，容忍即可。
    """
    global _winrt_done
    if _winrt_done:
        return
    with _winrt_lock:
        if _winrt_done:
            return
        try:
            hr = ctypes.windll.combase.RoInitialize(0)  # STA
            # S_OK/S_FALSE 都算就绪；RPC_E_CHANGED_MODE(-2147417850) 也算
            # （线程已有 apartment，WGC 自用 free-threaded marshaler）。
            LOG.debug("RoInitialize(STA) hr=0x%08X", hr & 0xFFFFFFFF)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("RoInitialize failed (WGC may not work): %r", exc)
        _winrt_done = True


_backend_probe: Dict[str, Tuple[bool, str]] = {}
_probe_lock = threading.Lock()


def _probe_wgc() -> Tuple[bool, str]:
    try:
        import windows_capture  # noqa: F401
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, "windows-capture not installed: " + type(exc).__name__


def _probe_dxcam() -> Tuple[bool, str]:
    try:
        import dxcam  # noqa: F401
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, "dxcam not available: " + type(exc).__name__


def _probe_mss() -> Tuple[bool, str]:
    try:
        screen_mss.grab_health(60.0)
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, repr(exc)


def backend_status() -> Dict[str, Dict[str, Any]]:
    """各后端可用性（缓存探测结果）；wgc/dxcam 缺依赖时如实给原因。"""
    with _probe_lock:
        if not _backend_probe:
            _backend_probe["wgc"] = _probe_wgc()
            _backend_probe["dxcam"] = _probe_dxcam()
            _backend_probe["mss"] = _probe_mss()
            _backend_probe["printwindow"] = (True, "")
    return {name: {"available": ok, "reason": reason}
            for name, (ok, reason) in _backend_probe.items()}


# ---------------------------------------------------------------------------
# 坐标：窗口客户区（物理像素）
# ---------------------------------------------------------------------------

def client_box(hwnd: Any) -> List[int]:
    """目标窗口客户区 [x, y, w, h]（屏幕物理像素）。"""
    wr = virtual_input.window_rect(hwnd)
    cx, cy = virtual_input.client_origin(hwnd)
    cr = virtual_input.client_rect(hwnd)
    return [cx, cy, max(1, cr[2] - cr[0]), max(1, cr[3] - cr[1])]


def _dwm_frame_bounds(hwnd: Any) -> Tuple[int, int, int, int]:
    """DWM 可见窗口矩形（不含 Win10/11 隐形 resize 边框）。

    GetWindowRect 含 ~7px/边的隐形边框，而 WGC 帧只含可见部分——直接按
    GetWindowRect 映射会偏移/错尺寸（v0.20 套件 D3 实证 942x712 vs 960x720）。
    DWMWA_EXTENDED_FRAME_BOUNDS=9 返回与 WGC 对齐的可见矩形。
    """
    try:
        rect = ctypes.wintypes.RECT()
        HR = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            ctypes.wintypes.HWND(int(hwnd)), ctypes.c_uint(9),
            ctypes.byref(rect), ctypes.sizeof(rect))
        if HR == 0:
            return (int(rect.left), int(rect.top),
                    int(rect.right), int(rect.bottom))
    except Exception:  # noqa: BLE001  旧系统无 dwmapi → 退 GetWindowRect
        pass
    return virtual_input.window_rect(hwnd)


def _crop_client(img: Image.Image, hwnd: Any) -> Image.Image:
    """整窗帧（WGC/PrintWindow 含边框）裁到客户区；尺寸不符按比例映射。"""
    wr = _dwm_frame_bounds(hwnd)
    box = client_box(hwnd)
    ww, wh = max(1, wr[2] - wr[0]), max(1, wr[3] - wr[1])
    sx = img.width / float(ww)
    sy = img.height / float(wh)
    left = int(round((box[0] - wr[0]) * sx))
    top = int(round((box[1] - wr[1]) * sy))
    w = max(1, int(round(box[2] * sx)))
    h = max(1, int(round(box[3] * sy)))
    left = max(0, min(left, img.width - 1))
    top = max(0, min(top, img.height - 1))
    w = min(w, img.width - left)
    h = min(h, img.height - top)
    return img.crop((left, top, left + w, top + h))


# ---------------------------------------------------------------------------
# 后端实现
# ---------------------------------------------------------------------------

def _capture_wgc(hwnd: int) -> Tuple[Image.Image, Dict[str, Any]]:
    try:
        from windows_capture import WindowsCapture
    except Exception as exc:  # noqa: BLE001
        raise ViewportError("wgc backend unavailable",
                            code="WGC_UNAVAILABLE", reason=repr(exc)) from exc
    _ensure_winrt()
    frames: List[np.ndarray] = []
    got = threading.Event()
    cap = WindowsCapture(window_hwnd=int(hwnd), cursor_capture=False,
                         draw_border=False)

    @cap.event
    def on_frame_arrived(frame, capture_control):  # noqa: ANN001
        try:
            bgr = frame.convert_to_bgr()
            frames.append(np.asarray(bgr.frame_buffer).copy())
        finally:
            got.set()
            capture_control.stop()

    @cap.event
    def on_closed():  # noqa: ANN001
        return None

    timeout = max(0.5, float(config.VIEWPORT_CAPTURE_TIMEOUT))
    control = None
    try:
        control = cap.start_free_threaded()
        if not got.wait(timeout):
            raise ViewportError(
                "wgc produced no frame within "
                + format(timeout, ".1f") + "s (window minimized / hidden?)",
                code="WGC_NO_FRAME", hwnd=int(hwnd))
    except ViewportError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ViewportError("wgc capture failed: " + repr(exc),
                            code="WGC_FAILED", hwnd=int(hwnd)) from exc
    finally:
        if control is not None:
            try:
                control.stop()
                control.wait()
            except Exception:  # noqa: BLE001
                pass
    if not frames:
        raise ViewportError("wgc produced no frame", code="WGC_NO_FRAME",
                            hwnd=int(hwnd))
    arr = frames[0]
    if arr.ndim == 3 and arr.shape[2] >= 3:
        arr = arr[:, :, :3][:, :, ::-1]  # BGR → RGB
    img = Image.fromarray(arr).convert("RGB")
    meta = {"frame_size": [int(frames[0].shape[1]), int(frames[0].shape[0])]}
    return _crop_client(img, hwnd), meta


_dxcam_lock = threading.Lock()
_dxcam_camera: Any = None
_dxcam_failed = False


def _capture_dxcam(hwnd: int, monitor: int
                   ) -> Tuple[Image.Image, Dict[str, Any]]:
    """DXGI Desktop Duplication：抓合成后的桌面再裁客户区。

    与 mss 同样的局限（只能拍最前面可见内容）；优势是不经 GDI、帧率更高。
    """
    global _dxcam_camera, _dxcam_failed
    if _dxcam_failed:
        raise ViewportError("dxcam previously failed in this process",
                            code="DXCAM_UNAVAILABLE")
    try:
        import dxcam
    except Exception as exc:  # noqa: BLE001
        raise ViewportError("dxcam backend unavailable",
                            code="DXCAM_UNAVAILABLE", reason=repr(exc)) from exc
    box = client_box(hwnd)
    region = (int(box[0]), int(box[1]),
              int(box[0] + box[2]), int(box[1] + box[3]))
    with _dxcam_lock:
        try:
            if _dxcam_camera is None:
                _dxcam_camera = dxcam.create(output_idx=max(0, monitor - 1),
                                             output_color="RGB")
        except Exception as exc:  # noqa: BLE001
            _dxcam_failed = True
            raise ViewportError("dxcam create failed: " + repr(exc),
                                code="DXCAM_CREATE_FAILED") from exc
        frame = None
        for _ in range(12):
            try:
                frame = _dxcam_camera.grab(region=region)
            except Exception as exc:  # noqa: BLE001
                _dxcam_failed = True
                raise ViewportError("dxcam grab failed: " + repr(exc),
                                    code="DXCAM_GRAB_FAILED") from exc
            if frame is not None:
                break
            time.sleep(0.03)
    if frame is None:
        raise ViewportError("dxcam produced no frame (region idle)",
                            code="DXCAM_NO_FRAME", hwnd=int(hwnd))
    img = Image.fromarray(frame[:, :, :3]).convert("RGB")
    if img.size != (box[2], box[3]):
        img = img.resize((box[2], box[3]))
    return img, {"region": region}


def _capture_mss(hwnd: int, monitor: int
                 ) -> Tuple[Image.Image, Dict[str, Any]]:
    box = client_box(hwnd)
    img, origin = screen_mss.grab(int(monitor))
    left = int(box[0]) - int(origin["left"])
    top = int(box[1]) - int(origin["top"])
    crop = img.crop((left, top, left + int(box[2]), top + int(box[3])))
    return crop.convert("RGB"), {"monitor": int(monitor)}


def _capture_printwindow(hwnd: int) -> Tuple[Image.Image, Dict[str, Any]]:
    """仅诊断用：OpenGL 双缓冲下常拿陈旧帧（v0.20 探针实证）。"""
    img, method = virtual_input._capture_window_image(int(hwnd))
    return _crop_client(img, hwnd), {"method": method}


_CAPTURE_FN = {
    "wgc": lambda hwnd, monitor: _capture_wgc(hwnd),
    "dxcam": _capture_dxcam,
    "mss": _capture_mss,
    "printwindow": lambda hwnd, monitor: _capture_printwindow(hwnd),
}


# ---------------------------------------------------------------------------
# 对外 API
# ---------------------------------------------------------------------------

def snapshot(hwnd: Any, backend: Optional[str] = None,
             monitor: int = 1) -> Dict[str, Any]:
    """抓一个窗口客户区画面。结果诚实：失败给 ok=False + 原因，绝不抛穿。"""
    h = int(hwnd)
    if h <= 0:
        return {"ok": False, "backend": None,
                "error": "VIEWPORT_BAD_HWND", "detail": "hwnd<=0"}
    try:
        if not virtual_input.root_window(h):
            return {"ok": False, "backend": None,
                    "error": "VIEWPORT_WINDOW_GONE",
                    "detail": "IsWindow false", "hwnd": h}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "backend": None,
                "error": "VIEWPORT_WINDOW_GONE", "detail": repr(exc), "hwnd": h}
    want = str(backend or config.VIEWPORT_BACKEND).strip().lower()
    if want == "auto":
        order = AUTO_ORDER
    elif want in BACKENDS:
        order = (want,)
    else:
        return {"ok": False, "backend": want,
                "error": "VIEWPORT_BAD_BACKEND",
                "detail": "backend must be one of "
                          + repr(BACKENDS + ("auto",))}
    attempts: List[Dict[str, Any]] = []
    for name in order:
        status = backend_status().get(name)
        if status and not status["available"] and name != "mss":
            attempts.append({"backend": name,
                             "skipped": status["reason"]})
            continue
        t0 = time.perf_counter()
        try:
            img, meta = _CAPTURE_FN[name](h, monitor)
            result = {
                "ok": True, "backend": name,
                "image": img, "client": client_box(h),
                "elapsed_ms": int((time.perf_counter() - t0) * 1000),
                "ts": round(time.time(), 3), **meta}
            attempts.append({"backend": name, "ok": True})
            result["attempts"] = attempts
            return result
        except ViewportError as exc:
            attempts.append({"backend": name, "ok": False,
                             "error": exc.code, "detail": exc.detail[:200]})
        except Exception as exc:  # noqa: BLE001
            attempts.append({"backend": name, "ok": False,
                             "error": "VIEWPORT_CAPTURE_FAILED",
                             "detail": repr(exc)[:200]})
    return {"ok": False, "backend": want, "attempts": attempts,
            "error": attempts[-1]["error"] if attempts
            else "VIEWPORT_NO_BACKEND",
            "detail": "; ".join(a.get("detail") or a.get("skipped") or ""
                                for a in attempts)[:500], "hwnd": h}


# ---------------------------------------------------------------------------
# 差异与验证
# ---------------------------------------------------------------------------

def _downscale(img: Image.Image, max_side: int) -> Image.Image:
    if max(img.width, img.height) <= max_side:
        return img
    scale = max_side / float(max(img.width, img.height))
    return img.resize((max(1, round(img.width * scale)),
                       max(1, round(img.height * scale))), Image.BILINEAR)


def diff_images(before: Image.Image, after: Image.Image,
                pixel_tol: Optional[int] = None,
                max_side: Optional[int] = None,
                masks: Optional[Sequence[Sequence[int]]] = None
                ) -> Dict[str, Any]:
    """两帧差异指标（image-local 坐标 masks：[x, y, w, h] 列表被忽略）。

    changed = 任一通道差 > pixel_tol；返回 ratio/changed_px/mean/max 与
    双帧亮度——「视图是否真的变了」的判据。
    """
    tol = int(config.VIEWPORT_PIXEL_TOL if pixel_tol is None else pixel_tol)
    side = int(config.VIEWPORT_MAX_SIDE if max_side is None else max_side)
    if after.size != before.size:
        after = after.resize(before.size)
    a = _downscale(before.convert("RGB"), side)
    b = _downscale(after.convert("RGB"), side)
    arr_a = np.asarray(a, dtype=np.int16)
    arr_b = np.asarray(b, dtype=np.int16)
    delta = np.abs(arr_a - arr_b)
    maxd = delta.max(axis=2)
    if masks:
        for m in masks:
            x, y, w, h = [int(v) for v in m]
            x0 = max(0, x)
            y0 = max(0, y)
            x1 = min(maxd.shape[1], x0 + max(0, w))
            y1 = min(maxd.shape[0], y0 + max(0, h))
            if x1 > x0 and y1 > y0:
                maxd[y0:y1, x0:x1] = 0
                delta[y0:y1, x0:x1, :] = 0
    changed = maxd > tol
    return {
        "total_px": int(changed.size),
        "changed_px": int(changed.sum()),
        "ratio": float(changed.mean()) if changed.size else 0.0,
        "mean_delta": round(float(delta.mean()), 4),
        "max_delta": int(maxd.max()),
        "brightness_before": round(float(np.asarray(
            a.convert("L"), dtype=np.float32).mean()), 3),
        "brightness_after": round(float(np.asarray(
            b.convert("L"), dtype=np.float32).mean()), 3),
        "pixel_tol": tol,
        "downscaled_to": [a.width, a.height],
    }


def verify_change(before: Dict[str, Any], after: Dict[str, Any],
                  min_ratio: Optional[float] = None,
                  min_changed_px: Optional[int] = None,
                  pixel_tol: Optional[int] = None,
                  masks: Optional[Sequence[Sequence[int]]] = None
                  ) -> Dict[str, Any]:
    """两次 snapshot → 是否发生可观测变化。绝不把「抓不到」写成「没变化」。"""
    if not before.get("ok") or not after.get("ok"):
        return {
            "available": False, "verified": False,
            "backend": after.get("backend") or before.get("backend"),
            "error": (after.get("error") if not after.get("ok")
                      else before.get("error")),
            "detail": (after.get("detail") if not after.get("ok")
                       else before.get("detail")),
            "attempts_after": after.get("attempts"),
        }
    metrics = diff_images(before["image"], after["image"],
                          pixel_tol=pixel_tol, masks=masks)
    ratio_min = (float(config.VIEWPORT_MIN_RATIO) if min_ratio is None
                 else float(min_ratio))
    px_min = (int(config.VIEWPORT_MIN_CHANGED_PX) if min_changed_px is None
              else int(min_changed_px))
    verified = (metrics["changed_px"] >= px_min
                and metrics["ratio"] >= ratio_min)
    return {
        "available": True, "verified": bool(verified),
        "backend": after.get("backend"),
        "min_ratio": ratio_min, "min_changed_px": px_min,
        "client": after.get("client"),
        **metrics,
    }


def wait_stable(hwnd: Any, backend: Optional[str] = None, monitor: int = 1,
                timeout: Optional[float] = None,
                stable_frames: Optional[int] = None,
                stable_ratio: Optional[float] = None,
                interval: Optional[float] = None) -> Dict[str, Any]:
    """等视口画面稳定（GL 首帧合成竞态 / 启动动画）。

    连续 stable_frames 帧两两差异 ratio < stable_ratio → ok。
    超时如实返回 ok=False + 最后一次差异。只读，绝不输入。
    """
    frames_need = int(config.VIEWPORT_STABLE_FRAMES if stable_frames is None
                      else stable_frames)
    deadline = time.monotonic() + (float(config.VIEWPORT_STABLE_TIMEOUT)
                                   if timeout is None else float(timeout))
    gap = (float(config.VIEWPORT_STABLE_INTERVAL) if interval is None
           else float(interval))
    ratio_lim = (float(config.VIEWPORT_STABLE_RATIO) if stable_ratio is None
                 else float(stable_ratio))
    prev: Optional[Image.Image] = None
    quiet = 0
    polls = 0
    last_diff: Dict[str, Any] = {}
    backend_used = None
    while True:
        polls += 1
        snap = snapshot(hwnd, backend=backend, monitor=monitor)
        if not snap.get("ok"):
            return {"ok": False, "reason": "capture_failed",
                    "polls": polls, "detail": snap.get("detail"),
                    "error": snap.get("error"), "backend": snap.get("backend")}
        backend_used = snap.get("backend")
        img: Image.Image = snap["image"]
        if prev is not None:
            d = diff_images(prev, img)
            last_diff = d
            if d["ratio"] < ratio_lim:
                quiet += 1
                if quiet >= max(1, frames_need - 1):
                    return {"ok": True, "polls": polls,
                            "backend": backend_used, "quiet_frames": quiet,
                            "last_diff": d}
            else:
                quiet = 0
        prev = img
        if time.monotonic() >= deadline:
            return {"ok": False, "reason": "timeout", "polls": polls,
                    "backend": backend_used, "quiet_frames": quiet,
                    "stable_ratio": ratio_lim, "last_diff": last_diff}
        time.sleep(max(0.02, gap))


def describe() -> Dict[str, Any]:
    return {"backends": backend_status(),
            "config": {
                "backend": config.VIEWPORT_BACKEND,
                "verify_mode": config.VIEWPORT_VERIFY_MODE,
                "pixel_tol": config.VIEWPORT_PIXEL_TOL,
                "min_ratio": config.VIEWPORT_MIN_RATIO,
                "min_changed_px": config.VIEWPORT_MIN_CHANGED_PX,
            }}
