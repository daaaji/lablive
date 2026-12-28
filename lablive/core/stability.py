"""Per-wait stability tracking. A timer alone cannot establish sensor stability."""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass

WAIT_UNTIL_OUTPUTS = ("value", "stable_s", "waited_s")


class WhileLimitReached(RuntimeError):
    code = "LIMIT_REACHED"


class StabilityTimeout(TimeoutError):
    code = "TIMEOUT"


@dataclass
class StabilityWindow:
    target: float
    tolerance: float
    stable_s: float
    max_gap_s: float
    since: float | None = None
    last: float | None = None

    def observe(self, now: float, value) -> float | None:
        if (not isinstance(value, (float, int)) or isinstance(value, bool)
                or not math.isfinite(value)
                or not self.target - self.tolerance <= value <= self.target + self.tolerance):
            self.since = self.last = None
            return None
        if self.last is None or now - self.last > self.max_gap_s:
            self.since = now
        self.last = now
        elapsed = now - self.since
        return elapsed if elapsed >= self.stable_s else None


class StabilityMonitor:
    """Subscribe only to polls started during this wait, including parallel waiters."""

    def __init__(self):
        self.changed = threading.Condition()
        self.wake = threading.Event()
        self.subscriptions = {}

    def sources(self):
        with self.changed:
            return {source for source, _ in self.subscriptions.values()}

    def listeners(self, source):
        with self.changed:
            return [callback for key, callback in self.subscriptions.values() if key == source]

    def wait(self, ctx):
        p = ctx.params
        source, field = p["source_id"], p["field"]
        window = StabilityWindow(p["target"], p["tolerance"], p["stable_s"], p["max_gap_s"])
        start = time.monotonic()
        deadline = start + p["timeout_s"]
        result = {}

        def receive(record):
            with self.changed:
                now = time.monotonic()
                if result or now >= deadline:
                    return
                value = record.get(field) if record.get("out_on", True) else None
                stable = window.observe(now, value)
                if stable is not None:
                    result.update(value=value, stable_s=stable, waited_s=now - start)
                    self.changed.notify_all()

        with self.changed:
            self.subscriptions[ctx.node_id] = (source, receive)
            self.wake.set()
            try:
                while True:
                    ctx.check_abort()
                    if result:
                        return result
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise StabilityTimeout(f"TIMEOUT: {source}.{field} 안정화 시간 초과 ({p['timeout_s']:g}s)")
                    self.changed.wait(min(0.05, remaining))
            finally:
                del self.subscriptions[ctx.node_id]
