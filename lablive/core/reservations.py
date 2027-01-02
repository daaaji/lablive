"""Local scheduling and exclusive use for processes sharing a bench directory."""
from __future__ import annotations

from contextlib import contextmanager, closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
import warnings
from uuid import uuid4

from .identity import address_key, manual_ids


class OccupiedError(RuntimeError):
    pass


def _process_start(pid):
    """Windows creation FILETIME, 0 if gone, None if identity cannot be verified."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        # Some accounts allow creation-time queries but deny SYNCHRONIZE.
        query, synchronize = 0x1000, 0x00100000
        raw = kernel.OpenProcess(query | synchronize, False, pid)
        can_wait = bool(raw)
        if not raw and ctypes.get_last_error() == 5:  # ERROR_ACCESS_DENIED
            raw = kernel.OpenProcess(query, False, pid)
        if not raw:
            return 0 if ctypes.get_last_error() == 87 else None  # ERROR_INVALID_PARAMETER
        handle = wintypes.HANDLE(raw)
        try:
            if can_wait and kernel.WaitForSingleObject(handle, 0) == 0:
                return 0
            times = [wintypes.FILETIME() for _ in range(4)]
            if kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        finally:
            kernel.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return 0
        except PermissionError:
            pass
    return None


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def endpoint_keys(address, confirmed):
    addr = address_key(address)
    if not addr:
        raise ValueError("빈 장비 주소입니다.")
    return {"address:" + addr} | {"manual:" + value for (_, key), value in confirmed.items() if key == addr}


class ReservationBook:
    def __init__(self, bench_path, sim):
        self.path = Path(bench_path).resolve().with_name("reservations.db")
        self.scope = "sim" if sim else "live"

    def active_addresses(self) -> set[str]:
        """Read other processes' claims without waiting for or modifying the book."""
        if not self.path.exists():
            return set()
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
            # Older books have no creation times. Do not migrate them during ESTOP.
            field = "pid_start" if any(r[1] == "pid_start" for r in db.execute(
                "PRAGMA table_info(allocations)")) else "NULL"
            rows = db.execute(f"""SELECT resource, pid, {field} FROM allocations
                                  WHERE scope=? AND pid<>? AND resource LIKE 'address:%'""",
                              (self.scope, os.getpid())).fetchall()
        starts = {pid: _process_start(pid) for pid in {r[1] for r in rows}}
        addresses = set()
        for resource, pid, started in rows:
            current = starts[pid]
            if current == 0 or (current is not None and started is not None and current != started):
                continue
            addresses.add(address_key(resource.removeprefix("address:")))
        return addresses

    @contextmanager
    def transaction(self, *, process_starts=None):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS allocations (
                scope TEXT, id TEXT, resource TEXT, owner TEXT, started REAL, ended REAL,
                digest TEXT, pid INTEGER, pid_start INTEGER, PRIMARY KEY(scope,id,resource))""")
            db.execute("""CREATE TABLE IF NOT EXISTS identities (
                scope TEXT, address TEXT, serial TEXT, PRIMARY KEY(scope,address))""")
            if "pid_start" not in {col["name"] for col in db.execute("PRAGMA table_info(allocations)")}:
                db.execute("ALTER TABLE allocations ADD COLUMN pid_start INTEGER")
            # Keep legacy or inaccessible processes protected until their PID disappears.
            rows = db.execute("SELECT DISTINCT pid FROM allocations WHERE pid IS NOT NULL").fetchall()
            for row in rows:
                pid = row["pid"]
                current = _process_start(pid)
                if process_starts is not None:
                    process_starts[pid] = current
                if current == 0:
                    db.execute("DELETE FROM allocations WHERE pid=?", (pid,))
                elif current is not None:
                    db.execute("DELETE FROM allocations WHERE pid=? AND pid_start<>?", (pid, current))
            yield db

    def _expand(self, db, keys):
        result = set(keys)
        for address, serial in db.execute("SELECT address,serial FROM identities WHERE scope=?", (self.scope,)):
            if address in keys:
                result.add(serial)
        return result

    def _current(self, db, now):
        return db.execute("""SELECT * FROM allocations WHERE scope=? AND
                             (pid IS NOT NULL OR (started<=? AND ended>?))""", (self.scope, now, now))

    def create(self, keys, owner, *, start=None, minutes=60):
        owner = owner.strip()
        if not owner or not keys or type(minutes) is not int or minutes <= 0:
            raise ValueError("사용자, 장비, 양의 예약 시간(분)이 필요합니다.")
        token = secrets.token_urlsafe(32)
        booking = uuid4().hex
        with self.transaction() as db:
            now = time.time()
            begin = now if start is None else start.timestamp()
            end = begin + minutes * 60
            if end <= now:
                raise ValueError("이미 종료된 시간대입니다.")
            result = dict(id=booking, operator=owner, start=_iso(begin), end=_iso(end), token=token)
            resources = self._expand(db, keys)
            for row in db.execute("""SELECT * FROM allocations WHERE scope=? AND
                    ((pid IS NULL AND started<? AND ended>?) OR (pid IS NOT NULL AND ?<=?))""",
                                  (self.scope, end, begin, begin, now)):
                if row["resource"] in resources:
                    raise OccupiedError(f"예약 또는 사용 중인 장비입니다 ({row['owner']}, {row['id']}).")
            db.executemany("INSERT INTO allocations VALUES (?,?,?,?,?,?,?,NULL,NULL)",
                           [(self.scope, booking, k, owner, begin, end, _digest(token)) for k in resources])
            return result

    def cancel(self, booking, token):
        with self.transaction() as db:
            count = db.execute("""DELETE FROM allocations WHERE scope=? AND id=? AND pid IS NULL
                                  AND digest=? AND ended>?""",
                               (self.scope, booking, _digest(token), time.time())).rowcount
            if not count:
                raise ValueError("유효한 예약 ID와 해당 예약의 토큰이 필요합니다.")

    def listing(self):
        process_starts = {}
        with self.transaction(process_starts=process_starts) as db:
            result = {}
            now = time.time()
            for row in db.execute("""SELECT * FROM allocations WHERE scope=? AND (pid IS NOT NULL OR ended>?)
                                     ORDER BY started,id,resource""", (self.scope, now)):
                entry = result.setdefault(row["id"], dict(
                    id=row["id"], operator=row["owner"], start=_iso(row["started"]),
                    end=_iso(row["ended"]) if row["ended"] else None,
                    status="in_use" if row["pid"] else "reserved" if row["started"] <= now else "scheduled",
                    addresses=[]))
                if row["pid"] is not None:
                    entry["pid"] = row["pid"]
                    if os.name == "nt":
                        if row["pid_start"] is None:
                            entry["process_check"] = "no_creation_time"
                        elif process_starts[row["pid"]] is None:
                            entry["process_check"] = "unverified"
                        else:
                            entry["process_check"] = "matched"
                if row["resource"].startswith("address:"):
                    entry["addresses"].append(row["resource"][8:])
            return list(result.values())


class DeviceLease:
    """A live claim never expires while its process is still using the device."""
    def __init__(self, bench_path, sim, operator=""):
        self.book = ReservationBook(bench_path, sim)
        self.id = uuid4().hex
        self.owner = (operator or "").strip()
        self.token = _digest(os.environ.get("LABLIVE_RESERVATION_TOKEN", ""))
        self.held = set()

    def claim(self, keys, *, identified_address=None):
        keys = {k for k in keys if not k.startswith("sim:") or "address:" + k[4:] not in self.held}
        if not keys or (keys <= self.held and not identified_address):
            return
        book = self.book
        with book.transaction() as db:
            now = time.time()
            resources = book._expand(db, keys)
            owner = self.owner
            for row in book._current(db, now):
                if row["resource"] not in resources or row["id"] == self.id:
                    continue
                if row["pid"] is not None:
                    raise OccupiedError(f"다른 실행이 장비를 사용 중입니다 ({row['owner']}).")
                if row["digest"] != self.token:
                    raise OccupiedError(f"예약된 장비입니다 ({row['owner']}, {_iso(row['ended'])}까지). "
                                        "LABLIVE_RESERVATION_TOKEN을 확인하세요.")
                owner = owner or row["owner"]
            if identified_address:
                address = "address:" + address_key(identified_address)
                for key in keys:
                    if key.startswith("serial:"):
                        db.execute("INSERT OR REPLACE INTO identities VALUES (?,?,?)", (book.scope, address, key))
                        # A booking may predate the first successful IDN query.
                        db.execute("""INSERT OR IGNORE INTO allocations
                                      SELECT scope,id,?,owner,started,ended,digest,pid,pid_start FROM allocations
                                      WHERE scope=? AND resource=? AND ended>?""",
                                   (key, book.scope, address, now))
            pid = os.getpid()
            started = _process_start(pid)
            db.executemany("INSERT INTO allocations VALUES (?,?,?,?,?,NULL,NULL,?,?)",
                           [(book.scope, self.id, k, owner or f"PID {pid}", now, pid, started)
                            for k in resources - self.held])
        self.owner = owner
        self.held.update(resources)

    def release(self, *, keep=()):
        resources = self.held.difference(keep)
        if not resources:
            return
        try:
            with self.book.transaction() as db:
                db.executemany("DELETE FROM allocations WHERE scope=? AND id=? AND pid=? AND resource=?",
                               [(self.book.scope, self.id, os.getpid(), key) for key in resources])
        except (sqlite3.Error, OSError) as exc:
            # Keep the claim until process exit, without masking the measurement result.
            warnings.warn(f"장비 점유 해제 실패 · 프로세스 종료 후 다시 확인하세요 ({exc})", RuntimeWarning)
            return
        self.held.difference_update(resources)


def command(args, bench_path):
    from .bench import SIM_DEVICES, load_bench

    book = ReservationBook(bench_path, args.sim)
    if args.action == "list":
        result = book.listing()
    elif args.action == "cancel":
        book.cancel(args.id, os.environ.get("LABLIVE_RESERVATION_TOKEN", ""))
        result = {"cancelled": args.id}
    else:
        entries = load_bench(bench_path).get("devices") or {}
        confirmed = manual_ids(entries)
        if args.sim:
            entries = {**{e["alias"]: e for e in SIM_DEVICES},
                       "sim_temperature": {"address": "SIM-TEMP"}, **entries}
        keys = set()
        for name in args.device:
            entry = entries.get(name)
            address = entry.get("address") if isinstance(entry, dict) else None
            if not address:
                raise ValueError(f"벤치에 등록된 장비 별칭이 필요합니다 ({name}).")
            keys.update(endpoint_keys(str(address), confirmed))
        start = datetime.fromisoformat(args.start) if args.start else None
        result = book.create(keys, args.operator, start=start, minutes=args.minutes)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
