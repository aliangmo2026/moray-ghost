"""操作树执行器（v0.20 P1）：用 JSON 编排一段连贯的 3D 动作序列。

设计红线：
- 每个会输入的 op 都走 controller.run_action——门禁/窗口锁/审计/节流/
  Fail-Safe **零旁路**；本模块只做编排，不碰任何输入后端；
- 先整树校验（op 白名单/参数类型/步数上限），再逐步执行——规格错误在
  产生任何输入之前 400 拒绝；
- 失败即停（step.continue_on_error=true 可容忍单步失败），失败后先跑
  on_failure 清理栈（通常是虚拟 Esc + release_keys）再如实上报；
- focus（前台激活）是 v0.19 红线动作：受保护/隐私标题窗口在执行前拒绝。

示例（focus → 中键 orbit → Shift 按住中键 pan → G 移动 → 回车）：
{
  "name": "orbit_then_move",
  "hwnd": 123456,
  "capabilities": {"allowed_windows": ["blender.exe"]},
  "steps": [
    {"op": "focus"},
    {"op": "wait_stable", "timeout": 8},
    {"op": "drag", "button": "middle",
     "from_frac": [0.5, 0.55], "dx": 240, "dy": 90,
     "steps": 54, "duration_ms": 900, "expect_change": true},
    {"op": "key", "key": "g", "channel": "virtual"},
    {"op": "key", "key": "x", "channel": "virtual"},
    {"op": "key", "key": "1", "channel": "virtual"},
    {"op": "key", "key": "0", "channel": "virtual"},
    {"op": "key", "key": "enter", "channel": "virtual"},
    {"op": "assert_title", "contains": "XF:10.00"}
  ],
  "on_failure": [
    {"op": "key", "key": "escape", "channel": "virtual"},
    {"op": "release_keys"}
  ]
}
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from . import controller, privacy, viewport, virtual_input, window_locator

LOG = logging.getLogger("moray-ghost.optree")

MAX_STEPS = 64
MAX_SLEEP_S = 5.0
INPUT_OPS = ("move", "click", "double_click", "drag", "key",
             "hotkey", "type", "scroll")
ALL_OPS = ("focus", "wait_stable", "snapshot", "assert_change",
           "assert_title", "sleep", "release_keys") + INPUT_OPS
STEP_KEYS = frozenset({
    "op", "hwnd", "continue_on_error",
    # 坐标：frac（相对客户区）或绝对物理像素；dx/dy 相对偏移
    "frac", "from_frac", "to_frac", "x", "y", "dx", "dy", "x2", "y2",
    # drag
    "button", "modifiers", "points", "duration_ms", "steps",
    "expect_change", "min_ratio", "min_changed_px",
    # key/hotkey/type
    "key", "text", "channel", "hold_ms", "interval_ms",
    # scroll
    "dy_scroll", "smooth",
    # wait/assert
    "settle_seconds", "timeout", "backend", "stable_frames",
    "stable_ratio", "frames",
    "frame", "min_mean", "contains", "ms", "seconds",
})


class OperationTreeError(Exception):
    """规格错误（400 级，零输入）。"""

    def __init__(self, detail: str, code: str = "OPTREE_BAD_SPEC", **data: Any):
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.data = data


def _num(spec: Dict[str, Any], key: str, low: float, high: float,
         default: Optional[float] = None) -> Optional[float]:
    value = spec.get(key, default)
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise OperationTreeError("step %r must be a number" % key,
                                 code="OPTREE_BAD_VALUE") from None
    if not low <= value <= high:
        raise OperationTreeError(
            "step %s=%s out of range [%s, %s]"
            % (key, value, low, high), code="OPTREE_BAD_VALUE")
    return value


def _resolve_point(step: Dict[str, Any], box: List[int],
                   key_x: str = "x", key_y: str = "y") -> Tuple[int, int]:
    """frac（客户区比例）或绝对物理像素 → 屏幕坐标；dx/dy 再叠加偏移。"""
    frac = step.get("frac")
    if frac is None:
        frac = step.get("from_frac")
    if frac is not None:
        if (not isinstance(frac, (list, tuple)) or len(frac) != 2):
            raise OperationTreeError("frac must be [fx, fy]",
                                     code="OPTREE_BAD_VALUE")
        fx, fy = float(frac[0]), float(frac[1])
        if not (0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0):
            raise OperationTreeError("frac must be within [0,1]",
                                     code="OPTREE_BAD_VALUE")
        x = box[0] + fx * box[2]
        y = box[1] + fy * box[3]
    else:
        if step.get(key_x) is None or step.get(key_y) is None:
            raise OperationTreeError(
                "step needs frac or absolute x/y",
                code="OPTREE_BAD_VALUE")
        x = float(step[key_x])
        y = float(step[key_y])
    dx = float(step.get("dx") or 0)
    dy = float(step.get("dy") or 0)
    return int(round(x + dx)), int(round(y + dy))


def _drag_points(step: Dict[str, Any], box: List[int]) -> List[List[int]]:
    """from（frac/abs + dx/dy）→ to（to_frac/x2y2 或 dx/dy 终点）的插值轨迹。"""
    x0, y0 = _resolve_point(step, box)
    if step.get("to_frac") is not None:
        frac = step["to_frac"]
        if not isinstance(frac, (list, tuple)) or len(frac) != 2:
            raise OperationTreeError("to_frac must be [fx, fy]",
                                     code="OPTREE_BAD_VALUE")
        fx, fy = float(frac[0]), float(frac[1])
        if not (0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0):
            raise OperationTreeError("to_frac must be within [0,1]",
                                     code="OPTREE_BAD_VALUE")
        x1 = int(round(box[0] + fx * box[2]))
        y1 = int(round(box[1] + fy * box[3]))
    elif step.get("x2") is not None or step.get("y2") is not None:
        x1 = int(round(float(step.get("x2") or x0)))
        y1 = int(round(float(step.get("y2") or y0)))
    else:
        # 只有 dx/dy：终点 = 起点 + 偏移
        x1 = x0 + int(round(float(step.get("dx") or 0)))
        y1 = y0 + int(round(float(step.get("dy") or 0)))
    n = max(2, min(int(_num(step, "steps", 2, 2000, default=24) or 24),
                   2000))
    return [[int(round(x0 + (x1 - x0) * i / (n - 1))),
             int(round(y0 + (y1 - y0) * i / (n - 1)))]
            for i in range(n)]


def _validate_steps(steps: Any) -> None:
    if not isinstance(steps, list) or not steps:
        raise OperationTreeError("steps must be a non-empty list")
    if len(steps) > MAX_STEPS:
        raise OperationTreeError(
            "steps count %d exceeds max %d" % (len(steps), MAX_STEPS))
    for i, step in enumerate(steps):
        if not isinstance(step, dict) or "op" not in step:
            raise OperationTreeError(
                "steps[%d] must be an object with 'op'" % i)
        op = str(step["op"]).strip().lower()
        if op not in ALL_OPS:
            raise OperationTreeError(
                "steps[%d] unknown op %r (valid: %s)"
                % (i, op, ", ".join(ALL_OPS)))
        unknown = set(step) - STEP_KEYS - {"op"}
        if unknown:
            raise OperationTreeError(
                "steps[%d] unknown keys: %s" % (i, sorted(unknown)))
        if op == "drag" and "button" in step \
                and str(step["button"]).lower() not in \
                ("left", "middle", "right"):
            raise OperationTreeError(
                "steps[%d] drag button must be left|middle|right" % i)
        if op == "key" and not str(step.get("key") or "").strip():
            raise OperationTreeError("steps[%d] key op requires 'key'" % i)
        if op in ("hotkey", "type") and not str(step.get("text") or "").strip():
            raise OperationTreeError(
                "steps[%d] %s op requires 'text'" % (i, op))
        if op == "assert_change" and not str(step.get("frames") or "auto"):
            pass  # frames 可选（默认最近两帧）
        if op == "assert_title" and step.get("contains") is None \
                and step.get("text") is None:
            raise OperationTreeError(
                "steps[%d] assert_title requires 'contains'" % i)
        if op == "key":
            ch = str(step.get("channel") or "virtual").lower()
            if ch not in ("physical", "virtual"):
                raise OperationTreeError(
                    "steps[%d] channel must be physical|virtual" % i)


def _step_hwnd(step: Dict[str, Any], tree_hwnd: int) -> int:
    hwnd = step.get("hwnd") or tree_hwnd
    try:
        return int(hwnd)
    except (TypeError, ValueError):
        raise OperationTreeError("hwnd must be an integer",
                                 code="OPTREE_BAD_VALUE") from None


def _guard_window(hwnd: int, action_label: str) -> None:
    """focus/输入前窗口门：受保护/隐私标题零输入（与 controller 同源判定）。"""
    title = window_title_safe(hwnd)
    token = window_locator.protected_title_token(title)
    if token:
        raise OperationTreeError(
            "window title contains protected token %r; %s refused"
            % (token, action_label), code="OPTREE_PROTECTED_WINDOW",
            hwnd=hwnd)
    token = privacy.match_token(title)
    if token:
        raise OperationTreeError(
            "window title contains private token %r; %s refused"
            % (token, action_label), code="OPTREE_PRIVATE_WINDOW",
            hwnd=hwnd)


def _payload(step: Dict[str, Any], action: str, hwnd: int,
             caps: Dict[str, Any], box: List[int]) -> Dict[str, Any]:
    """step → controller.run_action payload（门禁参数原样带上）。"""
    payload: Dict[str, Any] = {
        "action": action,
        "hwnd": hwnd,
        "capabilities": caps,
        "include_after_b64": False,
    }
    if step.get("settle_seconds") is not None:
        payload["settle_seconds"] = float(step["settle_seconds"])
    channel = str(step.get("channel") or "").strip().lower()
    if channel:
        payload["channel"] = channel
    if action == "move":
        x, y = _resolve_point(step, box)
        payload.update({"x": x, "y": y})
    elif action in ("click", "double_click"):
        x, y = _resolve_point(step, box)
        payload.update({"x": x, "y": y})
        if step.get("button"):
            payload["button"] = str(step["button"]).strip().lower()
    elif action == "drag":
        payload.update({
            "points": _drag_points(step, box),
            "duration_ms": int(_num(step, "duration_ms", 100, 10000,
                                    default=600) or 600),
        })
        if step.get("button"):
            payload["button"] = str(step["button"]).strip().lower()
        mods = step.get("modifiers") or []
        if mods:
            payload["modifiers"] = [str(m).strip().lower() for m in mods]
        if step.get("expect_change"):
            payload["expect_change"] = True
        if step.get("min_ratio") is not None:
            payload["min_ratio"] = float(step["min_ratio"])
    elif action == "key":
        payload.update({
            "text": str(step.get("key") or "").strip().lower(),
            "channel": channel or "virtual",
        })
    elif action in ("hotkey", "type"):
        payload["text"] = str(step.get("text") or "")
        if action == "hotkey":
            payload["channel"] = "physical"  # hotkey 虚拟通道不支持
        if action == "type" and (step.get("frac") is not None
                                 or step.get("x") is not None):
            x, y = _resolve_point(step, box)
            payload.update({"x": x, "y": y})
    elif action == "scroll":
        x, y = _resolve_point(step, box)
        payload.update({
            "x": x, "y": y,
            "dy": int(_num(step, "dy_scroll", -100000, 100000,
                           default=0) or 0),
        })
        if step.get("smooth"):
            payload["smooth"] = True
    if step.get("expect_change") and action in ("move", "scroll"):
        payload["expect_change"] = True
    if step.get("min_ratio") is not None and action != "drag":
        payload["min_ratio"] = float(step["min_ratio"])
    return payload


def run_tree(spec: Dict[str, Any]) -> Dict[str, Any]:
    """执行一棵操作树。返回报告（诚实：部分执行也算执行）。"""
    if not isinstance(spec, dict):
        raise OperationTreeError("tree spec must be an object")
    unknown = set(spec) - {"name", "hwnd", "capabilities", "steps",
                           "on_failure", "continue_on_error", "viewport"}
    if unknown:
        raise OperationTreeError("unknown tree keys: %s" % sorted(unknown))
    try:
        tree_hwnd = int(spec.get("hwnd") or 0)
    except (TypeError, ValueError):
        raise OperationTreeError("hwnd must be an integer") from None
    if tree_hwnd <= 0:
        raise OperationTreeError("tree requires an explicit hwnd")
    caps = spec.get("capabilities")
    if not isinstance(caps, dict):
        raise OperationTreeError(
            "tree requires capabilities.allowed_windows（最小权限）")
    steps = spec.get("steps")
    on_failure = spec.get("on_failure") or []
    _validate_steps(steps)
    if on_failure:
        _validate_steps(on_failure)

    name = str(spec.get("name") or "unnamed")
    box = viewport.client_box(tree_hwnd)
    frames: Dict[str, Tuple[Any, Any]] = {}  # name -> (snap, title_at_snap)
    t0 = time.perf_counter()
    report_steps: List[Dict[str, Any]] = []
    failed_idx: Optional[int] = None
    failure_detail = ""

    def _exec_list(step_list, record: bool) -> List[Dict[str, Any]]:
        nonlocal failed_idx, failure_detail
        out: List[Dict[str, Any]] = []
        for i, step in enumerate(step_list):
            op = str(step["op"]).strip().lower()
            idx = len(report_steps) if record else i
            s_t0 = time.perf_counter()
            entry: Dict[str, Any] = {"index": idx, "op": op}
            failed = False
            try:
                detail = _exec_step(step, op, tree_hwnd, caps, box, frames)
                entry["ok"] = True
                entry["detail"] = detail
            except OperationTreeError as exc:
                entry["ok"] = False
                entry["error"] = exc.code
                entry["detail"] = exc.detail[:300]
                failed = True
            except controller.ActionError as exc:
                entry["ok"] = False
                entry["error"] = exc.error
                entry["detail"] = exc.detail[:300]
                failed = True
            except Exception as exc:  # noqa: BLE001
                entry["ok"] = False
                entry["error"] = "OPTREE_INTERNAL"
                entry["detail"] = type(exc).__name__ + ": " + str(exc)[:200]
                failed = True
            if not failed:
                entry["elapsed_ms"] = int((time.perf_counter() - s_t0) * 1000)
            if record:
                report_steps.append(entry)  # 失败步骤同样入报告（部分执行如实）
            if failed:
                if record and failed_idx is None:
                    failed_idx = idx
                    failure_detail = (str(entry.get("error") or "")
                                      + ": " + str(entry.get("detail") or ""))
                if not step.get("continue_on_error"):
                    break
            out.append(entry)
        return out

    try:
        _exec_list(steps, record=True)
        if failed_idx is not None and on_failure:
            cleanup = _exec_list(on_failure, record=False)
            for entry in cleanup:
                entry["cleanup"] = True
                report_steps.append(entry)
    finally:
        # 清场兜底：绝不把按住的修饰键/鼠标键泄漏给系统
        try:
            from . import backend as _backend
            _backend.release_all_modifiers()
            _backend.release_pointer_buttons()
        except Exception:  # noqa: BLE001
            pass

    ok = failed_idx is None
    report = {
        "ok": ok,
        "tree": name,
        "hwnd": tree_hwnd,
        "steps_total": len(steps),
        "steps": report_steps,
        "elapsed_ms": int((time.perf_counter() - t0) * 1000),
    }
    if not ok:
        report["failed_step"] = failed_idx
        report["failure"] = failure_detail
    return report


def _exec_step(step: Dict[str, Any], op: str, tree_hwnd: int,
               caps: Dict[str, Any], box: List[int],
               frames: Dict[str, Tuple[Any, Any]]) -> str:
    hwnd = _step_hwnd(step, tree_hwnd)
    if op == "focus":
        _guard_window(hwnd, "focus")
        ok = virtual_input.activate_window(hwnd, timeout=1.5)
        return "activate_window ok=%s" % ok
    if op == "wait_stable":
        out = viewport.wait_stable(
            hwnd, backend=step.get("backend"),
            timeout=float(_num(step, "timeout", 0.5, 60, default=6.0)
                          or 6.0),
            stable_frames=int(_num(step, "stable_frames", 1, 10,
                                   default=None) or 3)
            if step.get("stable_frames") is not None else None,
            stable_ratio=float(step["stable_ratio"])
            if step.get("stable_ratio") is not None else None)
        if not out.get("ok"):
            raise OperationTreeError(
                "wait_stable timeout: " + json_short(out),
                code="OPTREE_WAIT_TIMEOUT")
        return "stable polls=%s backend=%s" % (out.get("polls"),
                                               out.get("backend"))
    if op == "snapshot":
        snap = viewport.snapshot(hwnd, backend=step.get("backend"))
        if not snap.get("ok"):
            raise OperationTreeError(
                "snapshot failed: " + str(snap.get("error")),
                code="OPTREE_SNAPSHOT_FAILED")
        fname = str(step.get("frame") or ("f%d" % len(frames)))
        frames[fname] = (snap, window_title_safe(hwnd))
        return "frame=%r backend=%s" % (fname, snap.get("backend"))
    if op == "assert_change":
        keys = sorted(frames)
        if len(keys) < 2:
            raise OperationTreeError(
                "assert_change needs >=2 snapshot frames",
                code="OPTREE_BAD_VALUE")
        a = str(step.get("frames") or "") or None
        if a and "," in a:
            ka, kb = a.split(",", 1)
        else:
            ka, kb = keys[-2], keys[-1]
        if ka not in frames or kb not in frames:
            raise OperationTreeError(
                "unknown frames %r (have %s)" % (a, keys),
                code="OPTREE_BAD_VALUE")
        verdict = viewport.verify_change(frames[ka][0], frames[kb][0],
                                         min_ratio=step.get("min_ratio"),
                                         min_changed_px=step.get(
                                             "min_changed_px"))
        if not verdict.get("available"):
            raise OperationTreeError(
                "viewport unavailable: " + str(verdict.get("error")),
                code="OPTREE_UNVERIFIABLE")
        if not verdict.get("verified"):
            raise OperationTreeError(
                "viewport change below threshold: ratio=%.5f"
                % verdict.get("ratio", -1),
                code="OPTREE_ASSERT_FAILED")
        return "verified ratio=%.4f changed=%d" % (
            verdict.get("ratio", -1), verdict.get("changed_px", -1))
    if op == "assert_title":
        needle = str(step.get("contains") or step.get("text") or "")
        title = window_title_safe(hwnd)
        if needle and needle not in title:
            raise OperationTreeError(
                "title %r does not contain %r" % (title[:160], needle),
                code="OPTREE_ASSERT_FAILED")
        return "title ok: %r" % title[:120]
    if op == "sleep":
        seconds = float(_num(step, "seconds", 0.0, MAX_SLEEP_S,
                             default=None)
                        if step.get("seconds") is not None
                        else (_num(step, "ms", 0, MAX_SLEEP_S * 1000,
                                   default=100) or 100) / 1000.0)
        time.sleep(min(max(seconds, 0.0), MAX_SLEEP_S))
        return "sleep %.2fs" % seconds
    if op == "release_keys":
        from . import backend as _backend
        _backend.release_all_modifiers()
        _backend.release_pointer_buttons()
        return "modifiers+pointer released"
    # ---- 输入类：全部走 controller.run_action（零旁路） ----
    if op in INPUT_OPS:
        if op in ("key", "hotkey", "type"):
            _guard_window(hwnd, op)
        payload = _payload(step, op, hwnd, caps, box)
        result = controller.run_action(payload)
        vc = result.get("viewport_change")
        excerpt = {"channel": result.get("channel"),
                   "elapsed_ms": result.get("elapsed_ms")}
        if op == "drag":
            excerpt["points"] = len(result.get("trajectory") or [])
        if op == "key":
            excerpt["virtual"] = (result.get("virtual") or {}).get("op")
        if vc is not None:
            excerpt["viewport_change"] = vc
        return json_short(excerpt)
    raise OperationTreeError("unhandled op %r" % op)


def window_title_safe(hwnd: int) -> str:
    try:
        from . import backend as _backend
        import win32gui
        return win32gui.GetWindowText(int(hwnd))
    except Exception:  # noqa: BLE001
        return ""


def json_short(obj: Any) -> str:
    import json
    try:
        return json.dumps(obj, ensure_ascii=False)[:300]
    except (TypeError, ValueError):
        return str(obj)[:300]
