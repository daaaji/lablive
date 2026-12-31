"""Simulation-only thermal stage with a first-order approach to the setpoint."""
from datetime import datetime, timezone
import math
from time import monotonic

from lablive.core.bus import Priority
from lablive.core.driver import BaseDriver


def validate_settings(target, tau_s):
    if not math.isfinite(target) or target < -273.15:
        raise ValueError("목표 온도는 절대영도 이상의 유한한 값이어야 합니다.")
    if not math.isfinite(tau_s) or tau_s <= 0:
        raise ValueError("모의 열 시정수는 양수여야 합니다.")


def thermal_response(initial, target, elapsed_s, tau_s):
    return target + (initial - target) * math.exp(-max(0.0, elapsed_s) / tau_s)


class Driver(BaseDriver):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.transport.transport != "sim":
            raise ValueError("모의 온도 제어기는 --sim 전용입니다.")
        self._initial = self._target = 25.0
        self._tau = 1.0
        self._start = monotonic()
        self._enabled = False

    def _temperature(self, now):
        return thermal_response(self._initial, self._target, now - self._start, self._tau)

    def _sample(self, now):
        return {"temp_c": self._temperature(now), "setpoint_c": self._target,
                "out_on": int(self._enabled), "stage_elapsed_s": now - self._start,
                "software_command_utc": datetime.now(timezone.utc).isoformat(timespec="microseconds")}

    def set_target(self, target, tau_s):
        validate_settings(target, tau_s)

        def apply():
            now = monotonic()
            self._initial = self._temperature(now)
            self._target, self._tau, self._start = target, tau_s, now
            self._enabled = True
            return self._sample(now)

        return self.transport.worker.submit(apply, device_id=self.device_id)

    def read_temperature(self, *, poll=False):
        return self.transport.worker.submit(lambda: self._sample(monotonic()),
                                            priority=Priority.POLL if poll else Priority.CONTROL,
                                            device_id=self.device_id)

    def safe_off(self, reason="finish"):
        def disable():
            now = monotonic()
            self._initial = self._temperature(now)
            self._target, self._start = 25.0, now
            self._enabled = False

        try:
            worker = self.transport.worker
            with worker.emergency_stop(self.device_id, keep_latched=reason == "estop"):
                worker.submit(disable, priority=Priority.EMERGENCY, device_id=self.device_id)
                off = worker.submit(lambda: not self._enabled, priority=Priority.EMERGENCY,
                                    device_id=self.device_id)
        except Exception:  # noqa: BLE001
            off = False
        self.last_safe_off_status = "verified_off" if off else "failed"
        return off
