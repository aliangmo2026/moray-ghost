"""v0.19 并发极限测试靶窗（三开互不干扰）：本地「网课页」模拟 = 经典 Win32 窗口。

为什么用 Win32 而不是 Tk（2026-11-22 探针 scripts/_probe_v19c_click.py 实证）：
Tk 8.6 对注入的鼠标消息（PostMessage/SendMessage、子窗/根窗）一律不触发
<Button-1> 绑定；而**经典 Win32 自有 wndproc 收 PostMessage 落墨是 v0.17
实弹验证过的通道**。本夹具每窗：
- 独立课程标题 + 单行大字幕（GDI 绘制，OCR 可读，句句不同 → 互不覆盖判据）；
- 全客户区响应 WM_LBUTTONDOWN（virtual 通道投递）→ 计数自增 + 重绘显示
  「已接收 N 次投递」+ **原子写**状态文件（tmp + os.replace），供逐窗核对
  ——各窗只该收到自己的投递。

红线：全程零鼠标/键盘输入（测试方只允许 virtual 投递到自己的窗口）。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
from pathlib import Path

# 以脚本方式被 Popen 拉起时 sys.path[0] 是 scripts/，必须先引导项目根
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core import dpi_awareness  # noqa: F401,E402  DPI 顺序红线

import win32con
import win32gui

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

# ---- 函数签名（不设 argtypes 时 lParam 里的 64 位指针会 OverflowError） ----
HWND = ctypes.c_void_p
HDC = ctypes.c_void_p
HGDIOBJ = ctypes.c_void_p
LRESULT = ctypes.c_longlong


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", HWND), ("message", ctypes.c_uint),
                ("wParam", ctypes.c_size_t), ("lParam", ctypes.c_longlong),
                ("time", ctypes.c_uint),
                ("pt", ctypes.c_int * 2), ("lPrivate", ctypes.c_uint)]


user32.DefWindowProcW.argtypes = [HWND, ctypes.c_uint, ctypes.c_size_t,
                                  ctypes.c_longlong]
user32.DefWindowProcW.restype = LRESULT
user32.CreateWindowExW.argtypes = [ctypes.c_uint, ctypes.c_wchar_p,
                                   ctypes.c_wchar_p, ctypes.c_uint,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, HWND, HWND, ctypes.c_void_p,
                                   ctypes.c_void_p]
user32.CreateWindowExW.restype = HWND
user32.RegisterClassW.argtypes = [ctypes.c_void_p]
user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), HWND, ctypes.c_uint,
                               ctypes.c_uint]
user32.BeginPaint.argtypes = [HWND, ctypes.c_void_p]
user32.BeginPaint.restype = HDC
user32.EndPaint.argtypes = [HWND, ctypes.c_void_p]
user32.GetClientRect.argtypes = [HWND, ctypes.c_void_p]
user32.ClientToScreen.argtypes = [HWND, ctypes.c_void_p]
user32.InvalidateRect.argtypes = [HWND, ctypes.c_void_p, ctypes.c_int]
user32.DrawTextW.argtypes = [HDC, ctypes.c_wchar_p, ctypes.c_int,
                             ctypes.c_void_p, ctypes.c_uint]
gdi32.SelectObject.argtypes = [HDC, HGDIOBJ]
gdi32.SelectObject.restype = HGDIOBJ
gdi32.SetBkMode.argtypes = [HDC, ctypes.c_int]
gdi32.SetTextColor.argtypes = [HDC, ctypes.c_uint]
gdi32.Rectangle.argtypes = [HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                            ctypes.c_int]
user32.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.LoadCursorW.restype = ctypes.c_void_p
ctypes.windll.kernel32.GetModuleHandleW.restype = ctypes.c_void_p
user32.FillRect.argtypes = [HDC, ctypes.c_void_p, HGDIOBJ]
gdi32.CreateSolidBrush.argtypes = [ctypes.c_uint]
gdi32.CreateSolidBrush.restype = HGDIOBJ
gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint]
gdi32.CreatePen.restype = HGDIOBJ
gdi32.GetStockObject.argtypes = [ctypes.c_int]
gdi32.GetStockObject.restype = HGDIOBJ
gdi32.DeleteObject.argtypes = [HGDIOBJ]
gdi32.CreateFontW.restype = HGDIOBJ

BG_RGB = 0x0020120B        # COLORREF 0x00BBGGRR ≈ #0b1220 深夜蓝
ZONE_RGB = 0x003B2E1E      # ≈ #1e293b
ZONE_BORDER = 0x00A5FA60   # ≈ #60a5fa
TEXT_MAIN = 0x00FCF8F8     # ≈ #f8fafc
TEXT_MUTED = 0x00FDA593    # ≈ #93c5fd
HIT_GREEN = 0x0080DE4A     # ≈ #4ade80
WM_APP_DELIVERY = win32con.WM_APP + 0x19


def _lparam(x: int, y: int) -> int:
    return (int(y) << 16) | (int(x) & 0xFFFF)


class TargetWindow:
    def __init__(self, title: str, course: str, subtitle: str,
                 state_file: str, geometry: str):
        self.title = title
        self.course = course
        self.subtitle = subtitle
        self.state_path = Path(state_file)
        self.count = 0
        self.w, self.h = (int(v) for v in geometry.split("+")[0].split("x"))
        self.x, self.y = (int(v) for v in geometry.split("+")[1:3])

    # ---- 状态落盘（原子换名，测试方逐窗核对） -----------------------------
    def write_state(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"course": self.course,
                                   "count": self.count,
                                   "ts": time.time()},
                                  ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp), str(self.state_path))

    # ---- GDI 绘制 --------------------------------------------------------
    def _paint(self, hdc: int, ps: int) -> None:
        try:
            self._paint_impl(hdc)
        except Exception as exc:  # noqa: BLE001  绘制失败打到 stdout 供探针定位
            import traceback
            print("PAINT-FAIL {}: {}".format(type(exc).__name__, exc),
                  flush=True)
            traceback.print_exc()

    def _paint_impl(self, hdc: int) -> None:
        rect = ctypes.create_string_buffer(16)
        user32.GetClientRect(self.hwnd, rect)
        l, t, r, b = ctypes.cast(rect, ctypes.POINTER(ctypes.c_int * 4)).contents
        brush_bg = gdi32.CreateSolidBrush(BG_RGB)
        user32.FillRect(hdc, rect, brush_bg)
        gdi32.DeleteObject(brush_bg)
        gdi32.SetBkMode(hdc, win32con.TRANSPARENT)

        def font(px: int, bold: bool = True):
            weight = 700 if bold else 400
            return gdi32.CreateFontW(
                -px, 0, 0, 0, weight, 0, 0, 0, win32con.DEFAULT_CHARSET,
                0, 0, win32con.CLEARTYPE_QUALITY, 0, "Microsoft YaHei")

        def draw(text: str, px: int, color: int, y: int, bold: bool = True,
                 align: int = win32con.DT_CENTER) -> int:
            f = font(px, bold)
            old = gdi32.SelectObject(hdc, f)
            gdi32.SetTextColor(hdc, color)
            rc = (ctypes.c_int * 4)(l + 20, y, r - 20, y + px * 2)
            user32.DrawTextW(hdc, text, -1, rc, align | win32con.DT_SINGLELINE)
            gdi32.SelectObject(hdc, old)
            gdi32.DeleteObject(f)
            return y + px + 8

        y = 14
        y = draw("{} · Ghost 并发扫描靶窗".format(self.course), 22,
                 TEXT_MUTED, y)
        y = draw(self.subtitle, 27, TEXT_MAIN, y + 6)
        # 接收投递区（全客户区都可点，这里画出视觉框）
        zx0, zy0, zx1, zy1 = l + 24, y + 10, r - 24, b - 92
        brush_zone = gdi32.CreateSolidBrush(ZONE_RGB)
        rc_zone = (ctypes.c_int * 4)(zx0, zy0, zx1, zy1)
        user32.FillRect(hdc, rc_zone, brush_zone)
        gdi32.DeleteObject(brush_zone)
        pen = gdi32.CreatePen(win32con.PS_SOLID, 2, ZONE_BORDER)
        old_pen = gdi32.SelectObject(hdc, pen)
        brush_hollow = gdi32.GetStockObject(5)  # NULL_BRUSH
        old_brush = gdi32.SelectObject(hdc, brush_hollow)
        gdi32.Rectangle(hdc, zx0, zy0, zx1, zy1)
        gdi32.SelectObject(hdc, old_pen)
        gdi32.SelectObject(hdc, old_brush)
        gdi32.DeleteObject(pen)
        f = font(17, bold=False)
        old = gdi32.SelectObject(hdc, f)
        gdi32.SetTextColor(hdc, TEXT_MUTED)
        rc_txt = (ctypes.c_int * 4)(zx0, (zy0 + zy1) // 2 - 26, zx1,
                                    (zy0 + zy1) // 2 + 26)
        user32.DrawTextW(hdc, "接收投递区（virtual channel）", -1, rc_txt,
                         win32con.DT_CENTER | win32con.DT_SINGLELINE)
        gdi32.SelectObject(hdc, old)
        gdi32.DeleteObject(f)
        # 投递计数（绿色大字）
        draw("已接收 {} 次投递".format(self.count), 30, HIT_GREEN, b - 76)
        draw("course = {} · 零物理输入 · virtual only".format(self.course),
             13, TEXT_MUTED, b - 34, bold=False)

    # ---- wndproc ---------------------------------------------------------
    def _proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == win32con.WM_LBUTTONDOWN:
            self.count += 1
            try:
                self.write_state()
            except Exception:  # noqa: BLE001  状态写失败不影响演示
                pass
            user32.InvalidateRect(hwnd, None, False)
            user32.UpdateWindow(hwnd)
            print("CLICK-EVENT {}".format(self.count), flush=True)
            return 0
        if msg == WM_APP_DELIVERY:
            # 记账型投递（测试方可选的辅助通道）：与 WM_LBUTTONDOWN 同语义
            self.count += 1
            try:
                self.write_state()
            except Exception:  # noqa: BLE001
                pass
            user32.InvalidateRect(hwnd, None, False)
            print("CLICK-EVENT {} (app)".format(self.count), flush=True)
            return 0
        if msg == win32con.WM_PAINT:
            hdc_struct = ctypes.create_string_buffer(72)  # PAINTSTRUCT
            hdc = user32.BeginPaint(hwnd, hdc_struct)
            try:
                self._paint(hdc, 0)
            finally:
                user32.EndPaint(hwnd, ctypes.byref(hdc_struct))
            return 0
        if msg == win32con.WM_DESTROY:
            win32gui.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def run(self) -> None:
        wndproc_ref = ctypes.WINFUNCTYPE(
            LRESULT, HWND, ctypes.c_uint, ctypes.c_size_t,
            ctypes.c_longlong)(self._proc)
        self._wndproc_ref = wndproc_ref  # 防 GC（回调被 C 层持有）
        cls_name = "GhostConcTarget{}".format(os.getpid())

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", ctypes.c_uint),
                        ("lpfnWndProc", type(wndproc_ref)),
                        ("cls_extra", ctypes.c_int),
                        ("wnd_extra", ctypes.c_int),
                        ("h_inst", ctypes.c_void_p),
                        ("h_icon", ctypes.c_void_p),
                        ("h_cursor", ctypes.c_void_p),
                        ("br_background", ctypes.c_void_p),
                        ("menu_name", ctypes.c_wchar_p),
                        ("class_name", ctypes.c_wchar_p)]

        wclass = WNDCLASSW()
        wclass.style = 0
        wclass.lpfnWndProc = wndproc_ref
        wclass.h_inst = ctypes.windll.kernel32.GetModuleHandleW(None)
        wclass.h_cursor = user32.LoadCursorW(None, win32con.IDC_ARROW)
        brush = gdi32.CreateSolidBrush(BG_RGB)
        wclass.br_background = brush
        wclass.class_name = cls_name
        if not user32.RegisterClassW(ctypes.byref(wclass)):
            print("REGISTER-FAIL", flush=True)
            return
        ex_style = win32con.WS_EX_TOPMOST
        style = (win32con.WS_OVERLAPPED | win32con.WS_CAPTION
                 | win32con.WS_SYSMENU | win32con.WS_MINIMIZEBOX
                 | win32con.WS_VISIBLE)
        hwnd = user32.CreateWindowExW(
            ex_style, cls_name, self.title, style, self.x, self.y,
            self.w, self.h, None, None, wclass.h_inst, None)
        if not hwnd:
            print("CREATE-FAIL", flush=True)
            return
        self.hwnd = int(hwnd)
        user32.UpdateWindow(self.hwnd)
        # BTN = 客户区投递区中心（屏幕物理坐标）
        pt = (ctypes.c_int * 2)(self.w // 2, int(self.h * 0.55))
        user32.ClientToScreen(self.hwnd, pt)
        bx, by = pt[0], pt[1]
        print("READY {}".format(self.hwnd), flush=True)
        print("BTN {},{}".format(bx, by), flush=True)
        print("TITLE {}".format(self.title), flush=True)
        # 消息循环（自有 wndproc：PostMessage 的鼠标/APP 消息在此分发）
        msg = MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        print("BYE", flush=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="v0.19 并发扫描靶窗（Win32）")
    parser.add_argument("--title", required=True)
    parser.add_argument("--course", required=True)
    parser.add_argument("--subtitle", required=True)
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--geometry", default="640x400+40+80",
                        help="WxH+X+Y")
    args = parser.parse_args(argv)
    TargetWindow(args.title, args.course, args.subtitle, args.state_file,
                 args.geometry).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
