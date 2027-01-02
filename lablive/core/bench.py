"""벤치 구성(bench.yaml) 및 자동(*IDN?)/수동 장비 바인딩."""
from __future__ import annotations

import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, NamedTuple

import yaml

from .bus import BusCancelledError, BusManager, bus_key
from .driver import SWITCHABLE_OUTPUT_ROLES, BaseDriver, DriverRegistry, shutdown_devices_by_bus
from .identity import MappingError, address_key, identity_keys, manual_ids
from .reservations import DeviceLease, OccupiedError, endpoint_keys


class EstopRequest(NamedTuple):
    owned: set[str]
    shutdown: Callable[[], list[tuple[str, str, str]]]
    opening: tuple[tuple[threading.Event, str], ...] = ()


def emergency_shutdown(
    registry: DriverRegistry, sim: bool, request: EstopRequest | None,
    warn: Callable[[str], None] | None = None,
) -> list[tuple[str, str, str]]:
    """활성 장비 종료와 추가 장비 탐색을 병행하고 결과 보고 전에 합친다."""
    from concurrent.futures import ThreadPoolExecutor

    def stop_bus(devices: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
        bm = BusManager()
        stopped = []
        try:
            for name, addr in devices:
                try:
                    dev = registry.open_driver(name, addr, bm, sim=sim)
                    try:
                        _, _, _, status = shutdown_devices_by_bus([(addr, dev)], "estop", lambda _: None)[0]
                    finally:
                        dev.close()
                except Exception:
                    status = "failed"
                stopped.append((name, addr, status))
        finally:
            bm.close_all()
        return stopped

    seen = {address_key(addr) for addr in request.owned} if request else set()
    owned_buses = {bus_key(addr) for addr in seen}
    busy_buses: set[str] = set()
    results: list[tuple[str, str, str]] = []

    def discover(shared: bool) -> dict[str, list[tuple[str, str]]]:
        # Filter before opening resources: even an IDN probe can interrupt OFF.
        def eligible(addr: str) -> bool:
            normalized = address_key(addr)
            key = bus_key(normalized)
            return normalized not in seen and key not in busy_buses and (key in owned_buses) == shared

        groups: dict[str, list[tuple[str, str]]] = {}
        try:
            hits = scan_all_buses(registry, sim=sim, warn=warn, skip_addresses=seen.copy(), eligible=eligible)
            for hit in hits:
                name, addr = hit.get("driver"), hit.get("address")
                if not name or not addr or not eligible(addr):
                    continue
                roles = hit.get("roles") or []
                if not SWITCHABLE_OUTPUT_ROLES.intersection(roles) and "impedance_analyzer" not in roles:
                    if roles:
                        results.append((name, addr, "passive"))
                    continue
                seen.add(address_key(addr))
                groups.setdefault(bus_key(addr), []).append((name, addr))
        except Exception as exc:
            results.append(("장비 검색", "-", "failed"))
            if warn:
                warn(str(exc))
        return groups

    with ThreadPoolExecutor(thread_name_prefix="estop") as pool:
        active = pool.submit(request.shutdown) if request else None
        pending = [pool.submit(stop_bus, group) for group in discover(shared=False).values()]
        if active is not None and request is not None:
            try:
                stopped = active.result()
                if request.opening:
                    # Registration can finish after the first shutdown snapshot.
                    # Reuse its per-device cache before probing the shared board.
                    for ready, key in request.opening:
                        if not ready.wait(timeout=5.0):
                            busy_buses.add(key)
                            results.append(("연결 대기 시간 초과", key, "unverified"))
                    stopped = request.shutdown()
                results.extend(stopped)
            except Exception:
                results.append(("활성 장비", "-", "failed"))
                busy_buses.update(owned_buses)
            # A driver may still be opening when the active shutdown takes its snapshot.
            reported = {address_key(addr) for _, addr, _ in results}
            for addr in sorted(request.owned):
                if address_key(addr) not in reported:
                    results.append(("활성 장비", addr, "unverified"))
            if owned_buses - busy_buses:
                pending.extend(pool.submit(stop_bus, group) for group in discover(shared=True).values())
        for future in pending:
            results.extend(future.result())
    return results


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
    {
        "alias": "mono",
        "driver": "chromex250is",
        "address": "SIM-MONO",
        "transport": "rs232",
        "idn": "NEO,NEOCHROMEX250IS,FW1.021",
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
    skip_addresses: set[str] | None = None,
    eligible: Callable[[str], bool] | None = None,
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
            except Exception as exc:
                if warn:
                    warn(f"{pattern} 검색 실패: {exc}")
                continue
            for res in sorted(resources):
                if eligible is not None and not eligible(res):
                    continue
                if skip_addresses and res.strip().upper() in skip_addresses:
                    continue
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
                    if warn:
                        warn(f"{res} {hit['idn']}")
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


def _scan_serial(
    registry: DriverRegistry, skip_addresses: set[str] | None = None,
    eligible: Callable[[str], bool] | None = None,
    warn: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """COM 포트를 읽기 전용(*IDN?)으로 탐색 (등록된 serial 드라이버의 baud 기준)."""
    out: list[dict[str, Any]] = []
    try:
        from ..newport1936 import echo_off
        from ..serialdev import kick, list_ports_info, scan_instruments
    except Exception as exc:
        if warn:
            warn(f"COM 검색 실패: {exc}")
        return out
    probes = []
    seen_bauds: set[tuple[str, int]] = set()
    for spec in registry.list():
        if spec.name == "chromex250is":
            continue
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
        ports = [
            (p, desc) for p, desc in list_ports_info()
            if (not skip_addresses or p.upper() not in skip_addresses) and (eligible is None or eligible(p))
        ]
        if not ports:
            return out
        res = scan_instruments(probes, ports=ports, roles={"newport1936": "pm", "keithley2400": "k"})
    except Exception as exc:
        if warn:
            warn(f"COM 검색 실패: {exc}")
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


def _scan_chromex(
    registry: DriverRegistry,
    skip_addresses: set[str] | None = None,
    eligible: Callable[[str], bool] | None = None,
) -> list[dict[str, Any]]:
    """FTDI FT2232H (VID 0403 / PID 6010) 포트에만 읽기 전용 QM을 보내 Chromex 250is 탐색."""
    out: list[dict[str, Any]] = []
    try:
        spec = registry.get("chromex250is")
    except KeyError:
        return out
    try:
        import time

        import serial
        import serial.tools.list_ports

        from ..drivers.chromex250is import (
            FT2232H_PID,
            FTDI_VID,
            PROBE_MARKERS,
            clean_prompt_response,
            parse_qm_config,
        )
    except Exception:  # noqa: BLE001
        return out
    skip = {s.upper() for s in (skip_addresses or set())}
    try:
        ports = list(serial.tools.list_ports.comports())
    except Exception:  # noqa: BLE001
        return out
    for p in ports:
        if p.vid != FTDI_VID or p.pid != FT2232H_PID:
            continue
        dev_name = str(p.device)
        if dev_name.upper() in skip or (eligible is not None and not eligible(dev_name)):
            continue
        ser = None
        try:
            ser = serial.Serial(dev_name, 115200, timeout=0.1, write_timeout=1.0)
            time.sleep(0.1)
            ser.reset_input_buffer()
            ser.write(b"QM\r")
            buf = b""
            t0 = time.monotonic()
            while time.monotonic() - t0 < 1.5:
                chunk = ser.read(4096)
                if chunk:
                    buf += chunk
                    if buf.rstrip(b"\r\n \t").endswith(b">"):
                        break
            text = clean_prompt_response("QM", buf.decode("ascii", "replace"))
            up = text.upper()
            if not any(m in up for m in PROBE_MARKERS):
                continue
            cfg = parse_qm_config(text)
            model = cfg.get("Model Name", "").strip()
            fw = cfg.get("Firmware Version", "").strip()
            if not model:
                continue
            idn = f"NEO,{model},FW{fw}" if fw else f"NEO,{model}"
            out.append(
                {
                    "address": dev_name,
                    "transport": "rs232",
                    "desc": p.description or "FT2232H",
                    "idn": idn,
                    "driver": spec.name,
                    "roles": list(spec.roles),
                }
            )
        except Exception:  # noqa: BLE001
            continue
        finally:
            if ser is not None:
                try:
                    ser.close()
                except Exception:  # noqa: BLE001
                    pass
    return out


def scan_all_buses(
    registry: DriverRegistry,
    sim: bool = False,
    warn: Callable[[str], None] | None = None,
    skip_addresses: set[str] | None = None,
    eligible: Callable[[str], bool] | None = None,
    bench_path=None,
) -> list[dict[str, Any]]:
    """Protect live probes. ESTOP supplies its own eligibility and must never wait on bookings."""
    if not sim and eligible is None:
        from .. import config
        path = bench_path or config.bench_file()
        confirmed = manual_ids(load_bench(path).get("devices") or {})
        lease = DeviceLease(path, False, "scan")

        def available(address):
            try:
                lease.claim(endpoint_keys(address, confirmed))
                return True
            except OccupiedError as exc:
                if warn:
                    warn(f"{address} 탐색 제외 · {exc}")
                return False

        try:
            return _scan_live(registry, warn, skip_addresses, available)
        finally:
            lease.release()
    if not sim:
        return _scan_live(registry, warn, skip_addresses, eligible)
    out = []
    for item in SIM_DEVICES:
        if eligible is not None and not eligible(item["address"]):
            continue
        if skip_addresses and item["address"].upper() in skip_addresses:
            continue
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


def _scan_live(registry, warn, skip_addresses, eligible):
    results = _scan_visa(registry, warn=warn, skip_addresses=skip_addresses, eligible=eligible)
    cx_hits = _scan_chromex(registry, skip_addresses, eligible)
    cx_addrs = {h["address"].upper() for h in cx_hits}
    merged_skip = {s.upper() for s in (skip_addresses or set())} | cx_addrs
    results += _scan_serial(registry, merged_skip or None, eligible, warn=warn)
    results += cx_hits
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
    on_open: Callable[[str, BaseDriver], None] | None = None,
    abort_event: threading.Event | None = None,
    abort_exc: type[BaseException] = RuntimeError,
    expected_drivers: dict[str, str] | None = None,
    operator: str = "",
    before_open: Callable[[dict[str, SimpleNamespace]], None] | None = None,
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
            scan_cache = scan_all_buses(registry, sim=sim, bench_path=bench_path)
        return scan_cache

    resolved_specs: dict[str, tuple[str, str]] = {}
    used_addresses: dict[str, str] = {}
    confirmed = manual_ids(bench_devs)
    manual_owners: dict[str, str] = {}

    # Reserve explicit addresses before role-based matching, regardless of node order.
    def explicit(alias: str) -> bool:
        entry = bench_devs.get(alias)
        return alias in bindings or bool(isinstance(entry, dict) and entry.get("driver") and entry.get("address"))

    for alias in sorted(all_roles, key=lambda a: not explicit(a)):
        role = all_roles[alias]
        expected = (expected_drivers or {}).get(alias)
        is_req = alias in required_roles
        found: tuple[str, str] | None = None

        # 1) 명시적 바인딩
        if alias in bindings:
            drv_name, addr = _parse_binding(bindings[alias])
            if drv_name is None:
                cands = registry.by_role(role)
                if len(cands) != 1:
                    raise MappingError(f"역할 '{role}'의 드라이버를 driver@address 형식으로 지정하세요.", alias)
                drv_name = cands[0].name
            found = (drv_name, addr)

        # 2) bench.yaml (alias 일치 우선, 그 다음 role 일치)
        if found is None and alias in bench_devs and isinstance(bench_devs[alias], dict):
            entry = bench_devs[alias]
            if entry.get("driver") and entry.get("address"):
                found = (str(entry["driver"]), str(entry["address"]))
        if found is None:
            # Compare normalized endpoints but retain the original transport address.
            candidates: dict[tuple[str, str], tuple[str, str]] = {}
            for b_entry in bench_devs.values():
                if not isinstance(b_entry, dict):
                    continue
                drv_name = b_entry.get("driver")
                addr = b_entry.get("address")
                if not drv_name or not addr or address_key(str(addr)) in used_addresses:
                    continue
                try:
                    spec = registry.get(str(drv_name))
                except KeyError:
                    continue
                if role in spec.roles and (not expected or spec.name == expected):
                    candidates.setdefault((spec.name, address_key(str(addr))), (spec.name, str(addr)))
            if len(candidates) > 1:
                raise MappingError("벤치에 같은 역할의 장비가 여러 대입니다. 주소를 지정하세요.", alias)
            found = next(iter(candidates.values()), None)

        # 3) 자동 모드 스캔
        if found is None and mode == "auto":
            candidates = {}
            for hit in _get_scan():
                if address_key(hit["address"]) in used_addresses:
                    continue
                if hit.get("driver") and (not expected or hit["driver"] == expected) and role in (hit.get("roles") or []):
                    name, addr = str(hit["driver"]), str(hit["address"])
                    candidates.setdefault((name, address_key(addr)), (name, addr))
            if len(candidates) > 1:
                raise MappingError("같은 역할의 장비가 여러 대입니다. 별칭과 주소를 지정하세요.", alias)
            found = next(iter(candidates.values()), None)

        if found is None:
            if is_req:
                raise RuntimeError(
                    f"필수 장비 '{alias}' (역할: {role})를 찾지 못함 "
                    f"(mode={mode}). 'lablive bench scan' 또는 --bind {alias}=<driver>@<addr> 확인"
                )
            continue
        if expected and found[0] != expected:
            raise MappingError(f"연결 드라이버 불일치: {found[0]} (필요: {expected})", alias)
        key = address_key(found[1])
        if not key or role not in registry.get(found[0]).roles:
            raise MappingError(f"주소 또는 장비 역할({role})이 일치하지 않습니다.", alias)
        if key in used_addresses:
            raise MappingError(f"동일 주소 중복 점유: {key}", used_addresses[key], alias)
        physical = confirmed.get((found[0], key))
        if physical:
            if physical in manual_owners:
                raise MappingError("동일 물리 장비 ID 중복 점유", manual_owners[physical], alias)
            manual_owners[physical] = alias
        resolved_specs[alias] = found
        used_addresses[key] = alias

    if before_open is not None:
        before_open({alias: SimpleNamespace(spec=registry.get(name))
                     for alias, (name, _) in resolved_specs.items()})

    if resolved_specs:
        lease = bus_manager.device_lease or DeviceLease(bench_path, sim, operator)
        previous = lease.held.copy()
        resources = set()
        for _, addr in resolved_specs.values():
            resources.update(endpoint_keys(addr, confirmed))
        try:
            lease.claim(resources)
        except OccupiedError as exc:
            raise MappingError(str(exc), *resolved_specs) from exc
        bus_manager.device_lease = lease

    opened: dict[str, BaseDriver] = {}
    owners: dict[str, str] = {}
    try:
        for alias in all_roles:
            if alias not in resolved_specs:
                continue
            drv_name, addr = resolved_specs[alias]
            if abort_event is not None and abort_event.is_set():
                raise abort_exc("실행 중단 요청됨")
            ready = threading.Event()
            if not bus_manager.reserve_open(addr, ready):
                raise abort_exc("실행 중단 요청됨")
            try:
                dev = registry.open_driver(
                    drv_name, addr, bus_manager, sim=sim, device_id=f"{alias}:{drv_name}@{addr}"
                )
                try:
                    manual = confirmed.get((drv_name, address_key(addr)), "")
                    keys = identity_keys(dev, manual, sim, alias)
                    for key in keys:
                        if key in owners:
                            raise MappingError("동일 물리 장비를 두 주소로 중복 점유했습니다.", owners[key], alias)
                        owners[key] = alias
                    try:
                        lease.claim(keys, identified_address=addr)
                    except OccupiedError as exc:
                        raise MappingError(str(exc), alias) from exc
                    dev.physical_id = keys[0]
                except BusCancelledError:
                    # ESTOP during the identification query still owns the opened transport.
                    opened[alias] = dev
                    if on_open is not None:
                        on_open(alias, dev)
                    raise
                except Exception:
                    # 식별되지 않은 연결에는 선택한 드라이버의 출력 명령을 보내지 않는다.
                    dev.close()
                    raise
                opened[alias] = dev
                if on_open is not None:
                    on_open(alias, dev)
            finally:
                bus_manager.finish_open(ready)
    except Exception:
        if on_open is None:
            for d in opened.values():
                try:
                    d.safe_off(reason="resolve_error")
                except Exception:  # noqa: BLE001
                    pass
                try:
                    d.close()
                except Exception:  # noqa: BLE001
                    pass
            if resolved_specs:
                lease.release(keep=previous)
                if not lease.held:
                    bus_manager.device_lease = None
        raise
    return opened
