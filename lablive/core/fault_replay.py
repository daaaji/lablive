"""Offline photoadmittance acquisition, fault injection and restart verification."""
from collections import Counter
from itertools import product
import math

from ..drivers.sim_temperature import thermal_response
from .modes import SimAdmittanceSweepMode, build_freq_sweep
from .point_quality import quality_fields, simulate_point
from .stability import StabilityWindow
from .store import new_run_id
from .virtual_bus import ReplayMismatch, VirtualBus, VirtualClock

SMU, LCR, STAGE = "GPIB0::24::INSTR", "GPIB0::1::INSTR", "SIM-TEMP"
RECIPE = "virtual_admittance_v1"
FAULTS = ("delay", "missing", "corrupt", "drift", "analyzer_stop")
MODELS = {SMU: "virtual SMU", LCR: "virtual LCR", STAGE: "virtual temperature controller"}


def _plan(full):
    mode = SimAdmittanceSweepMode()
    params = mode.resolve_params({"points": 81, "repeats": 3} if full else {})
    mode.safety_checks(params, mode.driver)
    return {"temperatures": list(range(20, 33)) if full else [30, 27],
            "lights": [0, 1], "biases": [0, -0.5, -1, -2] if full else [0, -1],
            "dwell_us": 30_000_000, "params": params}


def _keys(plan):
    p = plan["params"]
    freqs = build_freq_sweep(p["f_start"], p["f_stop"], p["points"])
    return product(plan["temperatures"], plan["lights"], plan["biases"],
                   range(1, p["repeats"] + 1), freqs)


def point_counts(points):
    return Counter((p["setpoint_c"], p["light"], p["bias_V"], p["repeat"], p["freq_Hz"])
                   for p in points)


def compare_keys(reference, restart):
    return {"missing": len(reference.keys() - restart.keys()),
            "extra": len(restart.keys() - reference.keys()),
            "reference_duplicates": sum(reference.values()) - len(reference),
            "restart_duplicates": sum(restart.values()) - len(restart)}


class Fault(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def inject(fault, address, reply, duration):
    if address == SMU and fault == "delay":
        return reply, duration + 500_000
    if address == LCR and fault == "missing":
        return None, duration
    if address == LCR and fault == "corrupt":
        return "invalid,response", duration
    if address == STAGE and fault == "drift":
        return str(float(reply) + 2.0), duration
    return reply, duration


class Trial:
    def __init__(self, plan, scenario, at, recording):
        self.plan = plan
        self.scenario = scenario
        self.at = at
        self.clock = VirtualClock()
        self.bus = VirtualBus(self.clock, recording)
        self.points = []
        self.enabled = set()
        self.temp = 25.0
        self.effect = {}

    def stabilize(self, target):
        window = StabilityWindow(target, 0.1, 0.4, 1.0)
        initial = self.temp
        for tick in range(1, 31):
            self.clock.advance(200_000)
            self.temp = thermal_response(initial, target, tick / 5, 0.25)
            if window.observe(tick / 5, self.temp) is not None:
                return
        raise Fault("STABILITY_TIMEOUT")

    def acquire(self):
        self.enabled.update((STAGE, SMU))
        previous = None
        for index, key in enumerate(_keys(self.plan), 1):
            target, light, bias, repeat, freq = key
            if target != previous:
                self.stabilize(target)
                previous = target
            self.clock.advance(self.plan["dwell_us"])
            self.temp = thermal_response(self.temp, target, self.plan["dwell_us"] / 1e6, 0.25)
            params = dict(self.plan["params"], light=light, bias_v=bias)
            if self.bus.recording is None:
                model = simulate_point({"temp_c": self.temp, "setpoint_c": target, "out_on": 1},
                                       params, freq, repeat)
            fault = self.scenario if index == self.at else None
            current, response, temperature = self.bus.batch(index, [
                (SMU, f"BIAS {bias} CURRENT?", lambda: str(model["raw_I_A"])),
                (LCR, f"Y? {target} {light} {bias} {freq} {repeat}", lambda: f"{model['G']},{model['B']}"),
                (STAGE, f"TEMP? {target}", lambda: str(self.temp)),
            ], transform=lambda *args: inject(fault, *args))
            if fault in FAULTS:
                self.effect = {"point": index, "at_us": self.clock.now_us}
            if fault == "delay":
                lcr = dict(zip(self.bus.columns, self.bus.rows[-2]))
                self.effect["queue_wait_us"] = lcr["sent_us"] - lcr["queued_us"]
            if None in (current, response, temperature):
                raise Fault("TIMEOUT")
            if fault == "analyzer_stop":
                # The raw replies have arrived but the point has not been analyzed.
                raise Fault("ANALYZER_STOPPED")
            try:
                g, b = map(float, response.split(","))
                current, temperature = float(current), float(temperature)
                magnitude = math.hypot(g, b)
                flags = quality_fields(admittance=magnitude, range_s=params["range_s"],
                                       current=current, limit_a=params["limit_a"], temp_c=temperature,
                                       setpoint_c=target, tolerance_c=params["tolerance_c"])
            except (ValueError, TypeError) as exc:
                raise Fault("INVALID_RESPONSE") from exc
            self.points.append({"point": index, "virtual_us": self.clock.now_us, "setpoint_c": target,
                                "light": light, "bias_V": bias, "repeat": repeat, "freq_Hz": freq,
                                "temp_c": temperature, "raw_I_A": current, "G": g, "B": b, "Y": magnitude,
                                **flags})
        self.bus.check_exhausted()

    def shutdown(self):
        # An independent local shutdown is required even on an early replay mismatch.
        control = VirtualBus(self.clock)
        status = {}
        for address in (SMU, STAGE):
            def disable():
                self.enabled.discard(address)
                return "OK"

            control.batch(0, [(address, "OUTPUT OFF", disable)])
            reply, = control.batch(0, [(address, "OUTPUT?", lambda: str(int(address in self.enabled)))])
            status[address] = "verified_off" if reply == "0" else "failed"
        return status, control.rows


def _run(store, plan, scenario, at, source=None, recording=None):
    trial = Trial(plan, scenario, at, recording)
    rid = new_run_id("virtual")
    store.create_run(rid, RECIPE, note=scenario,
                     params={"sim": True, "scenario": scenario, "source": source, "at": at, "plan": plan},
                     instruments={k: {"model": v, "firmware": "sim-v1"} for k, v in MODELS.items()})
    status, error = "completed", None
    try:
        trial.acquire()
    except Fault as exc:
        status = "aborted" if exc.code == "ANALYZER_STOPPED" else "failed"
        error = exc.code
    except BaseException as exc:
        status, error = "failed", str(exc)
        raise
    finally:
        shutdown, commands = trial.shutdown()
        summary = {"virtual_us": trial.clock.now_us, "points": len(trial.points), "error": error,
                   "effect": trial.effect, "shutdown": shutdown,
                   "deviations": sum(p["temp_deviation"] for p in trial.points)}
        try:
            store.add_series(rid, "commands", VirtualBus.columns, trial.bus.rows)
            store.add_series(rid, "shutdown", VirtualBus.columns, commands)
            if trial.points:
                columns = list(trial.points[0])
                store.add_series(rid, "points" if status == "completed" else "partial_points",
                                 columns, [list(p.values()) for p in trial.points])
        except Exception as exc:
            status = "failed"
            summary["error"] = str(exc)
            raise
        finally:
            store.finish_run(rid, status, summary)
    return {"run_id": rid, "scenario": scenario, "status": status, **summary}


def virtual_trace(store, run_id, point=None):
    run = store.get_run(run_id)
    if not run or run["recipe"] != RECIPE:
        raise ValueError("가상 측정 회차 ID가 필요합니다.")
    if point is None:
        point = run["params"]["at"] or 1
    data = {}
    for series in store.get_series(run_id):
        if series["name"] in ("commands", "shutdown"):
            data[series["name"]] = [dict(zip(series["columns"], row)) for row in series["rows"]
                                    if series["name"] == "shutdown" or row[1] == point]
    if not data.get("commands"):
        raise ValueError(f"포인트 {point}의 명령 기록이 없습니다.")
    return {"run_id": run_id, "scenario": run["note"], "status": run["status"], "point": point, **data}


def run_suite(store, *, full=False, at=4, source=None):
    plan = _plan(full)
    if source is not None:
        source = store.resolve_run_id(source)
        run = store.get_run(source)
        if not run or run["recipe"] != RECIPE or run["status"] != "completed" or run["note"] != "normal":
            raise ValueError("정상 가상 측정 회차 ID가 필요합니다.")
        plan = run["params"].get("plan")
        if plan not in (_plan(False), _plan(True)):
            raise ValueError("지원하지 않는 가상 측정 계획입니다.")
    expected = Counter(_keys(plan))
    if not 1 <= at <= len(expected):
        raise ValueError(f"장애 포인트는 1~{len(expected)} 사이여야 합니다.")
    if source is None:
        source = _run(store, plan, "normal", None)["run_id"]
    reference = point_counts(store.get_quality_points(source))
    if reference != expected:
        raise ReplayMismatch("정상 회차 포인트 키가 측정 계획과 다릅니다.")
    series = next((s for s in store.get_series(source) if s["name"] == "commands"), None)
    if not series or series["columns"] != VirtualBus.columns:
        raise ReplayMismatch("버스 명령 기록이 없습니다.")
    if len(series["rows"]) != 3 * len(expected):
        raise ReplayMismatch(f"정상 회차의 요청 수 불일치 (예상 {3 * len(expected)}, 기록 {len(series['rows'])})")
    recording = [dict(zip(series["columns"], row)) for row in series["rows"]]
    del series
    trials = [_run(store, plan, scenario, at, source, recording) for scenario in FAULTS]
    baseline = recording[3 * (at - 1) + 1]
    expected_delay = baseline["sent_us"] - baseline["queued_us"] + 500_000
    del recording
    # A new simulated acquisition starts from ambient, never from the partial result or its tape.
    restart = _run(store, plan, "restart", None, trials[-1]["run_id"])
    counts = point_counts(store.get_quality_points(restart["run_id"]))
    comparison = compare_keys(reference, counts)
    delay, missing, corrupt, drift, stopped = trials
    passed = (not any(comparison.values()) and restart["status"] == "completed"
              and delay["status"] == drift["status"] == "completed"
              and missing["status"] == corrupt["status"] == "failed"
              and delay["effect"].get("queue_wait_us") == expected_delay and delay["points"] == len(expected)
              and missing["error"] == "TIMEOUT" and corrupt["error"] == "INVALID_RESPONSE"
              and stopped["status"] == "aborted" and stopped["error"] == "ANALYZER_STOPPED"
              and all(r["points"] == at - 1 for r in (missing, corrupt, stopped))
              and drift["deviations"] == 1 and drift["points"] == len(expected)
              and all(set(r["shutdown"].values()) == {"verified_off"} for r in trials + [restart]))
    return {"normal": source, "expected_points": len(expected), "trials": trials, "restart": restart,
            "comparison": comparison, "passed": passed}
