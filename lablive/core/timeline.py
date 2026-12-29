"""Workflow timing, relative to a single monotonic clock. No I/O on workers."""
from collections import Counter, deque
from contextlib import contextmanager
from datetime import datetime
from threading import Lock, local
from time import monotonic_ns


class RunTimeline:
    def __init__(self, abort, detail_limit=20000):
        self.origin = datetime.now().astimezone().isoformat(timespec="microseconds")
        self.zero = monotonic_ns()
        self.abort = abort
        self._lock = Lock()
        self._local = local()
        self._counts = Counter()
        self._events = []
        self._detail = deque(maxlen=detail_limit)
        self._dropped = 0

    def now(self):
        return (monotonic_ns() - self.zero) // 1000

    def start(self, kind, key, queued_us=None, **info):
        start = self.now()
        with self._lock:
            self._counts[kind, key] += 1
            attempt = self._counts[kind, key]
        return dict(kind=kind, key=key, attempt=attempt,
                    queued_us=start if queued_us is None else queued_us, start_us=start, **info)

    def end(self, event, status="completed", reason="", **info):
        event.update(end_us=self.now(), status=status, reason=reason, **info)
        with self._lock:
            if event["kind"] in ("bus", "poll", "stream") and status == "completed":
                if len(self._detail) == self._detail.maxlen:
                    self._dropped += 1
                self._detail.append(event)
            else:
                self._events.append(event)

    def error(self, event, exc):
        cancelled = self.abort.is_set() or getattr(exc, "code", "") == "CANCELLED"
        self.end(event, "aborted" if cancelled else "failed", str(exc),
                 code=getattr(exc, "code", type(exc).__name__))

    @contextmanager
    def track(self, kind, key, **info):
        event = self.start(kind, key, **info)
        prev = getattr(self._local, "owner", None)
        self._local.owner = (kind, key, event["attempt"])
        try:
            yield event
        except BaseException as exc:
            self.error(event, exc)
            raise
        else:
            self.end(event)
        finally:
            self._local.owner = prev

    def bus_task(self, bus, device, priority, fn):
        # Capture the submitter here. Only the worker knows when the bus is occupied.
        owner = getattr(self._local, "owner", None)
        queued = self.now()

        def run():
            event = self.start("bus", bus, queued, device=device, priority=priority, owner=owner)
            try:
                result = fn()
            except BaseException as exc:
                self.error(event, exc)
                raise
            self.end(event)
            return result
        return run

    def finish(self, status, summary, reason):
        detail = summary.get("failure") or summary.get("cancellation") or {}
        code = "ESTOP" if reason == "estop" else detail.get("code") or detail.get("type", "")
        message = detail.get("message") or summary.get("error", "")
        self.end(self.start("run", detail.get("node_id", "")), status, message, code=code,
                 group_path=detail.get("group_path", []), shutdown=summary.get("shutdown", {}))
        with self._lock:
            events = self._events + list(self._detail)
            dropped = self._dropped
        events.sort(key=lambda e: (e["queued_us"], e["start_us"], e["end_us"]))
        return dict(version=1, origin=self.origin, dropped=dropped, events=events)
