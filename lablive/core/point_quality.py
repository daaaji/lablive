"""Point-level quality evidence for simulated photoadmittance sweeps."""
import math


def quality_fields(*, admittance, range_s, current, limit_a, temp_c, setpoint_c, tolerance_c):
    if not all(math.isfinite(x) for x in (admittance, range_s, current, limit_a,
                                          temp_c, setpoint_c, tolerance_c)):
        raise ValueError("품질 판정에 유한한 측정값과 기준이 필요합니다.")
    # Compare with the endpoints directly so that e.g. 30.1 is inside 30 ± 0.1.
    overload = abs(admittance) > range_s
    trip = abs(current) >= limit_a
    drift = not setpoint_c - tolerance_c <= temp_c <= setpoint_c + tolerance_c
    flags = [name for name, active in (("OVERLOAD", overload), ("COMPLIANCE", trip),
                                       ("TEMP_DEVIATION", drift)) if active]
    return {"range_S": range_s, "limit_A": limit_a, "tolerance_c": tolerance_c,
            "overload": int(overload), "trip": int(trip), "temp_deviation": int(drift),
            "quality_flags": "|".join(flags) or "OK"}


def simulate_point(sample, params, frequency, repeat):
    """Parallel RC test signal. Keep the unconstrained values even at a limit."""
    if not sample["out_on"]:
        raise RuntimeError("모의 온도 제어 Hold가 꺼져 있습니다.")
    temp, target = sample["temp_c"], sample["setpoint_c"]
    light, bias = params["light"], params["bias_v"]
    conductance = 1e-5 * (1 + light) * (1 + 0.1 * math.tanh((temp - 25) / 10))
    capacitance = 1e-9 * (1 + 0.1 * light) / (1 + 0.1 * abs(bias))
    susceptance = math.tau * frequency * capacitance
    magnitude = math.hypot(conductance, susceptance)
    current = bias * conductance
    quality = quality_fields(admittance=magnitude, range_s=params["range_s"],
                             current=current, limit_a=params["limit_a"], temp_c=temp,
                             setpoint_c=target, tolerance_c=params["tolerance_c"])
    return {**sample, "light": light, "bias_V": bias, "freq_Hz": frequency, "repeat": repeat,
            "G": conductance, "B": susceptance, "Y": magnitude, "raw_I_A": current, **quality}
