"""Simulated Hold polling under equal-duration idle and CPU-bound postprocessing."""
import math

from .bus import bus_key
from .driver import DriverRegistry
from .flow import FlowEngine, FlowGraph, FlowGroup, FlowNode, WorkflowExecutor
from .modes import ModeRegistry
from .safety import LimitsStore


def _p99_ms(values):
    return sorted(values)[math.ceil(0.99 * len(values)) - 1] / 1000 if values else None


def interval_stats(times, start_us, period_us, slots):
    """One observation per scheduled slot, centered on its nominal due time."""
    left = start_us + period_us // 2
    right = left + slots * period_us
    samples = sorted(t for t in times if left <= t < right)
    occupied = {(t - left) // period_us for t in samples}
    gaps = [b - a for a, b in zip(samples, samples[1:])]
    return {
        "samples": len(samples), "intervals": len(gaps), "missed": slots - len(occupied),
        "p99_ms": _p99_ms(gaps), "max_ms": max(gaps) / 1000 if gaps else None,
    }


def _bus_report(events, window):
    """Only include successful poll calls submitted during the measured window."""
    stages = ("scheduled_us", "queued_us", "sent_us", "response_us", "processed_us")
    names = ("admission", "queue", "call", "delivery")
    buses = {}
    for event in events:
        if not isinstance(event, dict) or event.get("kind") != "bus" or event.get("status") != "completed":
            continue
        owner = event.get("owner")
        if not owner or owner[0] != "poll":
            continue
        times = [event.get(key) for key in stages]
        if any(type(t) is not int for t in times) or times != sorted(times):
            raise ValueError("폴링 명령의 시각 기록이 불완전합니다.")
        if window["start_us"] <= times[0] < window["start_us"] + (window["slots"] + 0.5) * window["period_us"]:
            values = buses.setdefault(event["key"], {key: [] for key in names})
            for name, a, b in zip(names, times, times[1:]):
                values[name].append(b - a)
    return [{"bus": bus, "calls": len(values["queue"]),
             "p99_ms": {key: _p99_ms(times) for key, times in values.items()}}
            for bus, values in sorted(buses.items())]


def poll_report(trace):
    if not isinstance(trace, dict) or trace.get("dropped") or not isinstance(trace.get("events"), list):
        raise ValueError("타임라인이 없거나 일부 기록이 누락되었습니다.")
    windows = [e for e in trace["events"] if isinstance(e, dict) and e.get("kind") == "benchmark"]
    if len(windows) != 1 or windows[0].get("status") != "completed":
        raise ValueError("완료된 폴링 비교 구간이 없습니다.")
    window = windows[0]
    if (not isinstance(window.get("sensors"), dict) or not window["sensors"]
            or window.get("key") not in ("on", "off")
            or any(type(window.get(k)) is not int for k in ("start_us", "end_us", "period_us", "slots"))
            or min(window["period_us"], window["slots"]) <= 0
            or window["end_us"] < window["start_us"] + window["period_us"] * window["slots"]):
        raise ValueError("폴링 비교 구간의 센서 또는 시각 기록이 손상되었습니다.")
    sensors = []
    for node, bus in sorted(window["sensors"].items()):
        times = [e["sample_us"] for e in trace["events"] if isinstance(e, dict) and e.get("kind") == "poll"
                 and e.get("status") == "completed" and e.get("key") == node
                 and e.get("bus") == bus and type(e.get("sample_us")) is int]
        stats = interval_stats(times, window["start_us"], window["period_us"], window["slots"])
        sensors.append({"bus": bus, "node": node, **stats})
    return {"load": window["key"], "period_ms": window["period_us"] / 1000,
            "slots": window["slots"], "sensors": sensors, "buses": _bus_report(trace["events"], window)}


def _graph():
    graph = FlowGraph("모의 Hold 폴링 부하 비교")
    graph.add_group(FlowGroup("measure", "Hold"))
    graph.add_group(FlowGroup("post", "후처리", order=2))
    # Separate steps keep sensor registration and polling order identical in both runs.
    for step, address in enumerate(("GPIB0::23::INSTR", "GPIB0::24::INSTR"), 1):
        graph.add_node(FlowNode(f"bias{step}", "instrument", f"Bias {step}", group_id="measure",
                                step_order=step, outputs=["meas_V"], config={
                                    "driver": "keithley2400", "mode": "dc_bias_hold", "address": address,
                                    "params": {"voltage_v": 1, "settle_s": 0}}))
    graph.add_node(FlowNode("stage", "instrument", "온도", group_id="measure", step_order=3,
                            outputs=["temp_c"], config={"driver": "sim_temperature",
                                "address": "SIM-TEMP", "mode": "temperature_hold", "params": {"target": 25}}))
    graph.add_node(FlowNode("mean", "math", "평균 전압", group_id="post", outputs=["y"],
                            config={"expr": "y = (bias1.meas_V + bias2.meas_V) / 2"}))
    graph.add_node(FlowNode("output", "plot", "후처리 결과", inputs=["in"]))
    graph.add_edge("mean", "record", "output", "in")
    return graph


def compare_polling(store, limits_path, bench_path, *, period_ms=50, slots=120):
    if not 10 <= period_ms <= 1000 or not 2 <= slots <= 1000:
        raise ValueError("주기는 10~1000 ms, 표본 슬롯 수는 2~1000이어야 합니다.")
    graph = _graph()
    sensors = {n.id: bus_key(n.config["address"]) for n in graph.nodes.values() if n.kind == "instrument"}
    drivers = DriverRegistry().load_all()
    modes = ModeRegistry().load_all()
    limits = LimitsStore(limits_path, defaults=drivers.limits_defaults())
    results = []

    def process(_node, data):
        # Runs on the step-analysis thread, outside the engine state lock.
        trace = engine.history.timeline
        with trace.track("benchmark", load, period_us=period_ms * 1000, slots=slots, sensors=sensors) as window:
            deadline = window["start_us"] + (slots + 0.5) * window["period_us"]
            signal = [data["y"] * math.sin(i / 32) for i in range(1024)]
            blocks = 0
            while (remaining := deadline - trace.now()) > 0:
                if trace.abort.is_set():
                    raise RuntimeError("폴링 비교 중단")
                if load == "off":
                    trace.abort.wait(remaining / 1_000_000)
                else:
                    window["rms"] = math.sqrt(sum(x * x for x in signal) / len(signal))
                    blocks += 1
            window["blocks"] = blocks

    for load in ("off", "on"):
        engine = FlowEngine(graph, plot_callback=process)
        executor = WorkflowExecutor(graph, engine, drivers, modes, store, limits, bench_path, log=lambda _: None)
        rid, summary, status = executor.execute(sim=True, poll_interval_s=period_ms / 1000,
                                                operator=f"poll-benchmark-{load}")
        if status != "completed" or any(v != "verified_off" for v in summary["shutdown"].values()):
            raise RuntimeError(f"폴링 비교 회차 또는 종료 확인 실패 ({rid})")
        results.append({"run_id": rid, **poll_report(store.get_timeline(rid))})
    return results
