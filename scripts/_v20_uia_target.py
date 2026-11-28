"""v0.20 UIA 对照靶窗：经典 Win32 菜单 + 原生 EDIT/BUTTON + 自绘视口区。

目的：证明 UIA 的能力边界——
- 菜单栏、MenuItem、Edit、Button 等**原生标准控件**能被 UIA 完整枚举；
- 自绘「3D 视口」区域（就像 Blender/OpenGL 视口）UIA 看不到任何内部元素。

同时作为经典 Win32 消息靶窗：其自有 wndproc 能接收 PostMessage 的
WM_KEYDOWN（G/S/R）与中键消息，用于验证虚拟通道。

窗口标题：moray-v20-uia-<stem>|N:<clicks>|K:<keys>|M:<mode>|Y:<yaw>|P:<pitch>
就绪输出：READY {"hwnd":..., "client":[...], "edit":..., "buttons":[...], ...}

用法：python _v20_uia_target.py <stem>
"""
from __future__ import annotations

import ctypes
import json
import sys
import time
from ctypes import wintypes as wt

if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except OSError:
        pass

STEM = sys.argv[1] if len(sys.argv) > 1 else "t"
BASE_TITLE = "moray-v20-uia-" + STEM

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

HWND = wt.HWND
HINSTANCE = wt.HINSTANCE
LRESULT = ctypes.c_longlong
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wt.HDC), ("fErase", wt.BOOL),
                ("rcPaint", wt.RECT), ("fRestore", wt.BOOL),
                ("fIncUpdate", wt.BOOL),
                ("rgbReserved", ctypes.c_byte * 32)]


user32.DefWindowProcW.argtypes = [HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.c_void_p]
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, HWND, wt.HMENU,
    HINSTANCE, ctypes.c_void_p]
user32.CreateWindowExW.restype = HWND
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), HWND, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DefWindowProcW.restype = LRESULT
user32.GetClientRect.argtypes = [HWND, ctypes.POINTER(wt.RECT)]
user32.ClientToScreen.argtypes = [HWND, ctypes.POINTER(wt.POINT)]
user32.SetWindowTextW.argtypes = [HWND, wt.LPCWSTR]
user32.CreateMenu.restype = wt.HMENU
user32.CreatePopupMenu.restype = wt.HMENU
user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.SetMenu.argtypes = [HWND, wt.HMENU]
user32.GetKeyState.argtypes = [ctypes.c_int]
user32.SetCapture.argtypes = [HWND]
user32.SetCapture.restype = HWND
user32.ReleaseCapture.restype = wt.BOOL
user32.InvalidateRect.argtypes = [HWND, ctypes.POINTER(wt.RECT), wt.BOOL]
user32.BeginPaint.argtypes = [HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.BeginPaint.restype = wt.HDC
user32.EndPaint.argtypes = [HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
user32.DrawTextW.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int,
                             ctypes.POINTER(wt.RECT), wt.UINT]
gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
gdi32.CreateSolidBrush.restype = wt.HBRUSH
gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wt.COLORREF]
gdi32.CreatePen.restype = wt.HPEN
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
gdi32.SetTextColor.argtypes = [wt.HDC, wt.COLORREF]
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = HINSTANCE

WM_CREATE = 0x0001
WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_PAINT = 0x000F
WM_KEYDOWN = 0x0100
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_CLOSE = 0x0010
MK_MBUTTON = 0x0010
VK_SHIFT = 0x10
PS_SOLID = 0

ID_NEW = 1001
ID_SAVE = 1002
ID_EXIT = 1003
ID_COPY = 2001
ID_PASTE = 2002
ID_ORBIT = 3001
ID_PAN = 3002

COL_BG = 0x00120B08
COL_VIEW = 0x000A0F16
COL_GRID = 0x00251F1F
COL_CUBE = 0x00FFC969
COL_TEXT = 0x00F8F8F8
COL_DIM = 0x00A0937D

state = {"clicks": 0, "keys": 0, "mode": "idle", "yaw": 32.0,
         "pitch": -22.0, "last_x": 0, "last_y": 0, "mdown": False,
         "edit": None, "btn_apply": None, "btn_reset": None}
hwnd_main: HWND = HWND(0)


def _title() -> str:
    return "%s|N:%d|K:%d|M:%s|Y:%d|P:%d" % (
        BASE_TITLE, state["clicks"], state["keys"], state["mode"],
        round(state["yaw"]), round(state["pitch"]))


def _refresh() -> None:
    if hwnd_main:
        user32.SetWindowTextW(hwnd_main, _title())


def _box(hwnd) -> list:
    rect = wt.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    pt = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return [int(pt.x), int(pt.y), int(rect.right), int(rect.bottom)]


def _draw(phwnd) -> None:
    ps = PAINTSTRUCT()
    hdc = user32.BeginPaint(phwnd, ctypes.byref(ps))
    rect = wt.RECT()
    user32.GetClientRect(phwnd, ctypes.byref(rect))
    w, h = rect.right, rect.bottom

    bg = gdi32.CreateSolidBrush(COL_BG)
    user32.FillRect(hdc, ctypes.byref(rect), bg)
    gdi32.DeleteObject(bg)

    # 自绘「3D 视口」区：UIA 看不到这里面的任何东西
    view = wt.RECT(470, 24, w - 24, h - 24)
    vb = gdi32.CreateSolidBrush(COL_VIEW)
    user32.FillRect(hdc, ctypes.byref(view), vb)
    gdi32.DeleteObject(vb)
    pen = gdi32.CreatePen(PS_SOLID, 1, COL_GRID)
    old = gdi32.SelectObject(hdc, pen)
    for i in range(1, 10):
        gx = view.left + (view.right - view.left) * i // 10
        gy = view.top + (view.bottom - view.top) * i // 10
        gdi32.MoveToEx(hdc, gx, view.top, None)
        gdi32.LineTo(hdc, gx, view.bottom)
        gdi32.MoveToEx(hdc, view.left, gy, None)
        gdi32.LineTo(hdc, view.right, gy)
    gdi32.SelectObject(hdc, old)
    gdi32.DeleteObject(pen)

    pen = gdi32.CreatePen(PS_SOLID, 2, COL_CUBE)
    old = gdi32.SelectObject(hdc, pen)
    cx = (view.left + view.right) // 2
    cy = (view.top + view.bottom) // 2
    r = 110
    pts = [(cx + int(r * 0.9), cy - r // 2), (cx, cy - r),
           (cx - int(r * 0.9), cy - r // 2), (cx, cy),
           (cx + int(r * 0.9), cy + r // 2), (cx, cy + r),
           (cx - int(r * 0.9), cy + r // 2), (cx, cy)]
    for i in range(4):
        gdi32.MoveToEx(hdc, pts[i][0], pts[i][1], None)
        gdi32.LineTo(hdc, pts[(i + 1) % 4][0], pts[(i + 1) % 4][1])
        gdi32.MoveToEx(hdc, pts[i + 4][0], pts[i + 4][1], None)
        gdi32.LineTo(hdc, pts[4 + (i + 1) % 4][0],
                     pts[4 + (i + 1) % 4][1])
        gdi32.MoveToEx(hdc, pts[i][0], pts[i][1], None)
        gdi32.LineTo(hdc, pts[i + 4][0], pts[i + 4][1])
    gdi32.SelectObject(hdc, old)
    gdi32.DeleteObject(pen)

    gdi32.SetBkMode(hdc, 1)  # TRANSPARENT
    gdi32.SetTextColor(hdc, COL_TEXT)
    txt = wt.RECT(24, 24, 450, 60)
    user32.DrawTextW(hdc, "Native controls + custom GDI viewport", -1,
                     ctypes.byref(txt), 0x0004 | 0x0010)
    gdi32.SetTextColor(hdc, COL_DIM)
    txt = wt.RECT(24, 300, 450, 420)
    user32.DrawTextW(
        hdc,
        ("UIA should see: MenuBar, File/Edit/View items, EDIT, BUTTON.\n"
         "UIA should NOT see any control inside the right viewport."),
        -1, ctypes.byref(txt), 0x0004 | 0x0010)
    user32.EndPaint(phwnd, ctypes.byref(ps))


def wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_CREATE:
        state["edit"] = user32.CreateWindowExW(
            0, "EDIT", "UIA can enumerate this EDIT control.\r\nLine 2.",
            0x40000000 | 0x10000000 | 0x00200000 | 0x0004 | 0x0040
            | 0x00800000, 24, 72, 420, 180,
            hwnd, None, None, None)
        state["btn_apply"] = user32.CreateWindowExW(
            0, "BUTTON", "Apply", 0x40000000 | 0x10000000, 24, 264, 140, 34,
            hwnd, wt.HMENU(ID_COPY), None, None)
        state["btn_reset"] = user32.CreateWindowExW(
            0, "BUTTON", "Reset", 0x40000000 | 0x10000000, 180, 264, 140, 34,
            hwnd, wt.HMENU(ID_PASTE), None, None)
        menu = user32.CreateMenu()
        file_menu = user32.CreatePopupMenu()
        user32.AppendMenuW(file_menu, 0, ID_NEW, "New")
        user32.AppendMenuW(file_menu, 0, ID_SAVE, "Save")
        user32.AppendMenuW(file_menu, 0x800, 0, None)
        user32.AppendMenuW(file_menu, 0, ID_EXIT, "Exit")
        user32.AppendMenuW(menu, 0x10, ctypes.c_size_t(file_menu), "File")
        edit_menu = user32.CreatePopupMenu()
        user32.AppendMenuW(edit_menu, 0, ID_COPY, "Copy")
        user32.AppendMenuW(edit_menu, 0, ID_PASTE, "Paste")
        user32.AppendMenuW(menu, 0x10, ctypes.c_size_t(edit_menu), "Edit")
        view_menu = user32.CreatePopupMenu()
        user32.AppendMenuW(view_menu, 0, ID_ORBIT, "Orbit")
        user32.AppendMenuW(view_menu, 0, ID_PAN, "Pan")
        user32.AppendMenuW(menu, 0x10, ctypes.c_size_t(view_menu), "View")
        user32.SetMenu(hwnd, menu)
        _refresh()
        return 0
    if msg == WM_COMMAND:
        ident = int(wparam) & 0xFFFF
        if ident == ID_EXIT:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            return 0
        state["clicks"] += 1
        _refresh()
        return 0
    if msg == WM_KEYDOWN:
        state["keys"] += 1
        vk = int(wparam)
        if vk == 0x47:
            state["mode"] = "grab"
        elif vk == 0x53:
            state["mode"] = "scale"
        elif vk == 0x52:
            state["mode"] = "rotate"
        elif vk == 0x1B:
            state["mode"] = "idle"
        _refresh()
        return 0
    if msg == WM_MBUTTONDOWN:
        state["mdown"] = True
        state["last_x"] = lparam & 0xFFFF
        state["last_y"] = (lparam >> 16) & 0xFFFF
        shift = bool(user32.GetKeyState(VK_SHIFT) & 0x8000)
        state["mode"] = "pan" if shift else "orbit"
        user32.SetCapture(hwnd)
        _refresh()
        return 0
    if msg == WM_MOUSEMOVE:
        if state["mdown"]:
            x = ctypes.c_short(lparam & 0xFFFF).value
            y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            dx = x - state["last_x"]
            dy = y - state["last_y"]
            state["last_x"], state["last_y"] = x, y
            if state["mode"] == "orbit":
                state["yaw"] += dx * 0.55
                state["pitch"] = max(-89.0, min(89.0,
                                                state["pitch"] + dy * 0.45))
            _refresh()
        return 0
    if msg == WM_MBUTTONUP:
        state["mdown"] = False
        state["mode"] = "idle"
        user32.ReleaseCapture()
        _refresh()
        return 0
    if msg == WM_LBUTTONDOWN:
        state["clicks"] += 1
        _refresh()
        return 0
    if msg == WM_PAINT:
        _draw(hwnd)
        return 0
    if msg == WM_CLOSE:
        user32.DestroyWindow(hwnd)
        return 0
    if msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


user32.PostMessageW.argtypes = [HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
user32.UpdateWindow.argtypes = [HWND]
user32.SetForegroundWindow.argtypes = [HWND]
user32.LoadCursorW.argtypes = [HINSTANCE, ctypes.c_void_p]
user32.LoadCursorW.restype = wt.HANDLE
user32.DestroyWindow.argtypes = [HWND]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
gdi32.MoveToEx.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
gdi32.LineTo.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]


def main() -> int:
    global hwnd_main
    hinst = kernel32.GetModuleHandleW(None)
    proc = WNDPROC(wndproc)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", HINSTANCE),
                    ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
                    ("hbrBackground", wt.HBRUSH),
                    ("lpszMenuName", wt.LPCWSTR),
                    ("lpszClassName", wt.LPCWSTR)]

    wc = WNDCLASSW()
    wc.style = 0x0002 | 0x0020  # CS_HREDRAW | CS_VREDRAW
    wc.lpfnWndProc = proc
    wc.hInstance = hinst
    wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))
    wc.hbrBackground = None
    wc.lpszClassName = "MorayV20UiaTarget"
    if not user32.RegisterClassW(ctypes.byref(wc)):
        print("RegisterClassW failed: %d" % ctypes.get_last_error(),
              file=sys.stderr)
        return 2
    hwnd_main = user32.CreateWindowExW(
        0, wc.lpszClassName, BASE_TITLE,
        0x00CF0000 | 0x02000000 | 0x04000000, 180, 140, 1060, 620,
        None, None, hinst, None)
    if not hwnd_main:
        print("CreateWindowExW failed", file=sys.stderr)
        return 3
    user32.ShowWindow(hwnd_main, 1)
    user32.UpdateWindow(hwnd_main)
    user32.SetForegroundWindow(hwnd_main)
    _refresh()
    print("READY " + json.dumps({
        "hwnd": int(hwnd_main), "title": _title(), "client": _box(hwnd_main),
        "edit": int(state["edit"] or 0),
        "btn_apply": int(state["btn_apply"] or 0),
        "btn_reset": int(state["btn_reset"] or 0),
    }), flush=True)
    msg = wt.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
