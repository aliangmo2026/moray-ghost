"""窗口定位（win32gui）：枚举 / 取 rect / 等稳定。供 ROI 匹配使用。

约定：
- rect 一律 [l, t, r, b] 物理像素（win32 GetWindowRect 原值，不 clamp——
  只有 matcher 知道屏幕尺寸，边界收敛在 matcher 侧做）。
- get_rect 每次调用都实时 GetWindowRect，**禁止缓存**（用户会拖窗口，
  某些应用会自己改大小）。
- 枚举排除：最小化（IsIconic）、不可见（IsWindowVisible）、WS_EX_TOOLWINDOW
  系统工具窗、零尺寸、无标题辅助表面。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import win32con
import win32gui

from . import privacy

# ---- v0.19 物理级黑名单（主仓钦定，比赛安全护城河） ------------------------
# 标题包含以下任一关键词的窗口 = 受保护窗口（真实个人账号 / 支付 / 银行 /
# 凭据类界面）：**无论 API 传什么 hwnd**，输入前一律 403 PROTECTED_WINDOW
# 拒绝并写审计（protected_window_block），绝不发送哪怕一个点击事件。
# 只读采集（截图 / OCR / 窗口枚举）不受限。硬编码、无环境变量开关、
# 无任何放行通道——宁可错杀（改窗口标题即可化解），绝不漏杀一次。
GHOST_PROTECTED_TITLES: tuple = ("莫光良", "肖悦", "微信", "支付宝",
                                 "银行", "密码")


def protected_title_token(text: Any) -> Optional[str]:
    """返回命中的受保护关键词；未命中 None。只读纯函数（大小写不敏感子串）。"""
    raw = str(text or "")
    if not raw:
        return None
    lowered = raw.lower()
    for token in GHOST_PROTECTED_TITLES:
        if token and token.lower() in lowered:
            return token
    return None


def protected_title_reason(text: Any, source: str = "window title"
                           ) -> Optional[str]:
    """命中返回拒绝理由（含关键词，供审计）；放行 None。"""
    token = protected_title_token(text)
    if not token:
        return None
    return ("protected-window {} contains physical-blacklist token {!r} "
            "(GHOST_PROTECTED_TITLES: zero input - no click/type/drag/"
            "foreground activation)".format(source, token))


def protected_window_reason(info: Optional[Dict[str, Any]]) -> Optional[str]:
    """window_info 字典 → 受保护窗口拒绝理由；无窗口/未命中 None。"""
    if not info:
        return None
    return protected_title_reason(info.get("title"), "window title")


def list_windows() -> List[Dict[str, Any]]:
    """列出当前可定位的顶层窗口（见模块 docstring 的排除规则）。"""
    out: List[Dict[str, Any]] = []
    fg = win32gui.GetForegroundWindow()

    def _cb(hwnd: int, _acc: Any) -> bool:
        if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
            return True
        if win32gui.IsIconic(hwnd):
            return True  # 最小化
        ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        if ex & win32con.WS_EX_TOOLWINDOW:
            return True  # 系统工具窗（托盘浮层等）
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        if right - left <= 0 or bottom - top <= 0:
            return True  # 零尺寸
        title = win32gui.GetWindowText(hwnd)
        if not title:
            return True  # 无标题辅助表面
        out.append({
            "hwnd": int(hwnd),
            "title": title,
            "class_name": win32gui.GetClassName(hwnd),
            "rect": [int(left), int(top), int(right), int(bottom)],
            "is_minimized": False,  # 最小化窗口已在上面排除
            "is_foreground": hwnd == fg,
            # v0.19 隐私账号红线：只标注、不隐藏——调用方据此绝不向该窗口
            # 发任何输入（safety_gate 会在输入咽喉二次强制拒绝）。
            "private": privacy.is_private_title(title),
            # v0.19 物理级黑名单：微信/支付宝/银行/密码等受保护窗口同样
            # 只标注、绝不输入（controller / browser_driver 在咽喉强制 403）。
            "protected": protected_title_token(title) is not None,
        })
        return True

    win32gui.EnumWindows(_cb, None)
    return out


def get_rect(hwnd: int) -> Optional[List[int]]:
    """当前 rect；hwnd 无效 / 已最小化 / 零尺寸 → None。每次实时获取，不缓存。"""
    hwnd = int(hwnd) if hwnd else 0
    if not hwnd or not win32gui.IsWindow(hwnd):
        return None
    if win32gui.IsIconic(hwnd):
        return None
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    if right - left <= 0 or bottom - top <= 0:
        return None
    return [int(left), int(top), int(right), int(bottom)]


def foreground_hwnd() -> Optional[int]:
    """当前前台窗口 hwnd；无则 None。"""
    hwnd = win32gui.GetForegroundWindow()
    return int(hwnd) if hwnd else None


def wait_stable(hwnd: int, timeout: float = 2.0, stable_frames: int = 3,
                max_drift_px: int = 1) -> bool:
    """连续 stable_frames 次 GetWindowRect 漂移 ≤ max_drift_px 才算稳定；超时 False。"""
    deadline = time.monotonic() + timeout
    prev = get_rect(hwnd)
    if prev is None:
        return False
    stable = 1
    while time.monotonic() < deadline:
        time.sleep(0.15)
        cur = get_rect(hwnd)
        if cur is None:
            return False
        drift = max(abs(cur[0] - prev[0]), abs(cur[1] - prev[1]),
                    abs(cur[2] - prev[2]), abs(cur[3] - prev[3]))
        stable = stable + 1 if drift <= max_drift_px else 1
        if stable >= stable_frames:
            return True
        prev = cur
    return False
