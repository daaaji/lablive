"""실행 단위 물리 장비 식별과 중복 점유 검사."""
from __future__ import annotations

import hashlib
import re
from typing import Any


class MappingError(RuntimeError):
    def __init__(self, message: str, *aliases: str):
        self.aliases = aliases
        super().__init__(f"{', '.join(aliases)}: {message}")


def address_key(address: str) -> str:
    value = address.strip().upper()
    if re.fullmatch(r"GPIB\d+", value):
        return f"GPIB0::{int(value[4:])}::INSTR"
    gpib = re.fullmatch(r"GPIB(\d*)::(\d+)(?:::(\d+))?(?:::INSTR)?", value)
    if gpib:
        board, primary, secondary = gpib.groups()
        suffix = f"::{int(secondary)}" if secondary is not None else ""
        return f"GPIB{int(board or 0)}::{int(primary)}{suffix}::INSTR"
    serial = re.fullmatch(r"(?:COM|ASRL)(\d+)(?:::INSTR)?", value)
    return f"COM{int(serial[1])}" if serial else value


def manual_ids(entries: dict[str, Any]) -> dict[tuple[str, str], str]:
    ids = {}
    for alias, entry in entries.items():
        if not isinstance(entry, dict) or not entry.get("physical_id"):
            continue
        key = (str(entry.get("driver")), address_key(str(entry.get("address"))))
        value = str(entry["physical_id"]).strip().upper()
        if value:
            if key in ids and ids[key] != value:
                raise MappingError("같은 주소에 서로 다른 물리 장비 ID가 지정됐습니다.", alias)
            ids[key] = value
    return ids


def identity_keys(dev, manual: str, sim: bool, alias: str, *, idn: str | None = None) -> list[str]:
    """수동 ID를 추가해도 장비가 보고한 일련번호의 중복 검사를 유지한다."""
    name = dev.spec.name
    keys = []
    # 3532 응답의 세 번째 필드 '50'은 모델 구분자다. 임의의 IDN 형식을
    # 일련번호로 해석하지 않고 지원하는 모델에서만 세 번째 필드를 사용한다.
    models = {
        "keithley2400": r"(?:MODEL\s*)?2400",
        "agilent81110a": r"(?:HP\s*)?81110A",
        "agilent_dso6104a": r"(?:DSO)?6104A",
    }
    if name in models:
        fields = [part.strip().upper() for part in (dev.idn() if idn is None else idn).split(",", 3)]
        if len(fields) < 2 or not re.fullmatch(models[name], fields[1]):
            raise MappingError(f"{dev.address} 응답이 {name} 모델과 일치하지 않습니다.", alias)
        serial = fields[2] if len(fields) == 4 else ""
        missing = {"NONE", "NA", "UNKNOWN", "NULL", "SIMULATOR", "SIMPULSE01", "SIMSCOPE01"}
        if serial not in missing and re.fullmatch(r"[A-Z0-9][A-Z0-9_-]*", serial) and serial.strip("0-"):
            # Store a stable fingerprint instead of the instrument's serial number.
            digest = hashlib.sha256(f"{name}:{serial}".encode()).hexdigest()
            keys.append(f"serial:{name}:{digest}")
    if manual:
        keys.append(f"manual:{manual}")
    if not keys and sim:
        keys.append(f"sim:{address_key(dev.address)}")
    if not keys:
        raise MappingError(
            f"{dev.address} 일련번호 미확인. 실제 장비를 확인하고 bench.yaml에 physical_id를 지정하세요.",
            alias,
        )
    return keys
