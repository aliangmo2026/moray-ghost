"""v0.20 IME 绕行验证：3D 快捷键必须拿到真实 VK，而不是 VK_PROCESSKEY(229)。

背景（实测）：
- ``keyboard.write("g")`` → Tk 收到两个 KeyPress，keysym='??'、keycode=0
  （一个 char='g'，一个 char=''）——字符有了，键位没了；
- ``pyautogui.press("g")`` → 中文 IME 拦截，keysym='??'、keycode=229，
  连续字母甚至被合成中文（"灌"、"关"、"系"）。

本探针对自建 3D 靶窗（独立进程）逐一尝试，读窗口标题的 M: 字段判定
G 模态是否真的启动：
  1. pyautogui.press / hotkey / keyboard.write / keyboard.send（基线）
  2. PostMessage(WM_KEYDOWN/WM_KEYUP) 直投目标 hwnd（绕过输入队列）
  3. SendInput 扫描码（KEYEVENTF_SCANCODE）
  4. ImmAssociateContext(hwnd, NULL) 临时摘掉 IME 再 pyautogui.press
  5. ImmSetOpenStatus 关闭 IME 再 pyautogui.press
每步后 ESC 复位；所有 IME 状态 finally 恢复。

跑法：.venv\\Scripts\\python.exe scripts\\_v20_probe_ime.py
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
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

import keyboard  # noqa: E402
import pyautogui  # noqa: E402
import win32con  # noqa: E402
import win32gui  # noqa: E402

from app.core import virtual_input  # noqa: E402

TARGET = ROOT / "scripts" / "_v20_3d_target.py"
DATA = ROOT / "data"
RESULTS: List[Tuple[str, bool, str]] = []
PROC: Optional[subprocess.Popen] = None
HWND = 0
LOG = DATA / "_v20_ime_target.jsonl"
LOG_POS = 0

pyautogui.PAUSE = 0.0


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                        ("  | " + detail) if detail else ""), flush=True)
    return bool(ok)


def start_target() -> Tuple[subprocess.Popen, int, Dict[str, Any]]:
    DATA.mkdir(exist_ok=True)
    try:
        LOG.unlink()
    except FileNotFoundError:
        pass
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        [sys.executable, "-u", str(TARGET), "ime", str(LOG)],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env)
    q: "queue.Queue[str]" = queue.Queue()

    def _reader(pipe) -> None:
        for line in pipe:
            q.put(line.rstrip("\n"))

    threading.Thread(target=_reader, args=(proc.stdout,), daemon=True).start()
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            line = q.get(timeout=0.25)
        except queue.Empty:
            if proc.poll() is not None:
                break
            continue
        if line.startswith("READY "):
            info = json.loads(line[6:])
            return proc, int(info["hwnd"]), info
    raise RuntimeError("target did not become ready")


def title_state() -> Dict[str, Any]:
    title = win32gui.GetWindowText(HWND)
    out: Dict[str, Any] = {"_title": title}
    for part in title.split("|")[1:]:
        key, _, value = part.partition(":")
        out[key] = value
    return out


def new_key_rows() -> List[Dict[str, Any]]:
    global LOG_POS
    rows: List[Dict[str, Any]] = []
    try:
        lines = LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines[LOG_POS:]:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("kind") == "key":
            rows.append(row)
    LOG_POS = len(lines)
    return rows


def ensure_fg() -> bool:
    if win32gui.GetForegroundWindow() == HWND:
        return True
    virtual_input.activate_window(HWND, timeout=1.5)
    time.sleep(0.2)
    return win32gui.GetForegroundWindow() == HWND


def reset_idle() -> None:
    ensure_fg()
    # ESC 不是字母，IME 通常放行；连发两次确保关闭任何模态/输入法组合。
    keyboard.send("escape")
    time.sleep(0.08)
    keyboard.send("escape")
    time.sleep(0.12)
    st = title_state()
    if st.get("M") not in (None, "idle"):
        # 最后手段：点击视口外再 ESC（不改变几何）
        pyautogui.press("escape")
        time.sleep(0.1)


def click_viewport(info: Dict[str, Any]) -> None:
    canvas = info["canvas"]
    x = int(canvas[0] + canvas[2] * 0.5)
    y = int(canvas[1] + canvas[3] * 0.5)
    pyautogui.moveTo(x, y)
    time.sleep(0.05)
    pyautogui.click()
    time.sleep(0.1)


# ---------------------------------------------------------------------------
# 注入方法
# ---------------------------------------------------------------------------

VK_G = 0x47
SCAN_G = 0x22


def post_key(wdown: bool = True) -> None:
    if wdown:
        lparam = 0x00000001 | (SCAN_G << 16)
        win32gui.PostMessage(HWND, win32con.WM_KEYDOWN, VK_G, lparam)
    else:
        lparam = 0x00000001 | (SCAN_G << 16) | (1 << 30) | (1 << 31)
        win32gui.PostMessage(HWND, win32con.WM_KEYUP, VK_G, lparam)


# SendInput 结构（仅键盘）
class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.POINTER(wt.ULONG))]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


def send_input_scan(down: bool) -> None:
    flags = 0x0008 | (0x0002 if not down else 0)  # SCANCODE | KEYUP
    inp = INPUT(type=1, ki=KEYBDINPUT(0, SCAN_G, flags, 0, None))
    ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def send_input_vk(down: bool) -> None:
    flags = 0x0002 if not down else 0
    inp = INPUT(type=1, ki=KEYBDINPUT(VK_G, SCAN_G, flags, 0, None))
    ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


# ---------------------------------------------------------------------------
# 单方法执行
# ---------------------------------------------------------------------------

def attempt(name: str, inject, info: Dict[str, Any]) -> Dict[str, Any]:
    reset_idle()
    click_viewport(info)
    new_key_rows()
    before = title_state()
    inject()
    time.sleep(0.25)
    after = title_state()
    rows = new_key_rows()
    ok = after.get("M") == "grab"
    detail = ("mode=%s keysym=%s keycode=%s char=%s"
              % (after.get("M"),
                 [r.get("keysym") for r in rows],
                 [r.get("keycode") for r in rows],
                 [r.get("char") for r in rows]))
    check(name, ok, detail)
    if after.get("M") != "idle":
        # 清理模态，避免污染下一项
        keyboard.send("escape")
        time.sleep(0.15)
    return {"name": name, "ok": ok, "detail": detail, "rows": rows}


def main() -> int:
    global PROC, HWND
    print("v0.20 IME bypass probe | python=" + sys.executable)
    print("screen=%sx%s" % (ctypes.windll.user32.GetSystemMetrics(0),
                            ctypes.windll.user32.GetSystemMetrics(1)))
    try:
        PROC, HWND, info = start_target()
        print("target hwnd=%s canvas=%s" % (HWND, info["canvas"]))
        check("0 靶窗启动/前台", ensure_fg(),
              "fg=%s" % win32gui.GetForegroundWindow())
        out: List[Dict[str, Any]] = []

        # 基线：直接注入
        out.append(attempt("baseline pyautogui.press('g')",
                           lambda: pyautogui.press("g"), info))
        out.append(attempt("baseline pyautogui.hotkey('g')",
                           lambda: pyautogui.hotkey("g"), info))
        out.append(attempt("baseline keyboard.send('g')",
                           lambda: keyboard.send("g"), info))
        out.append(attempt("baseline keyboard.write('g')",
                           lambda: keyboard.write("g"), info))

        # 1. PostMessage 直投（绕过输入队列/IME）
        def post_both() -> None:
            post_key(True)
            time.sleep(0.05)
            post_key(False)

        out.append(attempt("PostMessage WM_KEYDOWN/UP",
                           post_both, info))

        # 2. SendInput 扫描码
        def scan_both() -> None:
            send_input_scan(True)
            time.sleep(0.05)
            send_input_scan(False)

        out.append(attempt("SendInput SCANCODE",
                           scan_both, info))

        # 3. SendInput VK
        def vk_both() -> None:
            send_input_vk(True)
            time.sleep(0.05)
            send_input_vk(False)

        out.append(attempt("SendInput VK_G",
                           vk_both, info))

        # 4. ImmAssociateContext(hwnd, NULL) 临时摘掉 IME
        imm32 = ctypes.windll.imm32
        imm32.ImmGetContext.argtypes = (wt.HWND,)
        imm32.ImmGetContext.restype = wt.HANDLE
        imm32.ImmAssociateContext.argtypes = (wt.HWND, wt.HANDLE)
        imm32.ImmAssociateContext.restype = wt.HANDLE
        imm32.ImmReleaseContext.argtypes = (wt.HWND, wt.HANDLE)
        imm32.ImmReleaseContext.restype = wt.BOOL
        imm32.ImmSetOpenStatus.argtypes = (wt.HANDLE, wt.BOOL)
        imm32.ImmSetOpenStatus.restype = wt.BOOL
        imm32.ImmGetOpenStatus.argtypes = (wt.HANDLE,)
        imm32.ImmGetOpenStatus.restype = wt.BOOL

        himc_probe = imm32.ImmGetContext(HWND)
        check("0b 跨进程 ImmGetContext 可拿到上下文",
              bool(himc_probe), "himc=%r" % (himc_probe,))
        if himc_probe:
            imm32.ImmReleaseContext(HWND, himc_probe)

        def disable_ime_assoc() -> None:
            prev = imm32.ImmAssociateContext(HWND, None)
            try:
                pyautogui.press("g")
            finally:
                imm32.ImmAssociateContext(HWND, prev)

        out.append(attempt("ImmAssociateContext(NULL) + press",
                           disable_ime_assoc, info))

        def close_ime_open_status() -> None:
            himc = imm32.ImmGetContext(HWND)
            if not himc:
                return
            old = imm32.ImmGetOpenStatus(himc)
            try:
                imm32.ImmSetOpenStatus(himc, False)
                time.sleep(0.05)
                pyautogui.press("g")
            finally:
                imm32.ImmSetOpenStatus(himc, bool(old))
                imm32.ImmReleaseContext(HWND, himc)

        out.append(attempt("ImmSetOpenStatus(False) + press",
                           close_ime_open_status, info))

        # 5. 组合：先 ESC 关 IME 组合，再 pyautogui（验证状态依赖）
        def esc_then_press() -> None:
            keyboard.send("escape")
            time.sleep(0.1)
            pyautogui.press("g")

        out.append(attempt("ESC → press（IME 状态复位假设）",
                           esc_then_press, info))

        # 连续 G X 1 0：PostMessage 路径是否能完整走数字模态
        reset_idle()
        click_viewport(info)
        new_key_rows()
        before = title_state()
        post_key(True)
        time.sleep(0.03)
        post_key(False)
        time.sleep(0.12)
        for vk, scan in ((0x58, 0x2D), (0x31, 0x02), (0x30, 0x0B)):
            win32gui.PostMessage(HWND, win32con.WM_KEYDOWN, vk,
                                 0x00000001 | (scan << 16))
            time.sleep(0.03)
            win32gui.PostMessage(HWND, win32con.WM_KEYUP, vk,
                                 0x00000001 | (scan << 16) | (1 << 30)
                                 | (1 << 31))
            time.sleep(0.05)
        win32gui.PostMessage(HWND, win32con.WM_KEYDOWN, 0x0D,
                             0x00000001 | (0x1C << 16))
        time.sleep(0.03)
        win32gui.PostMessage(HWND, win32con.WM_KEYUP, 0x0D,
                             0x00000001 | (0x1C << 16) | (1 << 30) | (1 << 31))
        time.sleep(0.25)
        after = title_state()
        rows = new_key_rows()
        check("6 PostMessage 连续 G X 1 0 Enter 完整模态",
              after.get("M") == "idle" and abs(float(after.get("XF", 0))) >= 9.9,
              "mode=%s XF=%s numeric_events=%d"
              % (after.get("M"), after.get("XF"), len(rows)))
        out.append({"name": "post_sequence", "title": after, "rows": rows})

        (DATA / "_v20_ime_probe.json").write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check("Z 探针无异常完成", False, repr(exc))
    finally:
        if HWND and win32gui.IsWindow(HWND):
            try:
                win32gui.PostMessage(HWND, win32con.WM_CLOSE, 0, 0)
            except Exception:  # noqa: BLE001
                pass
        time.sleep(0.3)
        if PROC is not None and PROC.poll() is None:
            PROC.terminate()
            try:
                PROC.wait(timeout=3)
            except subprocess.TimeoutExpired:
                PROC.kill()

    failed = [r for r in RESULTS if not r[1]]
    print("\n==== %d/%d PASS ====" % (len(RESULTS) - len(failed), len(RESULTS)))
    for name, _ok, detail in failed:
        print("FAILED: %s | %s" % (name, detail))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
