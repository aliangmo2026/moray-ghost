"""trace_id 上下文（v0.19 可观测性）：动作 / 任务 / 等待决策共享一条追踪链。

设计：
- 每个 run_action 调用在入口确定 trace_id（payload.trace_id 优先，否则生成）；
- 通过 contextvars 传递，audit_sink.write 自动注入 ``trace_id`` 字段，
  因此重试、降级、跳过、等待超时等所有决策行天然可串联（零散点改造）；
- Python 线程不继承 contextvars：controller 的动作执行线程、task_queue
  的任务线程必须在入口显式 ``bind(task.trace_id)``（见 controller/task_runner）；
- trace_id 只做关联标识，不含身份信息；长度固定 tr-<16 hex>。
"""
from __future__ import annotations

import contextvars
import uuid
from contextlib import contextmanager
from typing import Any, Iterator, Optional

_TRACE_ID: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar(
    "ghost_trace_id", default=None)

PREFIX = "tr-"


def new_trace_id() -> str:
    """生成新 trace_id（32 位十六进制截断到 16 位，够用且短）。"""
    return PREFIX + uuid.uuid4().hex[:16]


def current_trace_id() -> Optional[str]:
    return _TRACE_ID.get()


def ensure_trace_id(value: Any = None) -> str:
    """规范化外部传入的 trace_id；空值/非法 → 生成新值。

    只做轻量校验（可打印、长度受限），避免把任意 payload 原样写进审计。
    """
    text = str(value or "").strip()
    if text and len(text) <= 64 and text.isprintable() and " " not in text:
        return text
    return new_trace_id()


def bind(trace_id: Any) -> "contextvars.Token":
    """绑定当前上下文；返回 token，供 reset() 恢复。"""
    return _TRACE_ID.set(ensure_trace_id(trace_id))


def reset(token: "contextvars.Token") -> None:
    try:
        _TRACE_ID.reset(token)
    except ValueError:
        # 跨线程 reset（token 属于别的 context）时直接清空，绝不抛出打断业务
        _TRACE_ID.set(None)


@contextmanager
def use(trace_id: Any = None) -> Iterator[str]:
    """with 语法：进入时绑定，退出时恢复。"""
    tid = ensure_trace_id(trace_id)
    token = _TRACE_ID.set(tid)
    try:
        yield tid
    finally:
        reset(token)
