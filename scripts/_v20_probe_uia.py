"""v0.20 UIA 覆盖对照：Tk 3D / OpenGL 视口 / 经典 Win32 标准控件。

结论目标：
- Tk Canvas 与 OpenGL 视口：UIA 只有窗口壳（标题栏/系统菜单/最小化按钮），
  视口内部 0 个控件 → 3D 内容必须靠视觉；
- 经典 Win32：MenuBar/File/Edit/View/MenuItem/EditControl/ButtonControl
  完整可见，且 BoundingRectangle 为物理像素 → 菜单栏/属性面板可 UIA 精准点击；
- ControlFromPoint 在视口中心只能拿到 WindowControl，在 EDIT 上能拿到
  EditControl——UIA 适合「标准控件」，不适合「3D 画布」。

跑法：.venv\\Scripts\\python.exe scripts\\_v20_probe_uia.py
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

os.environ["GHOST_READ_ONLY_MODE"] = "false"

try:
    if sys.platform == "win32":
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
except OSError:
    pass

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import win32con  # noqa: E402
import win32gui  # noqa: E402

from app.core import virtual_input  # noqa: E402

DATA = ROOT / "data"
RESULTS: List[Tuple[str, bool, str]] = []
PROCS: List[subprocess.Popen] = []
CHROME = {"WindowControl", "TitleBarControl", "MenuBarControl",
          "MenuItemControl", "ButtonControl"}


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                        ("  | " + detail) if detail else ""), flush=True)
    return bool(ok)


def start_script(script: str, stem: str) -> Tuple[subprocess.Popen, Dict[str, Any]]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        [sys.executable, "-u", str(ROOT / "scripts" / script), stem],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env)
    PROCS.append(proc)
    q: "queue.Queue[str]" = queue.Queue()
    errs: List[str] = []

    def reader(pipe, is_err=False):
        for line in pipe:
            if is_err:
                errs.append(line.rstrip())
            else:
                q.put(line.rstrip())

    threading.Thread(target=reader, args=(proc.stdout,), daemon=True).start()
    threading.Thread(target=reader, args=(proc.stderr, True), daemon=True).start()
    deadline = time.time() + 25
    while time.time() < deadline:
        try:
            line = q.get(timeout=0.25)
        except queue.Empty:
            if proc.poll() is not None:
                break
            continue
        if line.startswith("READY "):
            return proc, json.loads(line[6:])
    raise RuntimeError("%s failed:\n%s" % (script, "\n".join(errs[-15:])))


def stop_target(info: Dict[str, Any]) -> None:
    hwnd = int(info.get("hwnd") or 0)
    if hwnd and win32gui.IsWindow(hwnd):
        try:
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        except Exception:  # noqa: BLE001
            pass
    time.sleep(0.35)


def ensure_fg(hwnd: int) -> bool:
    if win32gui.GetForegroundWindow() == hwnd:
        return True
    virtual_input.activate_window(hwnd, timeout=1.5)
    time.sleep(0.2)
    return win32gui.GetForegroundWindow() == hwnd


def uia_tree(hwnd: int, max_depth: int = 4,
             max_nodes: int = 120) -> Dict[str, Any]:
    import uiautomation as auto
    auto.SetGlobalSearchTimeout(2.0)
    started = time.perf_counter()
    root = auto.ControlFromHandle(hwnd)
    if root is None:
        return {"ok": False, "nodes": [], "latency_ms": 0}
    nodes: List[Dict[str, Any]] = []

    def walk(ctrl, depth: int) -> None:
        if depth > max_depth or len(nodes) >= max_nodes:
            return
        try:
            rect = ctrl.BoundingRectangle
            node = {
                "depth": depth,
                "type": ctrl.ControlTypeName,
                "name": ctrl.Name,
                "automation_id": ctrl.AutomationId,
                "class": ctrl.ClassName,
                "rect": [int(rect.left), int(rect.top),
                         int(rect.right), int(rect.bottom)],
            }
            nodes.append(node)
            for child in ctrl.GetChildren():
                walk(child, depth + 1)
        except Exception as exc:  # noqa: BLE001
            nodes.append({"depth": depth, "type": "ERROR",
                          "name": repr(exc)[:120], "rect": [0, 0, 0, 0]})

    walk(root, 0)
    return {"ok": True, "nodes": nodes,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1)}


def content_nodes(tree: Dict[str, Any], client: List[int],
                  allow_native: bool = False) -> List[Dict[str, Any]]:
    lx, ly, lw, lh = [int(v) for v in client]
    out = []
    for node in tree.get("nodes", []):
        rect = node.get("rect") or [0, 0, 0, 0]
        intersects = (rect[2] > lx and rect[0] < lx + lw
                      and rect[3] > ly and rect[1] < ly + lh)
        if node.get("depth", 0) <= 0 or not intersects:
            continue
        ntype = node.get("type")
        if ntype in CHROME and not allow_native:
            continue
        if ntype == "MenuBarControl" and allow_native:
            out.append(node)
            continue
        if ntype in CHROME and allow_native:
            # 原生标准控件的 MenuItem/Button 也在客户区外或系统菜单位置；
            # 这里只保留 EDIT/BUTTON/STATIC 等真正内容控件。
            if ntype == "ButtonControl" and rect[1] >= ly:
                out.append(node)
            continue
        out.append(node)
    return out


def control_at(x: int, y: int) -> Dict[str, Any]:
    import uiautomation as auto
    auto.SetGlobalSearchTimeout(2.0)
    ctrl = auto.ControlFromPoint(x, y)
    if ctrl is None:
        return {"type": None, "name": None}
    try:
        rect = ctrl.BoundingRectangle
        return {"type": ctrl.ControlTypeName, "name": ctrl.Name,
                "class": ctrl.ClassName,
                "rect": [int(rect.left), int(rect.top),
                         int(rect.right), int(rect.bottom)]}
    except Exception as exc:  # noqa: BLE001
        return {"type": "ERROR", "name": repr(exc)}


def summarize(name: str, tree: Dict[str, Any], client: List[int],
              allow_native: bool = False) -> None:
    nodes = tree.get("nodes", [])
    content = content_nodes(tree, client, allow_native=allow_native)
    types = {}
    for node in nodes:
        types[node.get("type")] = types.get(node.get("type"), 0) + 1
    print("%s: nodes=%d content=%d latency=%.1fms types=%s"
          % (name, len(nodes), len(content), tree.get("latency_ms", 0),
             json.dumps(types, ensure_ascii=False)), flush=True)
    names = [n.get("name") for n in nodes
             if n.get("type") in ("MenuItemControl", "EditControl",
                                  "ButtonControl", "StaticControl")]
    print("  control names: " + json.dumps(names[:20], ensure_ascii=False),
          flush=True)


def actionable_content(tree: Dict[str, Any],
                       client: List[int]) -> List[Dict[str, Any]]:
    """内容区里真正有语义/可操作的 UIA 节点。

    Tk 会把每个 widget 暴露成无名 PaneControl/ImageControl（TkChild/Static），
    这不是可操作控件；没有 Name/AutomationId 又只是 Pane/Image 的节点不计。
    """
    out = []
    for node in content_nodes(tree, client):
        ntype = str(node.get("type") or "")
        name = str(node.get("name") or "")
        auto_id = str(node.get("automation_id") or "")
        if ntype in ("PaneControl", "ImageControl") and not name and not auto_id:
            continue
        out.append(node)
    return out



def main() -> int:
    print("v0.20 UIA probe | python=" + sys.executable)
    tk_info: Optional[Dict[str, Any]] = None
    gl_info: Optional[Dict[str, Any]] = None
    win_info: Optional[Dict[str, Any]] = None
    try:
        try:
            import uiautomation  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            check("0 uiautomation 可导入", False, repr(exc))
            return 2
        check("0 uiautomation 可导入", True, "")

        # ---- Tk 3D 视口 ----
        _, tk_info = start_script("_v20_3d_target.py", "uia-tk")
        tk_hwnd = int(tk_info["hwnd"])
        ensure_fg(tk_hwnd)
        tk_tree = uia_tree(tk_hwnd)
        summarize("Tk 3D", tk_tree, tk_info["canvas"])
        tk_content = actionable_content(tk_tree, tk_info["canvas"])
        check("1 Tk Canvas 视口内部 0 个可操作 UIA 控件（纯视觉）",
              len(tk_content) == 0,
              "actionable=%d (无名 Pane/Image 不计)" % len(tk_content))
        cx = int(tk_info["canvas"][0] + tk_info["canvas"][2] / 2)
        cy = int(tk_info["canvas"][1] + tk_info["canvas"][3] / 2)
        tk_at = control_at(cx, cy)
        print("  ControlFromPoint(Tk viewport) = "
              + json.dumps(tk_at, ensure_ascii=False), flush=True)
        check("2 Tk 视口中心只能命中窗口/面板，不是可交互控件",
              tk_at.get("type") in (None, "WindowControl", "PaneControl"),
              "type=%s name=%r" % (tk_at.get("type"), tk_at.get("name")))
        stop_target(tk_info)

        # ---- OpenGL 视口 ----
        _, gl_info = start_script("_v20_gl_target.py", "uia-gl")
        gl_hwnd = int(gl_info["hwnd"])
        ensure_fg(gl_hwnd)
        gl_tree = uia_tree(gl_hwnd)
        summarize("OpenGL", gl_tree, gl_info["client"])
        gl_content = content_nodes(gl_tree, gl_info["client"])
        check("3 OpenGL 视口内部 0 个 UIA 控件（纯视觉）",
              len(gl_content) == 0, "content=%d" % len(gl_content))
        gx = int(gl_info["client"][0] + gl_info["client"][2] / 2)
        gy = int(gl_info["client"][1] + gl_info["client"][3] / 2)
        gl_at = control_at(gx, gy)
        print("  ControlFromPoint(GL viewport) = "
              + json.dumps(gl_at, ensure_ascii=False), flush=True)
        check("4 OpenGL 视口中心只能命中窗口，不是可交互控件",
              gl_at.get("type") in (None, "WindowControl", "PaneControl"),
              "type=%s name=%r" % (gl_at.get("type"), gl_at.get("name")))
        stop_target(gl_info)

        # ---- 经典 Win32 标准控件 ----
        _, win_info = start_script("_v20_uia_target.py", "uia-win")
        win_hwnd = int(win_info["hwnd"])
        ensure_fg(win_hwnd)
        win_tree = uia_tree(win_hwnd)
        summarize("Win32", win_tree, win_info["client"], allow_native=True)
        nodes = win_tree.get("nodes", [])
        names = {str(n.get("name") or "") for n in nodes}
        types = {str(n.get("type") or "") for n in nodes}
        check("5 Win32 菜单栏/菜单项可枚举（File/Edit/View）",
              {"File", "Edit", "View"}.issubset(names)
              and "MenuItemControl" in types,
              "names=%s" % json.dumps(sorted(n for n in names if n)[:20],
                                      ensure_ascii=False))
        check("6 Win32 原生 EDIT/BUTTON 可枚举（Apply/Reset）",
              {"Apply", "Reset"}.issubset(names)
              and "EditControl" in types and "ButtonControl" in types,
              "types=%s" % json.dumps(sorted(t for t in types if t),
                                      ensure_ascii=False))
        # 坐标：EDIT 的 UIA 矩形应等于其窗口矩形（物理像素）
        edit_hwnd = int(win_info.get("edit") or 0)
        edit_nodes = [n for n in nodes if n.get("type") == "EditControl"]
        if edit_hwnd and edit_nodes:
            wr = win32gui.GetWindowRect(edit_hwnd)
            rect = edit_nodes[0].get("rect") or [0, 0, 0, 0]
            delta = max(abs(rect[i] - wr[i]) for i in range(4))
            check("7 UIA BoundingRectangle 为物理像素（EDIT 与 GetWindowRect 对齐）",
                  delta <= 2,
                  "uia=%s win32=%s delta=%dpx" % (rect, list(wr), delta))
            ex = int((rect[0] + rect[2]) / 2)
            ey = int((rect[1] + rect[3]) / 2)
            at = control_at(ex, ey)
            print("  ControlFromPoint(EDIT) = "
                  + json.dumps(at, ensure_ascii=False), flush=True)
            check("8 UIA 可精准命中 EDIT 控件",
                  at.get("type") == "EditControl",
                  "type=%s name=%r" % (at.get("type"), at.get("name")))
        else:
            check("7 UIA BoundingRectangle 为物理像素", False,
                  "edit_hwnd=%s edit_nodes=%d"
                  % (edit_hwnd, len(edit_nodes)))
            check("8 UIA 可精准命中 EDIT 控件", False, "no edit node")

        # 自绘视口区中心：应只命中 WindowControl
        vx = int(win_info["client"][0] + win_info["client"][2] * 0.78)
        vy = int(win_info["client"][1] + win_info["client"][3] * 0.5)
        vat = control_at(vx, vy)
        print("  ControlFromPoint(Win32 custom viewport) = "
              + json.dumps(vat, ensure_ascii=False), flush=True)
        check("9 Win32 自绘视口中心只命中窗口（无内部控件）",
              vat.get("type") in (None, "WindowControl", "PaneControl"),
              "type=%s" % vat.get("type"))

        # 延迟
        check("10 UIA 树枚举耗时可接受（<1500ms）",
              win_tree.get("latency_ms", 9999) < 1500,
              "latency=%.1fms" % win_tree.get("latency_ms", -1))

        (DATA / "_v20_uia_probe.json").write_text(json.dumps({
            "tk": tk_tree, "gl": gl_tree, "win32": win_tree,
            "tk_at": tk_at, "gl_at": gl_at, "win_at": vat,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("Z 探针无异常完成", False, repr(exc))
    finally:
        for info in (tk_info, gl_info, win_info):
            if info:
                stop_target(info)
        for proc in PROCS:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()

    failed = [r for r in RESULTS if not r[1]]
    print("\n==== %d/%d PASS ====" % (len(RESULTS) - len(failed), len(RESULTS)))
    for name, _ok, detail in failed:
        print("FAILED: %s | %s" % (name, detail))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
