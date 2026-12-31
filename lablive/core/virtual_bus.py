"""Deterministic, in-memory command transport. No worker threads or hardware fallback."""
from dataclasses import dataclass

from .bus import bus_key


@dataclass
class VirtualClock:
    now_us: int = 0

    def advance(self, microseconds):
        if type(microseconds) is not int or microseconds < 0:
            raise ValueError("가상 시간은 0 이상의 정수 µs 단위로 진행합니다.")
        self.now_us += microseconds


class ReplayMismatch(ValueError):
    pass


class VirtualBus:
    """Submit simultaneous requests in order, serializing only shared bus keys."""

    columns = ["seq", "point", "bus", "address", "request", "response", "timeout_us",
               "scheduled_us", "queued_us", "sent_us", "response_us", "processed_us"]

    def __init__(self, clock, recording=None):
        self.clock = clock
        self.recording = recording
        self.rows = []
        self.index = 0

    def _recorded(self, point, address, command, timeout_us):
        if self.index >= len(self.recording):
            raise ReplayMismatch(f"#{self.index + 1} 기록 없음, 요청 {address} {command}")
        row = self.recording[self.index]
        expected = (self.index + 1, point, bus_key(address), address, command, timeout_us)
        actual = tuple(row.get(k) for k in ("seq", "point", "bus", "address", "request", "timeout_us"))
        if actual != expected:
            raise ReplayMismatch(f"#{self.index + 1} 기록 {actual!r}, 요청 {expected!r}")
        response = row.get("response")
        times = [row.get(k) for k in ("scheduled_us", "queued_us", "sent_us", "response_us", "processed_us")]
        if any(type(t) is not int or t < 0 for t in times) or times != sorted(times):
            raise ReplayMismatch(f"#{self.index + 1} 시간 기록 손상")
        duration = row["response_us"] - row["sent_us"]
        if not isinstance(response, str) or duration >= timeout_us:
            raise ReplayMismatch(f"#{self.index + 1} 정상 응답 또는 시간 기록 손상")
        return response, duration

    def batch(self, point, requests, *, transform=None, timeout_us=1_000_000):
        """Each request contains address, command, and a lazy simulator response."""
        start = self.clock.now_us
        available = {}
        replies = []
        for address, command, respond in requests:
            bus = bus_key(address)
            sent = available.get(bus, start)
            if self.recording is None:
                reply, duration = respond(), 2_000
            else:
                reply, duration = self._recorded(point, address, command, timeout_us)
            self.index += 1
            if transform is not None:
                reply, duration = transform(address, reply, duration)
            if reply is None or duration >= timeout_us:
                reply, duration = None, timeout_us
            end = sent + duration
            available[bus] = end
            self.rows.append([self.index, point, bus, address, command, reply, timeout_us,
                              start, start, sent, end if reply is not None else None, end])
            replies.append(reply)
            # Keep elapsed work even if a later request in this batch mismatches.
            self.clock.advance(max(0, end - self.clock.now_us))
        return replies

    def check_exhausted(self):
        if self.recording is not None and self.index != len(self.recording):
            raise ReplayMismatch(f"#{self.index + 1} 이후 미사용 요청 {len(self.recording) - self.index}건")
