"""UIA 传感器（v0.20 P1）：菜单栏/属性面板等标准控件的只读读取层。

能力边界（v0.20 探针 scripts/_v20_probe_uia.py 实证）：
- 经典 Win32 的 MenuBar/MenuItem/Edit/Button 完整可枚举，BoundingRectangle
  与 GetWindowRect 物理像素零偏差 → 菜单/属性面板可精准定位；
- Tk/OpenGL 视口内部 0 个可操作控件——3D 视口内容必须靠视觉（GUI RAG）；
- OpenGL 窗口树枚举 ~1s（Tk 63ms），个别窗口会让 UIA 调用无限挂起
  → 硬超时 + 熔断是硬要求。

实现：每次调用起独立 STA 工作线程（comtypes.CoInitialize）跑 UIA，主线程
带超时等待；超时即放弃（孤儿线程随调用自然消亡，进程退出兜底），并计入
熔断——连续失败/超时 UIA_BREAKER_THRESHOLD 次 → 拒绝新请求
UIA_BREAKER_COOLDOWN 秒，冷却后放行一个探路请求，成功即恢复。

隐私红线（v0.19 同一边界的读取版）：标题命中 GHOST_PROTECTED_TITLES
（微信/支付宝/银行/密码）或 PRIVATE_WINDOW_TITLE_TOKENS（莫光良/肖悦）的
窗口**只允许窗口元数据，绝不做内容树枚举**——tree/elements/control_at
在发起任何 UIA 调用之前直接 ok=False code=UIA_PROTECTED_WINDOW。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import win32gui

from . import config, privacy, window_locator

LOG = logging.getLogger("moray-ghost.uia")

# UIA 看不见 3D 视口内容；这些是窗口镶边（v0.20 探针结论）。
CHROME_TYPES = {"WindowControl", "TitleBarControl", "MenuBarControl",
                "MenuItemControl", "ButtonControl"}
# 系统镶边按【名字】过滤（Menu/Button 本身是可操作控件——File/Apply 都是）；
# 只有窗口镶边（最小化/最大化/关闭/系统菜单）才该被剔除。
_CHROME_NAMES = {"最小化", "最大化", "关闭", "系统"}

# 无名 Pane/Image（Tk 的 TkChild/Static 壳）不构成可操作控件。
_NONACTIONABLE = {"PaneControl", "ImageControl"}


class UIAError(Exception):
    def __init__(self, detail: str, code: str = "UIA_ERROR", **data: Any):
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.data = data


# ---------------------------------------------------------------------------
# 熔断（连续失败 → 冷却 → 探路恢复）
# ---------------------------------------------------------------------------

_breaker_lock = threading.Lock()
_breaker_failures = 0
_breaker_open_until = 0.0


def _breaker_before() -> Optional[Dict[str, Any]]:
    global _breaker_open_until
    with _breaker_lock:
        if _breaker_failures < max(1, int(config.UIA_BREAKER_THRESHOLD)):
            return None
        now = time.monotonic()
        if now >= _breaker_open_until:
            # 冷却结束：放行一个探路请求（此处不重置计数，成功才复位）
            return None
        return {"ok": False, "error": "UIA_BREAKER_OPEN",
                "detail": ("uia breaker open after %d consecutive failures; "
                           "retry in %.1fs"
                           % (_breaker_failures,
                              _breaker_open_until - now)),
                "retry_after_s": round(_breaker_open_until - now, 1)}


def _breaker_after(ok: bool) -> None:
    global _breaker_failures, _breaker_open_until
    with _breaker_lock:
        if ok:
            _breaker_failures = 0
            _breaker_open_until = 0.0
            return
        _breaker_failures += 1
        if _breaker_failures >= max(1, int(config.UIA_BREAKER_THRESHOLD)):
            _breaker_open_until = time.monotonic() + \
                float(config.UIA_BREAKER_COOLDOWN)
            LOG.warning("uia breaker OPEN (failures=%d cooldown=%.1fs)",
                        _breaker_failures, config.UIA_BREAKER_COOLDOWN)


def breaker_status() -> Dict[str, Any]:
    with _breaker_lock:
        return {"failures": _breaker_failures,
                "threshold": int(config.UIA_BREAKER_THRESHOLD),
                "open_until_in": max(0.0, round(_breaker_open_until
                                                - time.monotonic(), 1))}


def reset_breaker() -> None:
    """测试/运维复位熔断（生产无需调用）。"""
    global _breaker_failures, _breaker_open_until
    with _breaker_lock:
        _breaker_failures = 0
        _breaker_open_until = 0.0


# ---------------------------------------------------------------------------
# 隐私/受保护窗口门（先于一切 UIA 调用）
# ---------------------------------------------------------------------------

def window_guard(hwnd: Any) -> Optional[str]:
    """返回拒绝码（UIA_PROTECTED_WINDOW / UIA_PRIVATE_WINDOW /
    UIA_WINDOW_GONE）或 None（放行）。只读标题，不做内容枚举。"""
    h = int(hwnd or 0)
    if h <= 0 or not win32gui.IsWindow(h):
        return "UIA_WINDOW_GONE"
    try:
        title = win32gui.GetWindowText(h)
    except Exception:  # noqa: BLE001
        return "UIA_WINDOW_GONE"
    if window_locator.protected_title_token(title):
        return "UIA_PROTECTED_WINDOW"
    if privacy.match_token(title):
        return "UIA_PRIVATE_WINDOW"
    return None


# ---------------------------------------------------------------------------
# UIA 调用（独立 STA 线程 + 硬超时）
# ---------------------------------------------------------------------------

def _run_uia_job(fn, timeout: float) -> Dict[str, Any]:
    """在一次性 STA 线程上执行 fn；超时放弃并计熔断（绝不假装成功）。"""
    gate = _breaker_before()
    if gate is not None:
        return gate
    box: Dict[str, Any] = {}
    evt = threading.Event()

    def _job() -> None:
        try:
            import comtypes
            try:
                comtypes.CoInitialize()
            except Exception:  # noqa: BLE001  已初始化/模式冲突：UIA 仍可用
                pass
            import uiautomation as auto
            box["value"] = fn(auto)
        except BaseException as exc:  # noqa: BLE001  工作线程异常原样带回
            box["error"] = type(exc).__name__ + ": " + str(exc)[:300]
        finally:
            evt.set()

    t0 = time.perf_counter()
    threading.Thread(target=_job, daemon=True,
                     name="moray-uia-job").start()
    if not evt.wait(max(0.2, float(timeout))):
        _breaker_after(False)
        return {"ok": False, "error": "UIA_TIMEOUT",
                "detail": "uia call exceeded " + format(timeout, ".1f") + "s",
                "elapsed_ms": int((time.perf_counter() - t0) * 1000)}
    elapsed = int((time.perf_counter() - t0) * 1000)
    if "error" in box:
        _breaker_after(False)
        return {"ok": False, "error": "UIA_CALL_FAILED",
                "detail": box["error"], "elapsed_ms": elapsed}
    _breaker_after(True)
    if isinstance(box["value"], dict):
        box["value"]["elapsed_ms"] = elapsed
        return box["value"]
    return {"ok": True, "value": box["value"], "elapsed_ms": elapsed}


def _walk_tree(auto, root, max_depth: int, max_nodes: int) -> List[Dict[str, Any]]:
    nodes: List[Dict[str, Any]] = []

    def walk(ctrl: Any, depth: int) -> None:
        if depth > max_depth or len(nodes) >= max_nodes:
            return
        try:
            rect = ctrl.BoundingRectangle
            nodes.append({
                "depth": depth,
                "type": ctrl.ControlTypeName,
                "name": ctrl.Name or "",
                "automation_id": ctrl.AutomationId or "",
                "class": ctrl.ClassName or "",
                "rect": [int(rect.left), int(rect.top),
                         int(rect.right), int(rect.bottom)],
            })
            for child in ctrl.GetChildren():
                walk(child, depth + 1)
        except Exception:  # noqa: BLE001  单节点失败不拖垮整树
            return

    walk(root, 0)
    return nodes


def tree(hwnd: Any, max_depth: Optional[int] = None,
         max_nodes: Optional[int] = None,
         timeout: Optional[float] = None) -> Dict[str, Any]:
    """枚举窗口 UIA 树（只读）。受保护/隐私窗口在调用前拒绝。"""
    if not config.UIA_ENABLED:
        return {"ok": False, "error": "UIA_DISABLED",
                "detail": "GHOST_UIA_ENABLED=false"}
    gate = _breaker_before()
    if gate is not None:
        gate.setdefault("hwnd", int(hwnd))
        return gate
    deny = window_guard(hwnd)
    if deny:
        return {"ok": False, "error": deny,
                "detail": "window content read denied before any UIA call "
                          "(protected/private window red line)"}
    depth = int(config.UIA_MAX_DEPTH if max_depth is None else max_depth)
    cap = int(config.UIA_MAX_NODES if max_nodes is None else max_nodes)
    to = float(config.UIA_TIMEOUT if timeout is None else timeout)

    def job(auto) -> Dict[str, Any]:
        root = auto.ControlFromHandle(int(hwnd))
        if root is None:
            return {"ok": False, "error": "UIA_NO_CONTROL",
                    "detail": "ControlFromHandle returned None"}
        nodes = _walk_tree(auto, root, depth, cap)
        return {"ok": True, "nodes": nodes, "count": len(nodes)}

    out = _run_uia_job(job, to)
    out.setdefault("hwnd", int(hwnd))
    return out


def elements(hwnd: Any, include_chrome: bool = False,
             timeout: Optional[float] = None) -> Dict[str, Any]:
    """可操作内容控件列表（过滤窗口镶边与无名 Pane/Image 壳）。

    供 GUI RAG 合并候选（P2 挂点）：rect 为物理像素屏幕坐标。
    """
    out = tree(hwnd, timeout=timeout)
    if not out.get("ok"):
        return out
    items: List[Dict[str, Any]] = []
    for node in out.get("nodes", []):
        ntype = str(node.get("type") or "")
        name = str(node.get("name") or "")
        if ntype == "TitleBarControl":
            continue
        if not include_chrome:
            if ntype in ("MenuBarControl", "MenuItemControl",
                         "ButtonControl") and name in _CHROME_NAMES:
                continue
            if ntype == "WindowControl":
                continue
        if (ntype in _NONACTIONABLE
                and not name and not node.get("automation_id")):
            continue
        items.append(node)
    return {"ok": True, "elements": items, "count": len(items),
            "elapsed_ms": out.get("elapsed_ms"), "hwnd": int(hwnd)}


def control_at(x: int, y: int,
               timeout: Optional[float] = None) -> Dict[str, Any]:
    """屏幕点 → UIA 控件摘要（只读；不含输入）。"""
    if not config.UIA_ENABLED:
        return {"ok": False, "error": "UIA_DISABLED",
                "detail": "GHOST_UIA_ENABLED=false"}

    def job(auto) -> Dict[str, Any]:
        ctrl = auto.ControlFromPoint(int(x), int(y))
        if ctrl is None:
            return {"ok": True, "hit": None}
        try:
            rect = ctrl.BoundingRectangle
            hit = {"type": ctrl.ControlTypeName, "name": ctrl.Name or "",
                   "class": ctrl.ClassName or "",
                   "automation_id": ctrl.AutomationId or "",
                   "rect": [int(rect.left), int(rect.top),
                            int(rect.right), int(rect.bottom)]}
        except Exception as exc:  # noqa: BLE001
            return {"ok": True, "hit": None, "detail": repr(exc)[:120]}
        return {"ok": True, "hit": hit}

    out = _run_uia_job(job, float(config.UIA_TIMEOUT if timeout is None
                                  else timeout))
    out["point"] = [int(x), int(y)]
    return out


def describe() -> Dict[str, Any]:
    return {"enabled": config.UIA_ENABLED,
            "timeout_s": config.UIA_TIMEOUT,
            "breaker": breaker_status()}
