"""Exact output readback shared by the platform and legacy LED tools."""

OUTPUTS = {"keithley2400": (":OUTP",), "agilent81110a": (":OUTP1", ":OUTP2")}

# These two models share the response vocabulary used by bench diagnostics.
_SCPI_STATES = {"0": "OFF", "+0": "OFF", "OFF": "OFF",
                "1": "ON", "+1": "ON", "ON": "ON"}
_REPLIES = {"keithley2400": _SCPI_STATES, "agilent81110a": _SCPI_STATES}


def output_state(driver: str, reply: object) -> str:
    if not isinstance(reply, str) or not reply.isascii():
        return "UNKNOWN"
    return _REPLIES.get(driver, {}).get(reply.strip(" \t\r\n").upper(), "UNKNOWN")


def output_is_on(driver: str, reply: object) -> bool:
    state = output_state(driver, reply)
    if state == "UNKNOWN":
        raise RuntimeError(f"{driver}: 출력 상태 미확인 ({reply!r})")
    return state == "ON"
