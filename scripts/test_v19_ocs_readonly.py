"""v0.19 OCS Desktop 严格只读 OCR 探针（用户红线：零输入、零前台激活）。

只允许两种读法：
1. ``PrintWindow(hwnd, ..., PW_RENDERFULLCONTENT)`` 后台渲染（默认）；
2. ``--screen-capture`` 显式开启的后台抓屏（窗口被遮挡时会读到遮挡物，
   脚本会打印警告；仍不产生任何输入）。

绝不调用：SetForegroundWindow / SetActiveWindow / BringWindowToTop /
ShowWindow / SetWindowPos / pyautogui / backend 的输入函数。
运行时校验前后前台窗口 hwnd 不变；标题命中隐私账号（莫光良/肖悦）时仍
允许只读 OCR（用户明确允许后台读取），但会打印输入门禁拒绝理由。

用法：
    .venv\\Scripts\\python.exe scripts\\test_v19_ocs_readonly.py --list
    .venv\\Scripts\\python.exe scripts\\test_v19_ocs_readonly.py \
        --title-contains "OCS桌面版" --band 0,0.55,1,0.45
    .venv\\Scripts\\python.exe scripts\\test_v19_ocs_readonly.py --hwnd 14090304

退出码：0 读到文本；2 未读到文本；3 截图失败；4 目标不唯一/不存在。
"""
from __future__ import annotations

import argparse
import ctypes
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# DPI 顺序红线：任何 win32 窗口坐标/截图之前先设置物理像素感知。
from app.core import dpi_awareness  # noqa: F401,E402

import psutil  # noqa: E402
import win32gui  # noqa: E402
import win32ui  # noqa: E402
from PIL import Image  # noqa: E402

from app.core import privacy, safety_gate  # noqa: E402

PW_RENDERFULLCONTENT = 0x00000002


def _process_name(pid: int) -> str:
    try:
        return psutil.Process(pid).name()
    except Exception:  # noqa: BLE001
        return ""


def _window_row(hwnd: int) -> Dict[str, Any]:
    pid = ctypes.c_ulong(0)
    ctypes.windll.user32.GetWindowThreadProcessId(
        int(hwnd), ctypes.byref(pid))
    title = win32gui.GetWindowText(hwnd)
    return {
        "hwnd": int(hwnd),
        "pid": int(pid.value),
        "process": _process_name(int(pid.value)),
        "title": title,
        "class_name": win32gui.GetClassName(hwnd),
        "rect": list(win32gui.GetWindowRect(hwnd)),
        "minimized": bool(win32gui.IsIconic(hwnd)),
        "visible": bool(win32gui.IsWindowVisible(hwnd)),
        "private": privacy.is_private_title(title),
    }


def list_windows() -> List[Dict[str, Any]]:
    """只读枚举可见顶层窗口（不含最小化），用于人工选目标。"""
    out: List[Dict[str, Any]] = []

    def _cb(hwnd: int, _acc: Any) -> bool:
        if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd)
        if not title:
            return True
        out.append(_window_row(hwnd))
        return True

    win32gui.EnumWindows(_cb, None)
    return out


def resolve_target(hwnd: Optional[int],
                   title_contains: Optional[str]) -> Optional[Dict[str, Any]]:
    if hwnd:
        if not win32gui.IsWindow(int(hwnd)):
            return None
        return _window_row(int(hwnd))
    needle = str(title_contains or "").lower()
    hits = [w for w in list_windows() if needle in w["title"].lower()]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        print("[target] no window title contains {!r}".format(title_contains))
        return None
    print("[target] ambiguous title {!r}:".format(title_contains))
    for w in hits:
        print("  hwnd={hwnd} title={title!r} private={private}".format(**w))
    return None


def print_window(hwnd: int) -> Tuple[Image.Image, int]:
    """PrintWindow 后台渲染（只读、不需要前台、不需要窗口可见）。"""
    left, top, right, bottom = win32gui.GetWindowRect(int(hwnd))
    width, height = int(right - left), int(bottom - top)
    if width < 4 or height < 4:
        raise RuntimeError("window rect is empty: "
                           + repr([left, top, right, bottom]))
    hwnd_dc = win32gui.GetWindowDC(int(hwnd))
    mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
    save_dc = mfc_dc.CreateCompatibleDC()
    bitmap = win32ui.CreateBitmap()
    try:
        bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(bitmap)
        ok = ctypes.windll.user32.PrintWindow(
            int(hwnd), save_dc.GetSafeHdc(), PW_RENDERFULLCONTENT)
        bits = bitmap.GetBitmapBits(True)
        img = Image.frombuffer("RGB", (width, height), bits,
                               "raw", "BGRX", 0, 1).copy()
        return img, int(ok)
    finally:
        try:
            win32gui.DeleteObject(bitmap.GetHandle())
        except Exception:  # noqa: BLE001
            pass
        try:
            save_dc.DeleteDC()
            mfc_dc.DeleteDC()
        finally:
            win32gui.ReleaseDC(int(hwnd), hwnd_dc)


def screen_capture_client(hwnd: int) -> Tuple[Image.Image, Dict[str, int]]:
    """后台抓屏（显式 opt-in）：抓窗口客户区当前屏幕内容，只读。"""
    from app.core import screen_mss

    left, top = win32gui.ClientToScreen(int(hwnd), (0, 0))
    _l, _t, width, height = win32gui.GetClientRect(int(hwnd))
    mon = screen_mss.monitor_at(left, top) or screen_mss.monitor_rect(1)
    idx = int(mon.get("index") or 1)
    full, origin = screen_mss.grab(idx)
    crop = full.crop((left - origin["left"], top - origin["top"],
                      left - origin["left"] + width,
                      top - origin["top"] + height))
    return crop.convert("RGB"), {"left": int(left), "top": int(top),
                                 "width": int(width), "height": int(height),
                                 "monitor": idx}


def _parse_band(text: Optional[str]) -> Optional[Tuple[float, float, float, float]]:
    if not text:
        return None
    parts = [p.strip() for p in str(text).split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("--band must be x,y,w,h (0..1)")
    vals = [float(p) for p in parts]
    if vals[2] <= 0 or vals[3] <= 0:
        raise argparse.ArgumentTypeError("--band width/height must be > 0")
    return tuple(max(0.0, min(1.0, v)) for v in vals)  # type: ignore[return-value]


def ocr_text(img: Image.Image, min_conf: float = 0.0) -> Tuple[str, int]:
    from app.core import vl_driver  # 延迟导入：不读屏、不初始化视觉栈直到此刻

    controls = vl_driver.ocr_image(img)
    controls = [c for c in controls
                if float(c.get("score") or 0.0) >= float(min_conf)]
    controls.sort(key=lambda c: (int((c.get("bbox") or [0, 0])[1]),
                                 int((c.get("bbox") or [0, 0])[0])))
    lines = [str(c.get("text") or "").strip() for c in controls]
    lines = [line for line in lines if line]
    return "\n".join(lines), len(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="OCS Desktop 严格只读 OCR 探针（零输入、零前台激活）")
    parser.add_argument("--list", action="store_true",
                        help="只列出可见顶层窗口后退出")
    parser.add_argument("--hwnd", type=int, default=None, help="精确窗口句柄")
    parser.add_argument("--title-contains", default="OCS桌面版",
                        help="按标题子串选目标（必须唯一）；默认 OCS桌面版")
    parser.add_argument("--band", default=None,
                        help="OCR 区域（相对窗口图像的比例 x,y,w,h）")
    parser.add_argument("--min-conf", type=float, default=0.0,
                        help="OCR 置信度下限（0..1）")
    parser.add_argument("--screen-capture", action="store_true",
                        help="PrintWindow 失败/黑屏时允许后台抓屏（会提示遮挡风险）")
    parser.add_argument("--save", default=None,
                        help="显式保存 PNG 路径（默认不落盘，保护隐私）")
    parser.add_argument("--no-ocr", action="store_true", help="只截图不 OCR")
    args = parser.parse_args(argv)

    if args.list:
        rows = list_windows()
        print("visible top-level windows: {}".format(len(rows)))
        for w in rows:
            print("hwnd={hwnd:>10} private={private!s:<5} minimized={minimized!s:<5} "
                  "title={title!r}".format(**w))
        return 0

    fg_before = int(win32gui.GetForegroundWindow() or 0)
    target = resolve_target(args.hwnd, args.title_contains)
    if target is None:
        return 4
    gate = safety_gate.redline_window(
        {"title": target["title"], "process": target["process"]})
    print("target: hwnd={hwnd} pid={pid} process={process!r} "
          "title={title!r}".format(**target))
    print("input_gate: " + (gate or "allowed (read-only probe still sends no input)"))
    if target["private"]:
        print("PRIVATE ACCOUNT WINDOW: read-only OCR allowed by user; "
              "all input remains forbidden.")
    if target["minimized"]:
        print("WARNING: window is minimized; PrintWindow may return a black "
              "frame. This probe will NOT restore or activate it.")

    try:
        img, ok = print_window(target["hwnd"])
        method = "printwindow"
    except Exception as exc:  # noqa: BLE001
        print("printwindow failed: {}: {}".format(type(exc).__name__, exc))
        img, ok = None, 0
    if (img is None or ok == 0 or img.getbbox() is None) and args.screen_capture:
        print("WARNING: falling back to screen capture (occlusion risk; "
              "still zero input)")
        img, _region = screen_capture_client(target["hwnd"])
        method, ok = "screen_capture", 1
    if img is None:
        print("capture failed; no image")
        return 3
    print("capture: method={} PrintWindow_ok={} size={}x{}".format(
        method, ok, img.width, img.height))

    fg_after = int(win32gui.GetForegroundWindow() or 0)
    print("foreground: before={} after={} unchanged={}".format(
        fg_before, fg_after, fg_before == fg_after))

    if args.band:
        fx, fy, fw, fh = _parse_band(args.band)  # type: ignore[misc]
        box = (int(fx * img.width), int(fy * img.height),
               int((fx + fw) * img.width), int((fy + fh) * img.height))
        img = img.crop(box)
        print("band: {} -> crop {}x{}".format(args.band, img.width, img.height))

    if args.save:
        out = Path(args.save)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out)
        print("saved: " + str(out))

    if args.no_ocr:
        return 0
    try:
        text, n = ocr_text(img, min_conf=args.min_conf)
    except Exception as exc:  # noqa: BLE001
        print("ocr failed: {}: {}".format(type(exc).__name__, exc))
        return 2
    print("ocr_controls: {}".format(n))
    print("---- OCR TEXT BEGIN ----")
    print(text)
    print("---- OCR TEXT END ----")
    if fg_before != fg_after:
        print("WARNING: foreground changed during read-only probe!")
    return 0 if text.strip() else 2


if __name__ == "__main__":
    raise SystemExit(main())
