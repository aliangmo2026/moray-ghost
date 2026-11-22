"""可视化安全审计日志查看器（v0.19 比赛演示亮点）：实时滚动 data/ghost_audit.jsonl。

每行按语义着色：
- 红色   = 拦截/危险：403 PROTECTED_WINDOW / PRIVATE_WINDOW_FORBIDDEN /
           READ_ONLY_MODE / 409 PENDING_APPROVAL / UAC FATAL / 熔断 / 一切
           status>=400 与 *_block 事件——鼠标为什么没动，这里一目了然；
- 绿色   = 成功：status==200 / ok=true 的动作与决策；
- 黄色   = 告警：降级 / 等待未达 / 节流 / 重试跳过等值得留意的决策；
- 暗灰   = 普通信息（wait_state、guard 放行等）。

顶部实时累计 拦截/成功/告警 计数——演示时这就是"安全护城河"的记分牌。

用法（标准库实现，零第三方依赖）：
    .venv\\Scripts\\python.exe scripts\\audit_viewer.py                # 跟随滚动
    .venv\\Scripts\\python.exe scripts\\audit_viewer.py --lines 50    # 先回放 50 条
    .venv\\Scripts\\python.exe scripts\\audit_viewer.py --errors-only # 只看拦截
    .venv\\Scripts\\python.exe scripts\\audit_viewer.py --no-follow   # 打完即退
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Windows 旧控制台启用 ANSI VT 序列（Windows Terminal 原生支持，此调用幂等）
os.system("")

AUDIT_PATH = ROOT / "data" / "ghost_audit.jsonl"

RESET = "\033[0m"
COLORS = {
    "red": "\033[1;91m",
    "green": "\033[1;92m",
    "yellow": "\033[1;93m",
    "dim": "\033[90m",
    "cyan": "\033[1;96m",
    "white": "\033[1;97m",
}

# 拦截/危险类审计事件（无 status 字段也判红）：后缀 _block 的事件按通配处理。
DENY_EVENTS = frozenset({
    "private_window_block", "protected_window_block", "read_only_block",
    "uac_fatal", "guard_pending", "guard_unavailable", "system1_refused",
    "rate_circuit_break", "source_denied", "estop_triggered",
})
# 告警类：值得注意但非拦截的决策。
WARN_EVENTS = frozenset({
    "virtual_fallback", "wait_before_unmet", "wait_after_unmet",
    "action_throttle", "action_skipped", "step_retry", "step_retry_skipped",
    "virtual_pointer_skipped",
})

# 展示时按优先级挑的关键字段
_DETAIL_KEYS = ("action", "op", "channel", "x", "y", "process", "title",
                "reason", "detail", "trace_id", "hwnd", "rule")


def classify(row: Dict[str, Any]) -> Tuple[str, str]:
    """审计行 → (色键, 徽标)。红 > 黄 > 绿 > 暗灰（拦截信息绝不被冲淡）。"""
    event = str(row.get("event") or "")
    status = row.get("status")
    ok = row.get("ok")
    status_num: Optional[int] = None
    try:
        status_num = int(status)
    except (TypeError, ValueError):
        status_num = None
    if (status_num is not None and status_num >= 400) \
            or ok is False or event in DENY_EVENTS or event.endswith("_block"):
        label = "{} {}".format(status_num or "BLOCK", event)
        return "red", label
    if event in WARN_EVENTS:
        return "yellow", event
    if status_num == 200 or ok is True:
        label = ("{} {}".format(status_num, event)
                 if status_num is not None else event)
        return "green", label
    return "dim", event or "event"


def _short(value: Any, limit: int = 48) -> str:
    text = str(value)
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def render_row(row: Dict[str, Any], color: bool = True) -> str:
    """一行审计 → 一行人类可读的着色文本。"""
    key, label = classify(row)
    ts = str(row.get("ts") or "")[11:23] or "--:--:--.---"
    parts: List[str] = []
    for name in _DETAIL_KEYS:
        value = row.get(name)
        if value is None or value == "":
            continue
        if name == "trace_id":
            parts.append("trace=" + _short(value, 14))
        elif name == "title":
            parts.append("title=" + repr(_short(value, 40)))
        elif name in ("reason", "detail"):
            parts.append(_short(value, 72))
        else:
            parts.append("{}={}".format(name, _short(value, 24)))
    plain = "{} {:<34} {}".format(ts, label, " ".join(parts))
    if not color:
        return plain
    return COLORS[key] + plain + RESET


def _header(audit_path: Path, counts: Dict[str, int], following: bool,
            color: bool) -> str:
    text = ("== moray-ghost audit | {} | 拦截 {} | 成功 {} | 告警 {} | {} =="
            .format(_short(str(audit_path), 52), counts.get("red", 0),
                    counts.get("green", 0), counts.get("yellow", 0),
                    "跟随中 Ctrl+C 退出" if following else "快照"))
    if not color:
        return text
    return COLORS["cyan"] + text + RESET


def run(audit_path: Path, follow: bool = True, initial_lines: int = 30,
        poll_seconds: float = 0.5, line_filter: str = "",
        errors_only: bool = False, color: bool = True) -> None:
    """实时滚动展示审计文件；文件不存在时跟随模式会等待其出现。"""
    counts: Dict[str, int] = {"red": 0, "green": 0, "yellow": 0}
    if color:
        print(COLORS["white"] + "  Ghost 审计视图：红=拦截 绿=成功 黄=告警"
              + RESET)
    offset = 0
    printed_any = False

    def _consume(fh: Any) -> int:
        nonlocal offset, printed_any
        shown = 0
        while True:
            line = fh.readline()
            if not line:
                return shown
            offset += len(line.encode("utf-8"))
            raw = line.strip()
            if not raw:
                continue
            if line_filter and line_filter.lower() not in raw.lower():
                continue
            try:
                row = json.loads(raw)
            except ValueError:
                row = {"event": raw[:120]}
            key, _label = classify(row)
            if errors_only and key != "red":
                continue
            counts[key] = counts.get(key, 0) + 1
            print(render_row(row, color=color), flush=True)
            printed_any = True
            shown += 1

    # 初始历史：整文件按行回放最后 N 条（不统计进跟随 offset 之前的计数?——
    # 计数从历史开始累计，演示时回放段同样进记分牌）。
    if audit_path.is_file():
        with open(audit_path, "r", encoding="utf-8", errors="replace") as fh:
            history = fh.readlines()
        for raw in history[-max(0, initial_lines):]:
            if not raw.strip():
                continue
            if line_filter and line_filter.lower() not in raw.lower():
                continue
            try:
                row = json.loads(raw.strip())
            except ValueError:
                row = {"event": raw.strip()[:120]}
            key, _label = classify(row)
            if errors_only and key != "red":
                continue
            counts[key] = counts.get(key, 0) + 1
            print(render_row(row, color=color), flush=True)
            printed_any = True
        offset = audit_path.stat().st_size
    else:
        print("[audit] 文件尚不存在：{}".format(audit_path), flush=True)

    print(_header(audit_path, counts, follow, color), flush=True)

    if not follow:
        if not printed_any:
            print("[audit] （没有可展示的审计行）", flush=True)
        return

    try:
        while True:
            if not audit_path.is_file():
                time.sleep(poll_seconds)
                continue
            size = audit_path.stat().st_size
            if size < offset:  # 轮转/重建：从头再来
                offset = 0
            if size > offset:
                with open(audit_path, "r", encoding="utf-8",
                          errors="replace") as fh:
                    fh.seek(offset)
                    _consume(fh)
                print("\r" + _header(audit_path, counts, follow, color)
                      + "\033[K", flush=True)
            time.sleep(poll_seconds)
    except KeyboardInterrupt:
        print("\n" + _header(audit_path, counts, False, color), flush=True)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="moray-ghost 审计日志可视化：红=拦截 绿=成功 黄=告警")
    parser.add_argument("--file", default=str(AUDIT_PATH),
                        help="审计 JSONL 路径（默认 data/ghost_audit.jsonl）")
    parser.add_argument("--lines", type=int, default=30,
                        help="启动时回放最后 N 条历史（默认 30）")
    parser.add_argument("--no-follow", action="store_true",
                        help="只展示当前内容后退出（不滚动）")
    parser.add_argument("--interval", type=float, default=0.5,
                        help="跟随轮询间隔秒（默认 0.5）")
    parser.add_argument("--filter", default="",
                        help="只显示包含该子串的行（大小写不敏感）")
    parser.add_argument("--errors-only", action="store_true",
                        help="只显示红色拦截行")
    parser.add_argument("--plain", action="store_true",
                        help="禁用 ANSI 颜色（重定向到文件时用）")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    run(Path(args.file), follow=not args.no_follow,
        initial_lines=max(0, args.lines), poll_seconds=max(0.05, args.interval),
        line_filter=args.filter, errors_only=args.errors_only,
        color=not args.plain)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
