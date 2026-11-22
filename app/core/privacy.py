"""隐私账号窗口红线（v0.19）：标题命中用户钦定账号名的窗口 = 绝对禁入。

与 safety_gate 的关系：本模块只做纯字符串判定（不产生输入、不依赖句柄），
被三处共用，保证物理 / 虚拟 / CDP 三条通道对同一组账号名给出一致的拒绝：

- ``safety_gate.redline_window``：输入门禁（controller 锁前 + 锁内复核）；
- ``window_locator.list_windows``：窗口清单标注 ``private``（只读展示，
  仍会列出但明确标记，绝不触发任何输入）；
- ``browser_driver``：CDP 写操作前复核 tab 标题/URL。

令牌来源：``config.PRIVATE_WINDOW_TITLE_TOKENS``。默认项（莫光良 / 肖悦）
硬编码在 config，环境变量 GHOST_PRIVATE_WINDOW_TITLES 只能追加，不能移除。

判定规则：大小写不敏感的子串匹配（中文原样）；URL 先做一次 percent 解码，
防止账号名以 %XX 形式绕过。宁可错杀，绝不漏杀——误伤可由用户改窗口标题
或改用别的标题化解；漏杀一次 = 干扰真实个人账号。
"""
from __future__ import annotations

from typing import Any, Dict, Optional
from urllib.parse import unquote

from . import config


def match_token(text: Any) -> Optional[str]:
    """返回命中的隐私令牌；未命中 None。只读纯函数。"""
    raw = str(text or "")
    if not raw:
        return None
    lowered = raw.lower()
    for token in config.PRIVATE_WINDOW_TITLE_TOKENS:
        token = str(token or "").strip()
        if token and token.lower() in lowered:
            return token
    return None


def match_url(url: Any) -> Optional[str]:
    """URL 判定：原标题/解码后各查一次（账号名常被 URL 编码）。"""
    raw = str(url or "")
    return match_token(raw) or match_token(unquote(raw))


def private_reason(text: Any, source: str = "window title") -> Optional[str]:
    """命中返回拒绝理由（含令牌，供审计）；放行 None。"""
    token = match_token(text)
    if not token:
        return None
    return ("private-account {} contains user red-line token {!r} "
            "(zero input: no click/type/drag/foreground activation)"
            .format(source, token))


def private_window_reason(info: Optional[Dict[str, Any]]) -> Optional[str]:
    """window_info 字典 → 隐私拒绝理由；无窗口/未命中 None。"""
    if not info:
        return None
    return private_reason(info.get("title"), "window title")


def private_url_reason(url: Any) -> Optional[str]:
    """URL 隐私判定（含 percent 解码）：命中返回理由，放行 None。"""
    raw = str(url or "")
    token = match_url(raw)
    if not token:
        return None
    return ("private-account browser tab URL contains user red-line token {!r} "
            "(zero input on this tab)".format(token))


def is_private_title(title: Any) -> bool:
    return match_token(title) is not None


def is_private_url(url: Any) -> bool:
    return match_url(url) is not None
