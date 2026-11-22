"""动作节流与指数退避（v0.19 高可用）：全局最小动作间隔 + 失败重试退避。

两条独立机制，都与"拟人化伪装"无关——目标是保护目标应用、稳定回放节奏、
避免失败瞬间的无效重试风暴：

1. ``wait_action_slot()``：任意两次真实动作（physical / virtual）之间保证
   ``GHOST_ACTION_INTERVAL`` 秒的最小间隔。在**锁外**排队：不占用窗口锁、
   不阻塞其它窗口的动作，也绝不计入 controller 的动作硬超时预算。
   并发请求通过模块内的"时间槽预约"原子排队，不会同时醒来一起打目标应用。

2. ``backoff_delay()`` / ``retry_call()``：失败后的指数退避（默认
   base 0.3s × 2^n，封顶 5s）。默认不抖动的确定性序列便于复盘；需要
   分布式重试时显式给 ``jitter``（标准 retry jitter，非行为伪装）。

配置：GHOST_ACTION_INTERVAL（秒，0=关闭）、GHOST_ACTION_INTERVAL_MAX_WAIT
（单次节流等待上限，防畸形配置挂死请求线程）。
"""
from __future__ import annotations

import random
import threading
import time
from typing import Any, Callable, Dict, Optional, TypeVar

from . import config

T = TypeVar("T")

_slot_lock = threading.Lock()
_next_slot = 0.0  # 下一次允许启动动作的 monotonic 时间


def reset() -> None:
    """测试/运维重置节流基准（生产无需调用）。"""
    global _next_slot
    with _slot_lock:
        _next_slot = 0.0


def wait_action_slot(interval: Optional[float] = None,
                     max_wait: Optional[float] = None) -> Dict[str, Any]:
    """预约并等待一个动作时间槽；返回 {"waited_ms","interval_s","clamped"}。

    约定：首次调用不等待（槽从当前时刻开始计）；后续调用按全局最小间隔
    排队。interval<=0 → 立即返回（零开销，v0.18 行为不变）。
    """
    gap = config.ACTION_INTERVAL if interval is None else max(0.0, float(interval))
    cap = (config.ACTION_INTERVAL_MAX_WAIT if max_wait is None
           else max(0.0, float(max_wait)))
    if gap <= 0:
        return {"waited_ms": 0, "interval_s": 0.0, "clamped": False}

    global _next_slot
    clamped = False
    with _slot_lock:
        now = time.monotonic()
        scheduled = max(now, _next_slot)
        wait = scheduled - now
        if cap and wait > cap:
            scheduled = now + cap
            wait = cap
            clamped = True
        _next_slot = scheduled + gap
    if wait > 0:
        # 分片 sleep：便于被解释器及时响应（无需 abort 语义，请求线程独占）。
        deadline = scheduled
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.05, remaining))
    return {"waited_ms": int(round(wait * 1000)),
            "interval_s": gap, "clamped": clamped}


def backoff_delay(attempt: int, base: float = 0.3, factor: float = 2.0,
                  max_delay: float = 5.0, jitter: float = 0.0) -> float:
    """第 attempt 次失败后的等待秒数（attempt 从 0 开始：base × factor^n）。

    jitter > 0 时在 ±jitter 比例内均匀抖动（标准重试抖动，防惊群）。
    """
    n = max(0, int(attempt))
    delay = min(max(0.0, float(max_delay)),
                max(0.0, float(base)) * (max(1.0, float(factor)) ** n))
    if jitter > 0:
        delay *= 1.0 + random.uniform(-float(jitter), float(jitter))
    return max(0.0, delay)


def sleep_cancelable(seconds: float,
                     cancel_event: Optional[threading.Event] = None) -> bool:
    """可取消 sleep；被取消返回 False。用于任务重试间隙（不能无视取消）。"""
    deadline = time.monotonic() + max(0.0, float(seconds))
    while True:
        if cancel_event is not None and cancel_event.is_set():
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        if cancel_event is not None:
            cancel_event.wait(min(0.1, remaining))
        else:
            time.sleep(min(0.1, remaining))


def retry_call(fn: Callable[[], T], attempts: int = 3,
               base: float = 0.3, factor: float = 2.0,
               max_delay: float = 5.0, jitter: float = 0.0,
               retry_on: tuple = (Exception,),
               on_retry: Optional[Callable[[int, BaseException, float], None]] = None,
               cancel_event: Optional[threading.Event] = None) -> T:
    """执行 fn，失败按指数退避重试；最后一次异常原样抛出。

    on_retry(attempt_index, exc, delay_seconds) 在每次重试前调用（审计挂点）。
    """
    total = max(1, int(attempts))
    for i in range(total):
        try:
            return fn()
        except retry_on as exc:  # type: ignore[misc]
            if i >= total - 1:
                raise
            delay = backoff_delay(i, base=base, factor=factor,
                                  max_delay=max_delay, jitter=jitter)
            if on_retry is not None:
                on_retry(i, exc, delay)
            if not sleep_cancelable(delay, cancel_event):
                raise
    raise RuntimeError("unreachable")  # pragma: no cover
