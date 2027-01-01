"""Explicit, targeted bench diagnostics. No scan, recipe, or output enable."""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from time import monotonic

from .. import config
from .bench import SIM_DEVICES, load_bench
from .bus import BusManager, Priority, bus_key
from ..output_state import OUTPUTS, output_state
from .driver import DriverRegistry
from .identity import address_key, identity_keys, manual_ids
from .store import new_run_id
from .reservations import DeviceLease, endpoint_keys


MODELS = {
    "keithley2400": r"KEITHLEY[^,]*,\s*(?:MODEL\s*)?2400\s*,",
    "agilent81110a": r"(?:HEWLETT-PACKARD|AGILENT[^,]*|HP),\s*(?:HP\s*)?81110A\s*,",
    "agilent_dso6104a": r"(?:AGILENT|KEYSIGHT)[^,]*,\s*(?:DSO)?6104A\s*,",
    "hioki3532": r"HIOKI[^,]*,\s*3532(?:-50|,50)(?:,|$)",
    "newport1936": r"NEWPORT[ ,]+1936(?:-R)?\b",
    "chromex250is": r"NEO,\s*NEOCHROMEX250IS\b",
}


def _probe(registry, bm, row, sim, off, manual, owners):
    start = monotonic()
    name, addr = row["driver"], row["address"]
    dev = None

    def timed(command, call):
        t = monotonic()
        event = {"command": command, "start_ms": round((t - start) * 1000, 3)}
        row["events"].append(event)
        try:
            value = call()
            if isinstance(value, str):
                event["reply"] = value
            return value
        except Exception as exc:
            event["error"] = type(exc).__name__
            raise
        finally:
            event["duration_ms"] = round((monotonic() - t) * 1000, 3)

    def state():
        values = []
        for channel in OUTPUTS[name]:
            cmd = channel + "?"
            try:
                answer = timed(cmd, lambda: dev.raw_query(cmd, priority=Priority.EMERGENCY))
            except Exception:
                # timed() records the error. Still attempt OFF and read every channel.
                answer = None
            values.append(output_state(name, answer))
        return values

    try:
        bm.device_lease.claim(endpoint_keys(addr, manual))
        dev = timed("open", lambda: registry.open_driver(name, addr, bm, sim=sim))
        row["timeout_s"] = None if sim else float(dev.spec.defaults.get("timeout_s", 5.0))
        reply = timed("*IDN?", dev.idn)
        if not re.match(MODELS[name], reply.strip(), re.I):
            raise ValueError("장비 모델 불일치")
        keys = identity_keys(dev, manual.get((name, address_key(addr)), ""), sim, row["alias"], idn=reply)
        bm.device_lease.claim(keys, identified_address=addr)
        row["physical_id"] = keys[0]
        for key in keys:
            if key in owners:
                owners[key]["result"] = "FAIL"
                owners[key]["error"] = "중복 물리 장비"
                raise ValueError("중복 물리 장비")
            owners[key] = row
        if name not in OUTPUTS:
            row["result"] = "UNVERIFIED" if name == "hioki3532" else "PASS"
            row["state"] = "UNKNOWN" if name == "hioki3532" else "N/A"
            return
        row["before"] = state()
        if off:
            requested = monotonic()
            bm.emergency_cancel_all(latch=True)
            for channel in OUTPUTS[name]:
                cmd = channel + " OFF"
                try:
                    timed(cmd, lambda: dev.raw_write(cmd, priority=Priority.EMERGENCY))
                except Exception:
                    row["error"] = "OFF 전송 오류"
            row["after"] = state()
            row["off_query_ms"] = round((monotonic() - requested) * 1000, 3)
        values = row.get("after", row["before"])
        row["state"] = "/".join(values)
        if "ON" in values or "error" in row:
            row["result"] = "FAIL"
        elif "UNKNOWN" in values:
            row["result"] = "UNVERIFIED"
        else:
            row["result"] = "PASS"
    except Exception as exc:
        row.update(result="FAIL", error=f"{type(exc).__name__}: {exc}")
    finally:
        if dev is not None:
            try:
                timed("close", dev.close)
            except Exception as exc:
                row.update(result="FAIL", close_error=str(exc))


def verify_bench(*, sim: bool, aliases: list[str], off: bool = False, out=None, bench_path=None) -> int:
    if (not sim and not aliases) or (off and len(aliases) != 1):
        raise ValueError("검증 대상 별칭을 확인하세요.")
    bench_path = bench_path or config.bench_file()
    entries = ({d["alias"]: d for d in SIM_DEVICES} if sim
               else load_bench(bench_path).get("devices", {}))
    registry = DriverRegistry().load_all()
    rows, owners, addresses = [], {}, set()
    confirmed = manual_ids(entries)
    for alias in aliases or entries:
        entry = entries.get(alias) or {}
        if not isinstance(entry, dict):
            print(f"{alias}: 잘못된 벤치 항목")
            return 2
        name, addr = entry.get("driver"), str(entry.get("address") or "").strip()
        if name not in MODELS or not addr or (off and name not in OUTPUTS):
            print(f"{alias}: 별칭·주소 또는 지원 드라이버를 확인하세요.")
            return 2
        if address_key(addr) in addresses:
            print(f"{alias}: 중복 주소")
            return 2
        addresses.add(address_key(addr))
        rows.append(dict(alias=alias, driver=name, address=addr, bus=bus_key(addr),
                         result="UNVERIFIED", state="UNKNOWN", events=[]))

    mode = "sim" if sim else "live"
    folder = Path(out or Path(config.home()) / "verification") / new_run_id(mode)
    folder.mkdir(parents=True)
    bm = BusManager()
    bm.device_lease = DeviceLease(bench_path, sim, "verify")
    try:
        for row in rows:
            _probe(registry, bm, row, sim, off, confirmed, owners)
    finally:
        workers = bm.workers()
        bm.close_all()
    remaining = [w.key for w in workers if w.is_alive()]
    report = dict(mode=mode, off_requested=off, devices=rows, remaining_workers=remaining)
    (folder / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    with (folder / "summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["mode", "alias", "driver", "result", "state", "off_query_ms"])
        for row in rows:
            print(f"[{mode}] {row['alias']} {row['result']} {row['state']} {row.get('error', '')}")
            alias = row["alias"]
            if alias.lstrip().startswith(("=", "+", "-", "@")):
                alias = "'" + alias
            writer.writerow([mode, alias, row["driver"], row["result"], row["state"], row.get("off_query_ms")])
    print(folder)
    return 0 if rows and not remaining and all(r["result"] == "PASS" for r in rows) else 1
