"""Built-in workflow factories and user preset files."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable

from .flow_graph import FlowGraph, FlowGroup, FlowNode, PortSpec


def default_cf_flow() -> FlowGraph:
    """기본 프리셋: Hioki 3532-50 C-f 스윕 → 복소 임피던스 연산기 → 2D 플롯 + Numeric + Origin Sink."""
    g = FlowGraph("Hioki 3532-50 C-f Studio")
    g.add_node(
        FlowNode(
            id="src_cf",
            kind="source",
            title="Hioki 3532-50 (cf_sweep)",
            x=40,
            y=160,
            config={
                "recipe": "cf_sweep",
                "topic": "cf",
                "params": {
                    "f_start": 100.0,
                    "f_stop": 1e6,
                    "points": 30,
                    "log_scale": True,
                    "step_hz": 0.0,
                    "freq_segments": "",
                    "level_mode": "V",
                    "level_v": 0.5,
                    "level_i": 0.01,
                    "speed": "NORMAL",
                    "items": "Z,PHASE,CP,D,RS,X",
                },
            },
            outputs=["record", "freq_Hz", "Z", "phase_deg", "Cp", "D", "Rs", "X"],
        )
    )
    g.add_node(
        FlowNode(
            id="math_z",
            kind="math",
            title="Impedance 연산기",
            x=320,
            y=160,
            config={
                "expr": "ReZ = Z * cos(radians(phase_deg))\nImZ = -Z * sin(radians(phase_deg))",
                "out_name": "ReZ",
                "window": 1,
            },
            inputs=["in"],
            outputs=["record", "ReZ", "ImZ"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_z",
            kind="plot",
            title="2D Plot: |Z| vs f",
            x=610,
            y=40,
            config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Z", "log_x": True, "log_y": True},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_cp",
            kind="plot",
            title="2D Plot: Cp vs f",
            x=610,
            y=190,
            config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Cp", "log_x": True, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="num_live",
            kind="plot",
            title="Numeric 현재값",
            x=610,
            y=340,
            config={"mode": "numeric", "x_key": "freq_Hz", "y_key": "Z"},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=610,
            y=460,
            inputs=["in"],
        )
    )
    g.add_edge("src_cf", "record", "math_z", "in")
    g.add_edge("math_z", "record", "plot_z", "in")
    g.add_edge("math_z", "record", "plot_cp", "in")
    g.add_edge("math_z", "record", "num_live", "in")
    g.add_edge("math_z", "record", "sink_origin", "in")
    return g


def default_iv_flow() -> FlowGraph:
    """기본 프리셋: SMU I-V 스윕 → 전력 연산기 → 2D 플롯 + Origin Sink."""
    g = FlowGraph("SMU I-V Studio")
    g.add_node(
        FlowNode(
            id="src_iv",
            kind="source",
            title="SMU I-V (smu_iv)",
            x=40,
            y=150,
            config={
                "recipe": "smu_iv",
                "topic": "iv",
                "params": {"i_start": 1e-4, "i_stop": 0.02, "points": 12, "compliance_v": 12.0, "dwell_s": 0.05},
            },
            outputs=["record", "set_I_A", "meas_V", "meas_I_A", "I_pd_A"],
            output_specs={
                "set_I_A": PortSpec("number", "A", description="설정 전류"),
                "meas_V": PortSpec("number", "V", description="측정 전압"),
                "meas_I_A": PortSpec("number", "A", description="측정 전류"),
                "I_pd_A": PortSpec("number", "A", description="광전류"),
            },
        )
    )
    g.add_node(
        FlowNode(
            id="math_p",
            kind="math",
            title="전력 연산기 (P=V·I)",
            x=320,
            y=150,
            config={"expr": "P_W = meas_V * meas_I_A", "out_name": "P_W", "window": 1},
            inputs=["in"],
            outputs=["record", "P_W"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_iv",
            kind="plot",
            title="2D Plot: V vs I",
            x=610,
            y=60,
            config={"mode": "2d", "x_key": "set_I_A", "y_key": "meas_V", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_p",
            kind="plot",
            title="2D Plot: P_W vs I",
            x=610,
            y=220,
            config={"mode": "2d", "x_key": "set_I_A", "y_key": "P_W", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=610,
            y=370,
            inputs=["in"],
        )
    )
    g.add_edge("src_iv", "record", "math_p", "in")
    g.add_edge("math_p", "record", "plot_iv", "in")
    g.add_edge("math_p", "record", "plot_p", "in")
    g.add_edge("math_p", "record", "sink_origin", "in")
    return g


def preset_bias_cf_flow() -> FlowGraph:
    """프리셋: 2400 DC Bias (9268 Hold) → 안정화 대기 → 3532-50 C-f Sweep."""
    g = FlowGraph("2400 DC Bias (9268) + 3532-50 C-f")
    g.add_group(
        FlowGroup(
            id="grp_bias_cf",
            title="Bias + C-f 측정",
            x=20,
            y=20,
            w=290,
            h=540,
            order=1,
            repeat=1,
            settle_s=0.0,
        )
    )
    g.add_node(
        FlowNode(
            id="inst_2400",
            kind="instrument",
            title="Keithley 2400",
            x=50,
            y=60,
            step_order=1,
            group_id="grp_bias_cf",
            config={
                "driver": "keithley2400",
                "mode": "dc_bias_hold",
                "params": {"voltage_v": 2.0, "ilim_a": 0.005, "settle_s": 0.5},
            },
            outputs=["record", "set_V", "meas_V", "meas_I_A", "trip"],
        )
    )
    g.add_node(
        FlowNode(
            id="ctrl_wait",
            kind="control",
            title="안정화 대기",
            x=50,
            y=240,
            step_order=2,
            group_id="grp_bias_cf",
            config={
                "driver": "control",
                "mode": "wait_delay",
                "params": {"seconds": 1.0, "label": "Bias 안정화"},
            },
            outputs=["record", "waited_s"],
        )
    )
    g.add_node(
        FlowNode(
            id="inst_3532",
            kind="instrument",
            title="Hioki 3532-50",
            x=50,
            y=370,
            step_order=3,
            group_id="grp_bias_cf",
            config={
                "driver": "hioki3532",
                "mode": "cf_sweep",
                "params": {
                    "f_start": 100.0,
                    "f_stop": 1e6,
                    "points": 25,
                    "log_scale": True,
                    "step_hz": 0.0,
                    "freq_segments": "",
                    "level_mode": "V",
                    "level_v": 0.5,
                    "level_i": 0.01,
                    "speed": "NORMAL",
                    "items": "Z,PHASE,CP,D,RS,X",
                    "settle_s": 0.05,
                },
            },
            outputs=["record", "freq_Hz", "Z", "phase_deg", "Cp", "D", "Rs", "X"],
        )
    )
    g.add_node(
        FlowNode(
            id="math_z",
            kind="math",
            title="Impedance 연산기",
            x=370,
            y=260,
            config={
                "expr": "ReZ = Z * cos(radians(phase_deg))\nImZ = -Z * sin(radians(phase_deg))",
                "out_name": "ReZ",
                "window": 1,
            },
            inputs=["in"],
            outputs=["record", "ReZ", "ImZ"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_z",
            kind="plot",
            title="2D Plot: |Z| vs f",
            x=660,
            y=40,
            config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Z", "log_x": True, "log_y": True},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_cp",
            kind="plot",
            title="2D Plot: Cp vs f",
            x=660,
            y=190,
            config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Cp", "log_x": True, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="num_live",
            kind="plot",
            title="Numeric 현재값",
            x=660,
            y=340,
            config={"mode": "numeric", "x_key": "freq_Hz", "y_key": "Cp"},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=660,
            y=460,
            inputs=["in"],
        )
    )
    g.add_edge("inst_3532", "record", "math_z", "in")
    g.add_edge("math_z", "record", "plot_z", "in")
    g.add_edge("math_z", "record", "plot_cp", "in")
    g.add_edge("math_z", "record", "num_live", "in")
    g.add_edge("math_z", "record", "sink_origin", "in")
    return g


def preset_segment_sweep_flow() -> FlowGraph:
    """프리셋: Keithley 2400 Voltage Segment Sweep (히스테리시스)."""
    g = FlowGraph("2400 Voltage Segment Sweep")
    g.add_node(
        FlowNode(
            id="inst_2400_seg",
            kind="instrument",
            title="Keithley 2400",
            x=40,
            y=140,
            step_order=1,
            config={
                "driver": "keithley2400",
                "mode": "voltage_segment_sweep",
                "params": {
                    "segments": "0->2:0.5, 2->-2:0.5, -2->0:0.5",
                    "ilim_a": 0.01,
                    "dwell_s": 0.05,
                    "nplc": 1.0,
                    "stop_on_trip": False,
                },
            },
            outputs=["record", "step", "seg_idx", "set_V", "meas_V", "meas_I_A", "trip"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_iv",
            kind="plot",
            title="2D Plot: I vs V",
            x=380,
            y=60,
            config={"mode": "2d", "x_key": "set_V", "y_key": "meas_I_A", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_seg",
            kind="plot",
            title="2D Plot: V vs Step",
            x=380,
            y=220,
            config={"mode": "2d", "x_key": "step", "y_key": "set_V", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=380,
            y=370,
            inputs=["in"],
        )
    )
    g.add_edge("inst_2400_seg", "record", "plot_iv", "in")
    g.add_edge("inst_2400_seg", "record", "plot_seg", "in")
    g.add_edge("inst_2400_seg", "record", "sink_origin", "in")
    return g


def preset_cf_instrument_flow() -> FlowGraph:
    """프리셋: Hioki 3532-50 단독 C-f Sweep (장비 중심)."""
    g = FlowGraph("3532-50 C-f Sweep")
    g.add_node(
        FlowNode(
            id="inst_3532",
            kind="instrument",
            title="Hioki 3532-50",
            x=40,
            y=150,
            step_order=1,
            config={
                "driver": "hioki3532",
                "mode": "cf_sweep",
                "params": {
                    "f_start": 100.0,
                    "f_stop": 1e6,
                    "points": 30,
                    "log_scale": True,
                    "level_v": 0.5,
                    "speed": "NORMAL",
                    "items": "Z,PHASE,CP,D,RS,X",
                    "settle_s": 0.05,
                },
            },
            outputs=["record", "freq_Hz", "Z", "phase_deg", "Cp", "D", "Rs", "X"],
        )
    )
    g.add_node(
        FlowNode(
            id="math_z",
            kind="math",
            title="Impedance 연산기",
            x=340,
            y=150,
            config={
                "expr": "ReZ = Z * cos(radians(phase_deg))\nImZ = -Z * sin(radians(phase_deg))",
                "out_name": "ReZ",
                "window": 1,
            },
            inputs=["in"],
            outputs=["record", "ReZ", "ImZ"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_z",
            kind="plot",
            title="2D Plot: |Z| vs f",
            x=640,
            y=40,
            config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Z", "log_x": True, "log_y": True},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_cp",
            kind="plot",
            title="2D Plot: Cp vs f",
            x=640,
            y=190,
            config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Cp", "log_x": True, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="num_live",
            kind="plot",
            title="Numeric 현재값",
            x=640,
            y=340,
            config={"mode": "numeric", "x_key": "freq_Hz", "y_key": "Z"},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=640,
            y=460,
            inputs=["in"],
        )
    )
    g.add_edge("inst_3532", "record", "math_z", "in")
    g.add_edge("math_z", "record", "plot_z", "in")
    g.add_edge("math_z", "record", "plot_cp", "in")
    g.add_edge("math_z", "record", "num_live", "in")
    g.add_edge("math_z", "record", "sink_origin", "in")
    return g


def preset_iv_instrument_flow() -> FlowGraph:
    """프리셋: Keithley 2400 I-V Sweep + 전력 연산 (장비 중심)."""
    g = FlowGraph("SMU I-V + 전력 연산")
    g.add_node(
        FlowNode(
            id="inst_2400_iv",
            kind="instrument",
            title="Keithley 2400",
            x=40,
            y=150,
            step_order=1,
            config={
                "driver": "keithley2400",
                "mode": "iv_sweep",
                "params": {"i_start": 1e-4, "i_stop": 0.02, "points": 12, "compliance_v": 12.0, "dwell_s": 0.05},
            },
            outputs=["record", "set_I_A", "meas_V", "meas_I_A", "trip"],
        )
    )
    g.add_node(
        FlowNode(
            id="math_p",
            kind="math",
            title="전력 연산기 (P=V·I)",
            x=340,
            y=150,
            config={"expr": "P_W = meas_V * meas_I_A", "out_name": "P_W", "window": 1},
            inputs=["in"],
            outputs=["record", "P_W"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_iv",
            kind="plot",
            title="2D Plot: V vs I",
            x=640,
            y=60,
            config={"mode": "2d", "x_key": "set_I_A", "y_key": "meas_V", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="plot_p",
            kind="plot",
            title="2D Plot: P_W vs I",
            x=640,
            y=220,
            config={"mode": "2d", "x_key": "set_I_A", "y_key": "P_W", "log_x": False, "log_y": False},
            inputs=["in"],
        )
    )
    g.add_node(
        FlowNode(
            id="sink_origin",
            kind="sink",
            title="Origin 내보내기 버퍼",
            x=640,
            y=370,
            inputs=["in"],
        )
    )
    g.add_edge("inst_2400_iv", "record", "math_p", "in")
    g.add_edge("math_p", "record", "plot_iv", "in")
    g.add_edge("math_p", "record", "plot_p", "in")
    g.add_edge("math_p", "record", "sink_origin", "in")
    return g


def preset_spectral_responsivity_flow() -> FlowGraph:
    """One dark reading, followed by a synchronized scan at integer wavelengths."""
    g = FlowGraph("광 파장/f 의존 응답도 (Chromex + 2400 + 1936-R)")
    g.add_group(FlowGroup("baseline", "차광 상태에서 시작", 20, 20, 600, 280))
    g.add_group(FlowGroup("scan", "파장별 측정 (nm)", 20, 320, 1340, 800, order=2,
                          loop_mode="for", for_var="wavelength_nm", for_values="400->800:20"))
    g.add_group(FlowGroup("valid", "광파워 양수 · Trip 없음", 50, 655, 350, 430, order=5,
                          parent_group_id="scan", loop_mode="if",
                          while_expr="inst_1936_pm.power_W > 0 and inst_2400_bias.trip == 0 and smu.trip == 0"))

    def instrument(key, title, x, group, order, driver, mode, params, outputs):
        return g.add_node(FlowNode(key, "instrument", title, x, 80 if group == "baseline" else 380,
                                   group_id=group, step_order=order, outputs=["record", *outputs],
                                   config={"driver": driver, "mode": mode, "params": params}))

    def wait(key, title, x, y, group, seconds):
        g.add_node(FlowNode(key, "control", title, x, y, group_id=group, step_order=2,
                            outputs=["waited_s"], config={"driver": "control", "mode": "wait_delay",
                            "params": {"seconds": seconds, "label": title}}))

    instrument("inst_2400_bias", "암전류 · DC Bias Hold", 45, "baseline", 1, "keithley2400",
               "dc_bias_hold", {"voltage_v": 0.0, "ilim_a": 0.01, "settle_s": 0.1},
               ["set_V", "meas_V", "meas_I_A", "trip"])
    wait("uncover", "암전류 측정 후 차광 해제", 335, 80, "baseline", 5.0)
    instrument("inst_chromex_wl", "Chromex 250is", 45, "scan", 1, "chromex250is",
               "monochromator_hold", {"wavelength_nm": 400.0, "grating": 0,
               "entrance_slit_um": -1, "exit_slit_um": -1},
               ["wavelength_nm", "photon_freq_THz", "photon_energy_eV", "grating",
                "entrance_slit_um", "exit_slit_um"])
    wait("settle", "파장 안정화", 345, 380, "scan", 0.1)
    pm = instrument("inst_1936_pm", "Newport 1936-R", 645, "scan", 3, "newport1936",
                    "continuous_read", {"units": "W", "samples": 1, "interval_s": 0.0},
                    ["t_s", "reading", "power_W", "I_pd_A", "lambda_nm", "range_idx"])
    pm.config["param_bindings"] = {"lambda_nm": {"expr": "inst_chromex_wl.wavelength_nm", "min": 1}}
    instrument("smu", "2400 전압·전류 판독", 945, "scan", 4, "keithley2400",
               "read_bias", {}, ["meas_V", "meas_I_A", "trip"])

    expr = """wavelength_nm = inst_chromex_wl.wavelength_nm
photon_freq_THz = inst_chromex_wl.photon_freq_THz
photon_energy_eV = inst_chromex_wl.photon_energy_eV
grating = inst_chromex_wl.grating
power_W = inst_1936_pm.power_W
meas_V = smu.meas_V
meas_I_A = smu.meas_I_A
dark_i_a = inst_2400_bias.meas_I_A
photocurrent_A = meas_I_A - dark_i_a
responsivity_A_W = photocurrent_A / power_W
eqe_pct = responsivity_A_W * photon_energy_eV * 100"""
    units = {"wavelength_nm": "nm", "photon_freq_THz": "THz", "photon_energy_eV": "eV",
             "grating": "", "power_W": "W", "meas_V": "V", "meas_I_A": "A", "dark_i_a": "A",
             "photocurrent_A": "A", "responsivity_A_W": "A/W", "eqe_pct": "%"}
    g.add_node(FlowNode("math_resp", "math", "암전류 보정 · 응답도 · EQE", 75, 715, group_id="valid",
                        config={"expr": expr, "out_name": "responsivity_A_W", "window": 1},
                        outputs=["record", *units],
                        output_specs={k: PortSpec("number", unit) for k, unit in units.items()}))
    for key, title, field, x in [("plot_f", "응답도 (A/W)", "responsivity_A_W", 435),
                                 ("plot_eqe", "EQE (%)", "eqe_pct", 750)]:
        g.add_node(FlowNode(key, "plot", title, x, 660, group_id="scan", inputs=["in"],
                            config={"mode": "2d", "x_key": "wavelength_nm", "y_key": field}))
        g.add_edge("math_resp", "record", key, "in")
    g.add_node(FlowNode("sink_origin", "sink", "Origin 내보내기 버퍼", 1080, 660,
                        group_id="scan", inputs=["in"]))
    g.add_edge("math_resp", "record", "sink_origin", "in")
    return g


def offline_iv_flow() -> FlowGraph:
    """An unbound design. Mode names identify required operations, not a driver."""
    graph = FlowGraph("예비 I-V → 전압 분석 → Sweep")
    graph.add_group(FlowGroup("measure", "측정", x=20, y=20, w=880, h=400))
    graph.add_node(FlowNode(
        "iv", "instrument", "예비 I-V", 45, 80, group_id="measure",
        config={"required_role": "source_meter", "mode": "iv_sweep",
                "params": {"i_start": 0.0001, "i_stop": 0.001, "points": 4,
                           "compliance_v": 5.0, "dwell_s": 0.05}},
        outputs=["record", "meas_V", "meas_I_A"],
        output_specs={"meas_V": PortSpec("number", "V", quantity="voltage", value_kind="measurement"),
                      "meas_I_A": PortSpec("number", "A", quantity="current", value_kind="measurement")},
    ))
    graph.add_node(FlowNode(
        "analysis", "math", "측정 전압 절댓값", 340, 80, group_id="measure",
        config={"expr": "abs_V = abs(meas_V)"}, inputs=["in"], outputs=["record", "abs_V"],
        input_specs={"in": PortSpec("number", "V", True)}, output_specs={"abs_V": PortSpec("number", "V")},
    ))
    graph.add_node(FlowNode(
        "sweep", "instrument", "전압 Sweep", 630, 80, step_order=2, group_id="measure",
        config={"required_role": "source_meter", "mode": "voltage_segment_sweep", "depends_on": "analysis",
                "params": {"segments": "0->1:0.25", "ilim_a": 0.001, "dwell_s": 0.05}},
        outputs=["record", "meas_I_A"],
        output_specs={"meas_I_A": PortSpec("number", "A", quantity="current", value_kind="measurement")},
    ))
    graph.add_edge("iv", "meas_V", "analysis", "in")
    return graph


def preset_temperature_flow() -> FlowGraph:
    """Use one For variable for the controller and the stability target."""
    graph = FlowGraph("모의 온도 제어 및 안정화")
    graph.add_group(FlowGroup("cycle", "목표 온도 (°C)", 20, 20, 940, 430,
                              loop_mode="for", for_var="target", for_values="30,27"))
    specs = {
        "temp_c": PortSpec("number", "°C", quantity="temperature", value_kind="measurement"),
        "setpoint_c": PortSpec("number", "°C", quantity="temperature", value_kind="setpoint"),
        "stage_elapsed_s": PortSpec("number", "s"),
        "out_on": PortSpec("number"),
        "software_command_utc": PortSpec("string"),
    }
    for nid, title, x, step, mode, params in (
        ("stage", "온도 제어", 45, 1, "temperature_hold", {"target": 30.0, "tau_s": 0.25}),
        ("read", "안정화 후 온도", 665, 3, "temperature_read", {}),
    ):
        graph.add_node(FlowNode(nid, "instrument", title, x, 85, group_id="cycle", step_order=step,
                                config={"driver": "sim_temperature", "mode": mode, "params": params},
                                outputs=["record", *specs], output_specs=dict(specs)))
    graph.add_node(FlowNode("stable", "control", "온도 안정화 대기", 355, 85,
                            group_id="cycle", step_order=2, outputs=["value", "stable_s", "waited_s"],
                            config={"driver": "control", "mode": "wait_until", "params": {
                                "source_id": "stage", "field": "temp_c", "target": 30.0,
                                "tolerance": 0.1, "stable_s": 0.4, "timeout_s": 6.0, "max_gap_s": 1.0}}))
    graph.add_node(FlowNode("trend", "plot", "온도 추이 (°C)", 45, 505, inputs=["in"],
                            config={"mode": "2d", "x_key": "elapsed_s", "y_key": "temp_c"}))
    graph.add_node(FlowNode("result", "sink", "안정화 후 판독값", 665, 505, inputs=["in"]))
    graph.add_edge("stage", "record", "trend", "in")
    graph.add_edge("read", "record", "result", "in")
    return graph


def preset_admittance_flow() -> FlowGraph:
    """Stabilize once per temperature, then sweep illumination, bias and frequency."""
    from .binding import mode_port
    from .modes import SimAdmittanceSweepMode

    graph = preset_temperature_flow()
    graph.name = "모의 광어드미턴스 복합 Sweep"
    graph.remove_node("read")
    graph.groups["cycle"].w = 1150
    graph.groups["cycle"].h = 800
    graph.add_group(FlowGroup("illumination", "상대 조명", 655, 75, 480, 715, order=3,
                              parent_group_id="cycle", loop_mode="for", for_var="light", for_values="0,1"))
    graph.add_group(FlowGroup("bias", "바이어스 (V)", 685, 130, 420, 630,
                              parent_group_id="illumination", loop_mode="for", for_var="bias_v",
                              for_values="0,-1"))
    mode = SimAdmittanceSweepMode()
    graph.add_node(FlowNode("sweep", "instrument", "광어드미턴스 Sweep", 725, 190,
                            group_id="bias", step_order=1, outputs=["record", *mode.outputs],
                            output_specs={k: mode_port(mode, k) for k in mode.outputs},
                            config={"driver": mode.driver, "mode": mode.name, "params": mode.resolve_params()}))
    graph.nodes["trend"].y = graph.nodes["result"].y = 870
    graph.nodes["result"].title = "포인트별 원시값과 품질"
    graph.add_edge("sweep", "record", "result", "in")
    return graph


_BUILTIN_PRESETS: dict[str, Callable[[], FlowGraph]] = {
    "오프라인 · 예비 I-V → 분석 → Sweep": offline_iv_flow,
    "모의 온도 제어 → 안정화 대기 → 판독 (SIM)": preset_temperature_flow,
    "모의 광어드미턴스 복합 Sweep (SIM)": preset_admittance_flow,
    "3532-50 C-f Sweep": preset_cf_instrument_flow,
    "2400 DC Bias (9268) + 3532-50 C-f": preset_bias_cf_flow,
    "2400 Voltage Segment Sweep": preset_segment_sweep_flow,
    "SMU I-V + 전력 연산": preset_iv_instrument_flow,
    "광 파장/f 의존 응답도 (Chromex + 2400 + 1936-R)": preset_spectral_responsivity_flow,
}


class PresetLibrary:
    """내장 + 사용자(<home>/presets/*.json) 전체 워크플로우 프리셋 라이브러리."""

    @staticmethod
    def list_presets(presets_dir: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
        out = [{"name": name, "builtin": True, "path": ""} for name in _BUILTIN_PRESETS]
        if presets_dir:
            p = Path(presets_dir)
            if p.is_dir():
                for fp in sorted(p.glob("*.json")):
                    out.append({"name": fp.stem, "builtin": False, "path": str(fp)})
        return out

    @staticmethod
    def load_preset(name: str, presets_dir: str | os.PathLike[str] | None = None) -> FlowGraph:
        if name in _BUILTIN_PRESETS:
            return _BUILTIN_PRESETS[name]()
        if presets_dir:
            fp = Path(presets_dir) / f"{name}.json"
            if fp.is_file():
                return FlowGraph.load_json(fp)
        raise KeyError(f"프리셋을 찾지 못함: {name}")

    @staticmethod
    def save_preset(name: str, graph: FlowGraph, presets_dir: str | os.PathLike[str]) -> Path:
        safe = re.sub(r'[<>:"/\\|?*]', "_", name.strip())
        if not safe:
            raise ValueError("프리셋 이름이 비어 있음")
        graph.name = name.strip()
        return graph.save_json(Path(presets_dir) / f"{safe}.json")
