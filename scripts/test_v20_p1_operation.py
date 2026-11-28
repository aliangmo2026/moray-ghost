"""v0.20 P1 验收：UIA 传感器 + 操作树执行器。

覆盖：
  U UIA 熔断单元：连续失败 → OPEN → 冷却拒绝 → 复位；
  W UIA 实弹：经典 Win32 靶窗树/元素（File/Edit/View + Apply/Reset）、
    control_at 命中 EDIT、GL 视口 0 内容控件、受保护标题在调用前拒绝；
  T 操作树：规格校验 400、focus+orbit（expect_change）、虚拟键序列
    （assert_title XF）、GL 组合树（orbit+GX10Enter）、失败清理栈
    （on_failure Esc）、受保护窗 focus 拒绝、snapshot→assert_change。

跑法：.venv\\Scripts\\python.exe scripts\\test_v20_p1_operation.py
"""
from __future__ import annotations

import ctypes
import json
import os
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

import pyautogui  # noqa: E402
import win32con  # noqa: E402
import win32gui  # noqa: E402

from app.core import (  # noqa: E402
    config, controller, operation_tree, uia_driver, viewport, virtual_input,
    window_locator,
)

DATA = ROOT / "data"
RESULTS: List[Tuple[str, bool, str]] = []
PROCS: List[subprocess.Popen] = []
PY = sys.executable
CAPS_PY = {"allowed_windows": ["python.exe"]}
TK_TARGET = ROOT / "scripts" / "_v20_3d_target.py"
GL_TARGET = ROOT / "scripts" / "_v20_gl_target.py"
WIN_TARGET = ROOT / "scripts" / "_v20_uia_target.py"

pyautogui.PAUSE = 0.0


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                        ("  | " + detail) if detail else ""), flush=True)
    return bool(ok)


def start_fixture(script: Path, stem: str
                  ) -> Tuple[subprocess.Popen, Dict[str, Any]]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["GHOST_READ_ONLY_MODE"] = "false"
    proc = subprocess.Popen(
        [PY, "-u", str(script), stem, str(DATA / ("_v20_%s.jsonl" % stem))],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env)
    PROCS.append(proc)
    import queue
    q: "queue.Queue[str]" = queue.Queue()
    errs: List[str] = []

    def reader(pipe, is_err=False):  # noqa: ANN001
        for line in pipe:
            if is_err:
                errs.append(line.rstrip())
            else:
                q.put(line.rstrip())

    threading.Thread(target=reader, args=(proc.stdout,), daemon=True).start()
    threading.Thread(target=reader, args=(proc.stderr, True), daemon=True).start()
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            line = q.get(timeout=0.25)
        except queue.Empty:
            if proc.poll() is not None:
                break
            continue
        if line.startswith("READY "):
            return proc, json.loads(line[6:])
    raise RuntimeError("%s failed:\n%s" % (script.name,
                                           "\n".join(errs[-12:])))


def stop_target(info: Optional[Dict[str, Any]]) -> None:
    if not info:
        return
    hwnd = int(info.get("hwnd") or 0)
    if hwnd and win32gui.IsWindow(hwnd):
        try:
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        except Exception:  # noqa: BLE001
            pass
    time.sleep(0.3)


def ensure_fg(hwnd: int) -> bool:
    if win32gui.GetForegroundWindow() == hwnd:
        return True
    virtual_input.activate_window(hwnd, timeout=1.5)
    time.sleep(0.15)
    return win32gui.GetForegroundWindow() == hwnd


def parse_title(hwnd: int) -> Dict[str, Any]:
    fields: Dict[str, Any] = {"_title": win32gui.GetWindowText(hwnd)}
    for part in fields["_title"].split("|")[1:]:
        key, _, value = part.partition(":")
        fields[key] = value
    for key in ("Y", "P", "K", "IG", "SV", "CN", "CM"):
        try:
            fields[key] = int(float(fields.get(key, 0)))
        except (TypeError, ValueError):
            fields[key] = 0
    for key in ("XF",):
        try:
            fields[key] = float(fields.get(key, 0))
        except (TypeError, ValueError):
            fields[key] = 0.0
    return fields


def center(client: List[int]) -> Tuple[int, int]:
    return (int(client[0] + client[2] * 0.5), int(client[1] + client[3] * 0.5))


def expect_error(fn, exc_type) -> Tuple[bool, str]:
    try:
        fn()
        return False, "no error raised"
    except exc_type as exc:
        return True, type(exc).__name__ + ": " + str(exc)[:110]
    except Exception as exc:  # noqa: BLE001
        return False, "wrong error: " + type(exc).__name__ + ": " + str(exc)[:110]


# ---------------------------------------------------------------------------
# U UIA 熔断单元
# ---------------------------------------------------------------------------

def part_u() -> None:
    print("\n-- U UIA 熔断单元 --")
    uia_driver.reset_breaker()
    ok, detail = expect_error(
        lambda: uia_driver._run_uia_job(
            lambda auto: (_ for _ in ()).throw(RuntimeError("boom")), 2.0),
        RuntimeError)
    # _run_uia_job 把 fn 异常转成 dict（不抛给调用方）——诚实错误通道
    out = uia_driver._run_uia_job(
        lambda auto: (_ for _ in ()).throw(RuntimeError("boom")), 2.0)
    check("U1 工作线程异常 → UIA_CALL_FAILED",
          not out["ok"] and out["error"] == "UIA_CALL_FAILED",
          json.dumps(out, ensure_ascii=False)[:140])

    def slow(auto):
        time.sleep(1.5)
        return {"ok": True}

    out2 = uia_driver._run_uia_job(slow, 0.3)
    check("U2 挂起调用 → UIA_TIMEOUT",
          not out2["ok"] and out2["error"] == "UIA_TIMEOUT",
          "elapsed=%sms" % out2.get("elapsed_ms"))

    out3 = uia_driver._run_uia_job(
        lambda auto: (_ for _ in ()).throw(RuntimeError("boom2")), 2.0)
    check("U3 连续失败达阈值 → 熔断 OPEN",
          not out3["ok"] and out3["error"] == "UIA_BREAKER_OPEN",
          json.dumps(uia_driver.breaker_status()))
    out4 = uia_driver.tree(123456)
    check("U4 熔断期间直接拒绝（先于窗口守卫/任何 UIA 调用）",
          not out4["ok"] and out4["error"] == "UIA_BREAKER_OPEN",
          out4.get("detail", "")[:100])
    uia_driver.reset_breaker()
    check("U5 reset_breaker 复位",
          uia_driver.breaker_status()["failures"] == 0, "reset ok")


# ---------------------------------------------------------------------------
# W UIA 实弹
# ---------------------------------------------------------------------------

def part_w(win_info: Dict[str, Any], gl_info: Optional[Dict[str, Any]]) -> None:
    print("\n-- W UIA 实弹（经典 Win32 / OpenGL / 保护窗拒绝） --")
    win_hwnd = int(win_info["hwnd"])
    uia_driver.reset_breaker()
    ensure_fg(win_hwnd)  # GL 靶窗可能盖在上面：control_at 需要真实顶层

    out = uia_driver.tree(win_hwnd)
    names = {str(n.get("name") or "") for n in out.get("nodes", [])}
    types = {str(n.get("type") or "") for n in out.get("nodes", [])}
    check("W1 UIA tree(win32) 枚举成功",
          out.get("ok") and "File" in names and "Edit" in names,
          "nodes=%s latency=%sms" % (out.get("count"),
                                     out.get("elapsed_ms")))

    els = uia_driver.elements(win_hwnd)
    el_names = {str(e.get("name") or "") for e in els.get("elements", [])}
    check("W2 elements() 过滤镶边并找到 Apply/Reset/菜单项",
          els.get("ok") and {"Apply", "Reset", "File", "Edit", "View"}
          .issubset(el_names),
          "count=%s latency=%sms" % (els.get("count"), els.get("elapsed_ms")))

    edit_nodes = [e for e in els.get("elements", [])
                  if e.get("type") == "EditControl"]
    if edit_nodes:
        rect = edit_nodes[0]["rect"]
        at = uia_driver.control_at((rect[0] + rect[2]) // 2,
                                   (rect[1] + rect[3]) // 2)
        hit = at.get("hit") or {}
        check("W3 control_at 精准命中 EDIT",
              at.get("ok") and hit.get("type") == "EditControl",
              "type=%s rect=%s" % (hit.get("type"), hit.get("rect")))
    else:
        check("W3 control_at 精准命中 EDIT", False, "no EditControl node")

    if gl_info:
        gl_out = uia_driver.elements(int(gl_info["hwnd"]))
        check("W4 GL 视口 0 内容控件（纯视觉边界）",
              gl_out.get("ok") and gl_out.get("count") == 0,
              "count=%s latency=%sms" % (gl_out.get("count"),
                                         gl_out.get("elapsed_ms")))
    else:
        check("W4 GL 视口 0 内容控件（跳过：无 GL 夹具）", True, "")

    # 受保护标题：调用前拒绝（monkeypatch 判定函数，零 UIA 调用）
    orig = window_locator.protected_title_token
    try:
        window_locator.protected_title_token = (
            lambda text, _orig=orig: "微信" if _orig(text) else "微信")
        denied = uia_driver.tree(win_hwnd)
        check("W5 受保护标题 → 调用前 UIA_PROTECTED_WINDOW",
              not denied["ok"] and denied["error"] == "UIA_PROTECTED_WINDOW",
              denied.get("detail", "")[:120])
        denied2 = uia_driver.elements(win_hwnd)
        check("W6 elements() 同样先过保护门",
              not denied2["ok"] and denied2["error"] == "UIA_PROTECTED_WINDOW",
              denied2.get("error", ""))
    finally:
        window_locator.protected_title_token = orig
    uia_driver.reset_breaker()


# ---------------------------------------------------------------------------
# T 操作树
# ---------------------------------------------------------------------------

def part_t(tk_info: Dict[str, Any], win_info: Dict[str, Any],
           gl_info: Optional[Dict[str, Any]]) -> None:
    print("\n-- T 操作树执行器 --")
    tk_hwnd = int(tk_info["hwnd"])
    tk_client = list(tk_info["canvas"])
    win_hwnd = int(win_info["hwnd"])
    ensure_fg(tk_hwnd)

    # T1 规格校验（零输入）
    ok, detail = expect_error(
        lambda: operation_tree.run_tree({"name": "x", "steps": [
            {"op": "key", "key": "g"}]}),
        operation_tree.OperationTreeError)
    check("T1 无 hwnd/无 capabilities → 400", ok, detail)
    ok, detail = expect_error(
        lambda: operation_tree.run_tree({
            "name": "x", "hwnd": tk_hwnd, "capabilities": CAPS_PY,
            "steps": [{"op": "explode"}]}),
        operation_tree.OperationTreeError)
    check("T2 未知 op → 400", ok, detail)
    ok, detail = expect_error(
        lambda: operation_tree.run_tree({
            "name": "x", "hwnd": tk_hwnd, "capabilities": CAPS_PY,
            "steps": [{"op": "drag", "button": "nope",
                       "from_frac": [0.5, 0.5], "dx": 10}]}),
        operation_tree.OperationTreeError)
    check("T3 非法 drag button → 400（执行前）", ok, detail)

    # T4 focus + 中键 orbit 树（expect_change）
    ensure_fg(tk_hwnd)
    before = parse_title(tk_hwnd)
    report = operation_tree.run_tree({
        "name": "orbit", "hwnd": tk_hwnd, "capabilities": CAPS_PY,
        "steps": [
            {"op": "focus"},
            {"op": "drag", "button": "middle", "from_frac": [0.5, 0.5],
             "dx": 200, "dy": 70, "steps": 40, "duration_ms": 500,
             "expect_change": True},
        ]})
    after = parse_title(tk_hwnd)
    orbit_step = (report.get("steps") or [{}])[-1]
    vc = orbit_step.get("detail") or ""
    check("T4 操作树 focus+orbit 成功",
          report.get("ok") and abs(after["Y"] - before["Y"]) >= 20,
          "dyaw=%+d steps=%s" % (after["Y"] - before["Y"],
                                 len(report.get("steps") or [])))
    check("T5 树内 drag expect_change 断言通过",
          '"verified": true' in str(vc), vc[:140])

    # T6 虚拟键序列树 + assert_title
    ensure_fg(tk_hwnd)
    report = operation_tree.run_tree({
        "name": "rotate45", "hwnd": tk_hwnd, "capabilities": CAPS_PY,
        "steps": [
            {"op": "move", "frac": [0.5, 0.5]},
            {"op": "key", "key": "escape", "channel": "virtual"},
            {"op": "key", "key": "r", "channel": "virtual"},
            {"op": "key", "key": "x", "channel": "virtual"},
            {"op": "key", "key": "4", "channel": "virtual"},
            {"op": "key", "key": "5", "channel": "virtual"},
            {"op": "key", "key": "enter", "channel": "virtual"},
            {"op": "assert_title", "contains": "XF:45.00"},
        ]})
    check("T6 键序列树 R X 4 5 Enter + assert_title XF=45",
          report.get("ok"), json.dumps(report.get("failure") or "",
                                       ensure_ascii=False)[:150])

    # T7 snapshot → assert_change
    ensure_fg(tk_hwnd)
    report = operation_tree.run_tree({
        "name": "snap_assert", "hwnd": tk_hwnd, "capabilities": CAPS_PY,
        "steps": [
            {"op": "snapshot", "frame": "a"},
            {"op": "drag", "button": "middle", "from_frac": [0.4, 0.5],
             "dx": 160, "dy": 60, "steps": 30, "duration_ms": 400},
            {"op": "snapshot", "frame": "b"},
            {"op": "assert_change", "frames": "a,b"},
        ]})
    check("T7 snapshot→assert_change 判定视图变化",
          report.get("ok"), json.dumps(report.get("failure") or "",
                                       ensure_ascii=False)[:150])

    # T8 失败路径：坏键名 → on_failure 清理栈（Esc 投递）+ failed_step
    ensure_fg(tk_hwnd)
    before = parse_title(tk_hwnd)
    report = operation_tree.run_tree({
        "name": "bad_key", "hwnd": tk_hwnd, "capabilities": CAPS_PY,
        "steps": [
            {"op": "key", "key": "nope", "channel": "virtual"},
            {"op": "key", "key": "enter", "channel": "virtual"},
        ],
        "on_failure": [
            {"op": "key", "key": "escape", "channel": "virtual"},
            {"op": "release_keys"},
        ]})
    after = parse_title(tk_hwnd)
    cleanups = [s for s in report.get("steps", []) if s.get("cleanup")]
    check("T8 失败即停 + failed_step 如实上报",
          not report.get("ok") and report.get("failed_step") == 0
          and after["K"] - before["K"] == 1,
          "failed=%s failure=%s" % (report.get("failed_step"),
                                    str(report.get("failure"))[:80]))
    check("T9 on_failure 清理栈执行（Esc + release_keys）",
          len(cleanups) >= 2 and all(c.get("ok") for c in cleanups),
          "cleanup=%d" % len(cleanups))

    # T10 受保护窗 focus 拒绝（monkeypatch，零输入）
    orig = window_locator.protected_title_token
    try:
        window_locator.protected_title_token = (
            lambda text, _orig=orig: "银行" if _orig(text) else "银行")
        report = operation_tree.run_tree({
            "name": "bad_focus", "hwnd": tk_hwnd,
            "capabilities": CAPS_PY,
            "steps": [{"op": "focus"}]})
        check("T10 受保护标题 focus → 报告拒绝（零输入）",
              not report.get("ok")
              and "OPTREE_PROTECTED_WINDOW" in str(report.get("failure")),
              str(report.get("failure"))[:120])
    finally:
        window_locator.protected_title_token = orig

    # T11 GL 组合树：wait_stable → orbit(expect_change) → GX10Enter → 断言
    if gl_info:
        gl_hwnd = int(gl_info["hwnd"])
        ensure_fg(gl_hwnd)
        time.sleep(0.8)
        report = operation_tree.run_tree({
            "name": "gl_orbit_move", "hwnd": gl_hwnd,
            "capabilities": CAPS_PY,
            "steps": [
                {"op": "focus"},
                {"op": "wait_stable", "timeout": 8},
                {"op": "drag", "button": "middle",
                 "from_frac": [0.5, 0.55], "dx": 220, "dy": 80,
                 "steps": 54, "duration_ms": 800, "expect_change": True},
                {"op": "move", "frac": [0.5, 0.5]},
                {"op": "key", "key": "g", "channel": "virtual"},
                {"op": "key", "key": "x", "channel": "virtual"},
                {"op": "key", "key": "1", "channel": "virtual"},
                {"op": "key", "key": "0", "channel": "virtual"},
                {"op": "key", "key": "enter", "channel": "virtual"},
                {"op": "assert_title", "contains": "XF:10.00"},
            ]})
        steps_ok = [s.get("ok") for s in report.get("steps", [])]
        check("T11 GL 组合树（orbit + G X 1 0 Enter）全链路成功",
              report.get("ok"),
              "steps=%s failure=%s" % (steps_ok,
                                       str(report.get("failure"))[:120]))
    else:
        check("T11 GL 组合树（跳过：无 GL 夹具）", True, "")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> int:
    print("v0.20 P1 acceptance | python=%s" % PY)
    tk_info: Optional[Dict[str, Any]] = None
    win_info: Optional[Dict[str, Any]] = None
    gl_info: Optional[Dict[str, Any]] = None
    tk_proc: Optional[subprocess.Popen] = None
    try:
        tk_proc, tk_info = start_fixture(TK_TARGET, "p1-tk")
        check("0 Tk 3D 靶窗启动", int(tk_info["hwnd"]) > 0,
              "hwnd=%s" % tk_info["hwnd"])
        _, win_info = start_fixture(WIN_TARGET, "p1-win")
        check("0b 经典 Win32 靶窗启动", int(win_info["hwnd"]) > 0,
              "hwnd=%s" % win_info["hwnd"])
        try:
            _, gl_info = start_fixture(GL_TARGET, "p1-gl")
            ensure_fg(int(gl_info["hwnd"]))
            time.sleep(0.8)
            check("0c OpenGL 靶窗启动", int(gl_info["hwnd"]) > 0,
                  "hwnd=%s" % gl_info["hwnd"])
        except RuntimeError as exc:
            print("GL fixture unavailable: %s" % exc)
            gl_info = None

        part_u()
        part_w(win_info, gl_info)
        part_t(tk_info, win_info, gl_info)
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("Z P1 套件无异常完成", False, repr(exc))
    finally:
        for info in (tk_info, win_info, gl_info):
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
