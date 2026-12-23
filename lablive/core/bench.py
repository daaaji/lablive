"""벤치 구성(bench.yaml) 및 자동(*IDN?)/수동 장비 바인딩."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

import yaml

from .bus import BusManager
from .driver import BaseDriver, DriverRegistry

SIM_DEVICES = [
    {
        "alias": "smu",
        "driver": "keithley2400",
        "address": "GPIB0::24::INSTR",
        "transport": "gpib",
        "idn": "KEITHLEY INSTRUMENTS INC.,MODEL 2400,SIMULATOR,C34",
    },
    {
        "alias": "detector",
        "driver": "newport1936",
        "address": "SIM-PM",
        "transport": "rs232",
        "idn": "NEWPORT 1936-R v1.2.4 (SIMULATOR)",
    },
    {
        "alias": "pulser",
        "driver": "agilent81110a",
        "address": "GPIB0::10::INSTR",
        "transport": "gpib",
        "idn": "HEWLETT-PACKARD,HP81110A,SIMPULSE01,REV 01.11.00",
    },
    {
        "alias": "scope",
        "driver": "agilent_dso6104a",
        "address": "USB0::0x0957::0x1754::SIMSCOPE01::INSTR",
        "transport": "usb",
        "idn": "AGILENT TECHNOLOGIES,DSO6104A,SIMSCOPE01,06.16.0001",
    },
    {
        "alias": "lcr",
        "driver": "hioki3532",
        "address": "GPIB0::1::INSTR",
        "transport": "gpib",
        "idn": "HIOKI,3532,50,V01.01",
    },
]


def load_bench(path: str | os.PathLike[str]) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        return {"mode": "auto", "devices": {}}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        return {"mode": "auto", "devices": {}}
    data.setdefault("mode", "auto")
    data.setdefault("devices", {})
    return data


def save_bench(path: str | os.PathLike[str], data: dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".yaml.tmp")
    tmp.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    os.replace(tmp, p)


def _scan_visa(
    registry: DriverRegistry,
    timeout_ms: int = 1500,
    warn: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """GPIB 및 USBTMC 리소스를 읽기 전용(*IDN?)으로 탐색."""
    out: list[dict[str, Any]] = []
    try:
        from ..gpibdev import _open_rm
    except Exception as e:  # noqa: BLE001
        if warn:
            warn(f"[경고] GPIB/USB(VISA) 스캔 건너뜀: {e}")
        return out
    try:
        rm = _open_rm()
    except Exception as e:  # noqa: BLE001
        if warn:
            warn(f"[경고] GPIB/USB(VISA) 스캔 건너뜀: {e}")
        return out
    try:
        for pattern in ("GPIB?*::INSTR", "USB?*::INSTR"):
            try:
                resources = list(rm.list_resources(pattern))
            except Exception:  # noqa: BLE001
                continue
            for res in sorted(resources):
                hit: dict[str, Any] = {
                    "address": res,
                    "transport": "usb" if res.upper().startswith("USB") else "gpib",
                    "idn": "",
                    "driver": None,
                    "roles": [],
                }
                inst = None
                try:
                    inst = rm.open_resource(res)
                    inst.timeout = timeout_ms
                    inst.write_termination = "\n"
                    inst.read_termination = None
                    try:
                        inst.clear()
                    except Exception:  # noqa: BLE001
                        pass
                    idn = inst.query("*IDN?").strip()
                    hit["idn"] = idn
                    spec = registry.match_idn(idn)
                    if spec:
                        hit["driver"] = spec.name
                        hit["roles"] = list(spec.roles)
                except Exception as e:  # noqa: BLE001
                    hit["idn"] = f"(응답 없음: {e})"
                finally:
                    if inst is not None:
                        try:
                            inst.close()
                        except Exception:  # noqa: BLE001
                            pass
                out.append(hit)
    finally:
        try:
            rm.close()
        except Exception:  # noqa: BLE001
            pass
    return out


def _scan_serial(registry: DriverRegistry, skip_addresses: set[str] | None = None) -> list[dict[str, Any]]:
    """COM 포트를 읽기 전용(*IDN?)으로 탐색 (등록된 serial 드라이버의 baud 기준)."""
    out: list[dict[str, Any]] = []
    try:
        from ..newport1936 import echo_off
        from ..serialdev import kick, scan_instruments
    except Exception:  # noqa: BLE001
        return out
    probes = []
    seen_bauds: set[tuple[str, int]] = set()
    for spec in registry.list():
        if "rs232" in spec.transports and spec.match_idn:
            baud = int(spec.defaults.get("baud", 9600))
            key = spec.match_idn[0].upper()
            if (spec.name, baud) in seen_bauds:
                continue
            seen_bauds.add((spec.name, baud))
            prep = echo_off if "NEWPORT" in key else kick
            probes.append((spec.name, baud, key, prep))
    if not probes:
        return out
    try:
        res = scan_instruments(probes, roles={"newport1936": "pm", "keithley2400": "k"})
    except Exception:  # noqa: BLE001
        return out
    skip = {s.upper() for s in (skip_addresses or set())}
    for r in res:
        if r["port"].upper() in skip:
            continue
        spec = registry.get(r["kind"]) if r["kind"] else None
        out.append(
            {
                "address": r["port"],
                "transport": "rs232",
                "desc": r.get("desc", ""),
                "idn": r.get("idn", ""),
                "driver": spec.name if spec else None,
                "roles": list(spec.roles) if spec else [],
            }
        )
    return out


def scan_all_buses(
    registry: DriverRegistry,
    sim: bool = False,
    warn: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """전체 물리 버스(GPIB, USBTMC, RS-232)를 읽기 전용으로 스캔한다."""
    if sim:
        out = []
        for item in SIM_DEVICES:
            spec = registry.match_idn(item["idn"])
            out.append(
                {
                    "address": item["address"],
                    "transport": item["transport"],
                    "desc": "SIMULATOR",
                    "idn": item["idn"],
                    "driver": spec.name if spec else item["driver"],
                    "roles": list(spec.roles) if spec else [],
                }
            )
        return out
    results = _scan_visa(registry, warn=warn)
    results += _scan_serial(registry)
    return results


def _parse_binding(val: str) -> tuple[str | None, str]:
    """'driver@address' 또는 'address' 형식 파싱."""
    if "@" in val:
        drv, addr = val.split("@", 1)
        return drv.strip() or None, addr.strip()
    return None, val.strip()


def resolve_devices(
    required_roles: dict[str, str],
    registry: DriverRegistry,
    bus_manager: BusManager,
    bench_path: str | os.PathLike[str],
    optional_roles: dict[str, str] | None = None,
    mode: str = "auto",
    bindings: dict[str, str] | None = None,
    sim: bool = False,
) -> dict[str, BaseDriver]:
    """역할 요구사항을 실제 드라이버 인스턴스로 바인딩해 연다.

    우선순위:
      1) CLI 명시 바인딩(bindings: alias -> 'addr' 또는 'driver@addr')
      2) bench.yaml에 등록된 alias 또는 role 매칭 항목
      3) mode=='auto'일 때 전체 버스 *IDN? 자동 탐색 결과
    """
    bench = load_bench(bench_path)
    bench_devs = bench.get("devices") or {}
    bindings = bindings or {}
    all_roles = dict(required_roles)
    if optional_roles:
        all_roles.update(optional_roles)

    scan_cache: list[dict[str, Any]] | None = None

    def _get_scan() -> list[dict[str, Any]]:
        nonlocal scan_cache
        if scan_cache is None:
            scan_cache = scan_all_buses(registry, sim=sim)
        return scan_cache

    resolved_specs: dict[str, tuple[str, str]] = {}
    used_addresses: set[str] = set()

    for alias, role in all_roles.items():
        is_req = alias in required_roles
        found: tuple[str, str] | None = None

        # 1) 명시적 바인딩
        if alias in bindings:
            drv_name, addr = _parse_binding(bindings[alias])
            if drv_name is None:
                cands = registry.by_role(role)
                if not cands:
                    raise RuntimeError(f"역할 '{role}'에 해당하는 드라이버가 없음")
                drv_name = cands[0].name
            found = (drv_name, addr)

        # 2) bench.yaml (alias 일치 우선, 그 다음 role 일치)
        if found is None and alias in bench_devs and isinstance(bench_devs[alias], dict):
            entry = bench_devs[alias]
            if entry.get("driver") and entry.get("address"):
                found = (str(entry["driver"]), str(entry["address"]))
        if found is None:
            for b_entry in bench_devs.values():
                if not isinstance(b_entry, dict):
                    continue
                drv_name = b_entry.get("driver")
                addr = b_entry.get("address")
                if not drv_name or not addr or addr in used_addresses:
                    continue
                try:
                    spec = registry.get(str(drv_name))
                except KeyError:
                    continue
                if role in spec.roles:
                    found = (spec.name, str(addr))
                    break

        # 3) 자동 모드 스캔
        if found is None and mode == "auto":
            for hit in _get_scan():
                if hit["address"] in used_addresses:
                    continue
                if hit.get("driver") and role in (hit.get("roles") or []):
                    found = (str(hit["driver"]), str(hit["address"]))
                    break

        if found is None:
            if is_req:
                raise RuntimeError(
                    f"필수 장비 '{alias}' (역할: {role})를 찾지 못함 "
                    f"(mode={mode}). 'lablive bench scan' 또는 --bind {alias}=<driver>@<addr> 확인"
                )
            continue
        resolved_specs[alias] = found
        used_addresses.add(found[1])

    opened: dict[str, BaseDriver] = {}
    try:
        for alias, (drv_name, addr) in resolved_specs.items():
            opened[alias] = registry.open_driver(
                drv_name, addr, bus_manager, sim=sim, device_id=f"{alias}:{drv_name}@{addr}"
            )
    except Exception:
        for d in opened.values():
            try:
                d.close()
            except Exception:  # noqa: BLE001
                pass
        raise
    return opened
