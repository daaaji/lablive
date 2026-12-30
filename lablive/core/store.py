"""통합 SQLite 저장소 (lablive.db): 회차, 시계열, 압축 파형, 안전·상한 감사 로그."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, NamedTuple
from uuid import uuid4


def new_run_id(name: str) -> str:
    return f"{datetime.now():%Y%m%d_%H%M%S_%f}_{uuid4().hex[:8]}_{name}"


@contextlib.contextmanager
def guard_cleanup(run_id: str, action: str, log: Callable[[str], None]):
    """종료 시 보조 작업과 로그의 오류가 원래 예외나 후속 정리를 가리지 않게 한다."""
    try:
        yield
    except Exception as exc:
        with contextlib.suppress(Exception):
            log(f"[경고] 회차 {run_id} {action} 실패: {type(exc).__name__}: {exc}")


def _table_cell(value: Any) -> Any:
    return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value


def _sample_table(samples):
    columns = list(dict.fromkeys(key for sample in samples for key in sample))
    return columns, [[_table_cell(s.get(k)) for k in columns] for s in samples]


def _pack_waveform(x: list[float], y: list[float]) -> bytes:
    """파형(x, y)을 numpy npz + zlib 또는 JSON + zlib으로 압축."""
    try:
        import numpy as np

        buf = io.BytesIO()
        np.savez(buf, x=np.asarray(x, dtype=np.float64), y=np.asarray(y, dtype=np.float64))
        return b"NPZ1" + zlib.compress(buf.getvalue(), level=6)
    except ImportError:
        raw = json.dumps({"x": x, "y": y}).encode("utf-8")
        return b"JSN1" + zlib.compress(raw, level=6)


def _unpack_waveform(blob: bytes) -> tuple[list[float], list[float]]:
    magic = blob[:4]
    payload = zlib.decompress(blob[4:])
    if magic == b"NPZ1":
        import numpy as np

        with np.load(io.BytesIO(payload)) as z:
            return z["x"].tolist(), z["y"].tolist()
    if magic == b"JSN1":
        d = json.loads(payload.decode("utf-8"))
        return [float(v) for v in d["x"]], [float(v) for v in d["y"]]
    raise ValueError(f"알 수 없는 파형 BLOB 형식: {magic!r}")


class FailureNotice(NamedTuple):
    run_id: str
    stage: str
    reason: str
    shutdown_verified: bool | None


class LabStore:
    def __init__(self, db_path: str | os.PathLike[str], *,
                 on_failure: Callable[[FailureNotice], None] | None = None):
        self.db_path = Path(db_path)
        self.on_failure = on_failure
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextlib.contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    recipe TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    ended_at TEXT,
                    operator TEXT,
                    note TEXT,
                    params_json TEXT,
                    instruments_json TEXT,
                    summary_json TEXT,
                    warnings_ack_json TEXT,
                    parent_run_id TEXT,
                    step_index INTEGER,
                    conditions_json TEXT
                );
                CREATE TABLE IF NOT EXISTS series (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    columns_json TEXT NOT NULL,
                    rows_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS run_samples (
                    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                    stream TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (run_id, stream, seq)
                );
                CREATE TABLE IF NOT EXISTS workflow_timeline (
                    run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS workflow_analysis (
                    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY(run_id, seq)
                );
                CREATE TABLE IF NOT EXISTS waveforms (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    x_label TEXT,
                    y_label TEXT,
                    n_points INTEGER NOT NULL,
                    meta_json TEXT,
                    data_blob BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    operator TEXT,
                    target TEXT,
                    old_json TEXT,
                    new_json TEXT,
                    reason TEXT
                );
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(runs)").fetchall()}
            for col_name, col_type in (
                ("parent_run_id", "TEXT"),
                ("step_index", "INTEGER"),
                ("conditions_json", "TEXT"),
            ):
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE runs ADD COLUMN {col_name} {col_type}")

    def create_run(
        self,
        run_id: str,
        recipe: str,
        operator: str = "",
        note: str = "",
        params: dict[str, Any] | None = None,
        instruments: dict[str, Any] | None = None,
        warnings_ack: list[dict[str, Any]] | None = None,
        parent_run_id: str | None = None,
        step_index: int | None = None,
        conditions: dict[str, Any] | None = None,
    ) -> str:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO runs
                   (id, recipe, status, started_at, operator, note,
                    params_json, instruments_json, summary_json, warnings_ack_json,
                    parent_run_id, step_index, conditions_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    recipe,
                    "running",
                    now,
                    operator,
                    note,
                    json.dumps(params or {}, ensure_ascii=False),
                    json.dumps(instruments or {}, ensure_ascii=False),
                    json.dumps({}, ensure_ascii=False),
                    json.dumps(warnings_ack or [], ensure_ascii=False),
                    parent_run_id,
                    step_index,
                    json.dumps(conditions or {}, ensure_ascii=False),
                ),
            )
        return run_id

    @staticmethod
    def _mark_saved(conn, run_id: str, kind: str, name: str, rows: int) -> None:
        checkpoint = {"kind": kind, "name": name, "rows": rows,
                      "at": datetime.now().isoformat(timespec="microseconds")}
        cur = conn.execute(
            "UPDATE runs SET summary_json=? WHERE id=? AND status='running'",
            (json.dumps({"last_saved": checkpoint}, ensure_ascii=False), run_id),
        )
        if not cur.rowcount:
            raise RuntimeError(f"기록할 수 없는 회차: {run_id}")

    def save_sample(self, run_id: str, stream: str, record: dict[str, Any]) -> int:
        """측정값과 저장 지점을 같은 트랜잭션에서 확정한다."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            seq = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM run_samples WHERE run_id=? AND stream=?",
                (run_id, stream),
            ).fetchone()[0]
            conn.execute("INSERT INTO run_samples VALUES (?, ?, ?, ?)",
                         (run_id, stream, seq, json.dumps(record, ensure_ascii=False, default=str)))
            self._mark_saved(conn, run_id, "sample", stream, seq)
            return seq

    @staticmethod
    def _copy_samples(conn, run_id, stream, name):
        samples = [json.loads(r[0]) for r in conn.execute(
            "SELECT payload FROM run_samples WHERE run_id=? AND stream=? ORDER BY seq",
            (run_id, stream))]
        if not samples:
            return None
        columns, rows = _sample_table(samples)
        cur = conn.execute("INSERT INTO series (run_id, name, columns_json, rows_json) VALUES (?, ?, ?, ?)",
                           (run_id, name, json.dumps(columns), json.dumps(rows)))
        return cur.lastrowid

    def seal_stream(self, run_id: str, stream: str, name: str) -> int:
        """Commit emit-only step data before releasing the acquisition worker."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            sid = self._copy_samples(conn, run_id, stream, name)
            if sid is None:
                raise RuntimeError(f"저장할 원본 표본 없음: {stream}")
            count = conn.execute("DELETE FROM run_samples WHERE run_id=? AND stream=?", (run_id, stream)).rowcount
            self._mark_saved(conn, run_id, "series", name, count)
            return sid

    def save_analysis(self, run_id, records):
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany("INSERT INTO workflow_analysis VALUES (?, ?, ?)", (
                (run_id, r["seq"], json.dumps(r, ensure_ascii=False, default=str)) for r in records
            ))

    def get_analysis(self, run_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            return [json.loads(r[0]) for r in conn.execute(
                "SELECT payload FROM workflow_analysis WHERE run_id=? ORDER BY seq", (run_id,))]

    def finish_run(self, run_id: str, status: str, summary: dict[str, Any] | None = None,
                   *, log=None, preserve_streams=(), workflow=False) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT summary_json FROM runs WHERE id=? AND status='running'", (run_id,)).fetchone()
            if row is None:
                raise RuntimeError(f"종료할 수 없는 회차: {run_id}")
            result = dict(summary or {})
            result.update(json.loads(row[0] or "{}"))
            if status == "completed":
                if workflow:
                    preserve_streams = [r[0] for r in conn.execute(
                        "SELECT DISTINCT stream FROM run_samples WHERE run_id=? ORDER BY stream", (run_id,))]
                # add_series already consumed streams returned as rows. Keep the
                # remaining emit-only samples under their original device keys.
                for stream in preserve_streams:
                    self._copy_samples(conn, run_id, stream, f"raw_{stream}")
                conn.execute("DELETE FROM run_samples WHERE run_id=?", (run_id,))
                if (result.get("last_saved") or {}).get("kind") == "sample":
                    result.pop("last_saved")
            if workflow:
                saved = conn.execute("SELECT COUNT(*) FROM workflow_analysis WHERE run_id=?", (run_id,)).fetchone()[0]
                result["analysis_saved"] = saved == result["analysis_count"]
                result["raw_data"] = [dict(r) for r in conn.execute("""
                    SELECT 'series' AS kind, id, name FROM series WHERE run_id=?
                    UNION ALL SELECT 'waveform', id, name FROM waveforms WHERE run_id=?
                    UNION ALL SELECT DISTINCT 'partial', NULL, stream FROM run_samples WHERE run_id=?
                """, (run_id, run_id, run_id))]
                if summary is not None:
                    summary["raw_data"] = result["raw_data"]
                    summary["analysis_saved"] = result["analysis_saved"]
            conn.execute(
                "UPDATE runs SET status=?, ended_at=?, summary_json=? WHERE id=?",
                (status, now, json.dumps(result, ensure_ascii=False, default=str), run_id),
            )
        # Only enqueue after the owning run has shut down and committed.
        if status in ("failed", "aborted") and self.on_failure is not None and "shutdown" in result:
            with guard_cleanup(run_id, "알림 이벤트 전달", log):
                failure = result.get("failure") or {}
                states = list(result["shutdown"].values())
                reason = failure.get("type") or str(result.get("error", "")).partition(":")[0]
                if not reason.isidentifier() or not reason.endswith(("Error", "Exception", "Interrupt")):
                    reason = status
                self.on_failure(FailureNotice(
                    run_id, failure.get("node_id") or result.get("phase") or "run",
                    reason,
                    all(s in ("verified_off", "passive") for s in states) if states else None,
                ))
        if status != "completed" and log is not None:
            try:
                last = result.get("last_saved")
                point = f"{last['name']} {last['rows']}행" if last else "저장된 측정값 없음"
                log(f"[{status.upper()}] 회차 {run_id} · 마지막 저장: {point}")
            except Exception:
                # A closed UI must not mask the original instrument exception.
                pass

    def add_series(self, run_id: str, name: str, columns: list[str], rows: list[list[Any]],
                   *, stream: str | None = None) -> int:
        columns_json = json.dumps(list(columns), ensure_ascii=False)
        rows_json = json.dumps(rows, ensure_ascii=False, default=str)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "INSERT INTO series (run_id, name, columns_json, rows_json) VALUES (?, ?, ?, ?)",
                (run_id, name, columns_json, rows_json),
            )
            if stream is not None:
                conn.execute("DELETE FROM run_samples WHERE run_id=? AND stream=?", (run_id, stream))
            self._mark_saved(conn, run_id, "series", name, len(rows))
            return int(cur.lastrowid)

    def add_waveform(
        self,
        run_id: str,
        name: str,
        x: list[float],
        y: list[float],
        x_label: str = "x",
        y_label: str = "y",
        meta: dict[str, Any] | None = None,
    ) -> int:
        blob = _pack_waveform(x, y)
        meta_json = json.dumps(meta or {}, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                """INSERT INTO waveforms (run_id, name, x_label, y_label, n_points, meta_json, data_blob)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (run_id, name, x_label, y_label, len(x), meta_json, blob),
            )
            self._mark_saved(conn, run_id, "waveform", name, len(x))
            return int(cur.lastrowid)

    def log_audit(
        self,
        event_type: str,
        operator: str = "",
        target: str = "",
        old_obj: Any = None,
        new_obj: Any = None,
        reason: str = "",
    ) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT INTO audit_logs (timestamp, event_type, operator, target, old_json, new_json, reason)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    now,
                    event_type,
                    operator,
                    target,
                    json.dumps(old_obj, ensure_ascii=False, default=str) if old_obj is not None else None,
                    json.dumps(new_obj, ensure_ascii=False, default=str) if new_obj is not None else None,
                    reason,
                ),
            )
            return int(cur.lastrowid)

    def save_timeline(self, run_id, timeline):
        payload = json.dumps(timeline, ensure_ascii=False, default=str)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO workflow_timeline VALUES (?, ?)", (run_id, payload))

    def get_timeline(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT payload FROM workflow_timeline WHERE run_id=?", (run_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def workflow_runs(self):
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT id, started_at, status, note FROM runs WHERE recipe='studio_flow' "
                "ORDER BY started_at DESC, id DESC")]

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY started_at DESC, id DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [self._row_to_run(r) for r in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return self._row_to_run(row) if row else None

    def list_child_runs(self, parent_run_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT * FROM runs WHERE parent_run_id=?
                   ORDER BY COALESCE(step_index, 0) ASC, started_at ASC, id ASC""",
                (parent_run_id,),
            ).fetchall()
        return [self._row_to_run(r) for r in rows]

    def resolve_run_id(self, spec: str) -> str:
        s = (spec or "").strip()
        if s.lower() == "latest":
            offset = 0
        elif s.startswith("-") and s[1:].isdigit():
            n = int(s[1:])
            if n < 1:
                raise KeyError(f"유효하지 않은 회차 참조: {spec}")
            offset = n - 1
        else:
            return s
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM runs ORDER BY started_at DESC, id DESC LIMIT 1 OFFSET ?",
                (offset,),
            ).fetchone()
        if row is None:
            raise KeyError(f"회차를 찾지 못함: {spec}")
        return str(row["id"])

    def get_series(self, run_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            conn.execute("BEGIN")
            rows = conn.execute("SELECT * FROM series WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
            pending = conn.execute(
                "SELECT stream, payload FROM run_samples WHERE run_id=? ORDER BY stream, seq", (run_id,)
            ).fetchall()
        out = []
        for r in rows:
            out.append(
                {
                    "id": r["id"],
                    "run_id": r["run_id"],
                    "name": r["name"],
                    "columns": json.loads(r["columns_json"]),
                    "rows": json.loads(r["rows_json"]),
                }
            )
        partial: dict[str, list[dict[str, Any]]] = {}
        for sample in pending:
            partial.setdefault(sample["stream"], []).append(json.loads(sample["payload"]))
        for index, (stream, samples) in enumerate(partial.items(), 1):
            columns, rows = _sample_table(samples)
            out.append({"id": -index, "run_id": run_id, "name": f"partial_{stream}",
                        "columns": columns, "rows": rows})
        return out

    def get_quality_points(self, run_id: str) -> list[dict[str, Any]]:
        """Return recorded evidence, including unsealed samples, without re-evaluating it."""
        points = []
        for series in self.get_series(run_id):
            columns = series["columns"]
            if "quality_flags" not in columns:
                continue
            for index, values in enumerate(series["rows"], 1):
                row = dict(zip(columns, values))
                if row.get("quality_flags"):
                    points.append({"series": series["name"], "row": index, **row})
        return points

    def get_waveforms(self, run_id: str, include_data: bool = True) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM waveforms WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
        out = []
        for r in rows:
            item: dict[str, Any] = {
                "id": r["id"],
                "run_id": r["run_id"],
                "name": r["name"],
                "x_label": r["x_label"],
                "y_label": r["y_label"],
                "n_points": r["n_points"],
                "meta": json.loads(r["meta_json"] or "{}"),
            }
            if include_data:
                x, y = _unpack_waveform(r["data_blob"])
                item["x"] = x
                item["y"] = y
            out.append(item)
        return out

    def list_audit_logs(self, limit: int = 50, target_prefix: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if target_prefix:
                rows = conn.execute(
                    "SELECT * FROM audit_logs WHERE target LIKE ? ORDER BY id DESC LIMIT ?",
                    (f"{target_prefix}%", int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (int(limit),)
                ).fetchall()
        return [
            {
                "id": r["id"],
                "timestamp": r["timestamp"],
                "event_type": r["event_type"],
                "operator": r["operator"],
                "target": r["target"],
                "old": json.loads(r["old_json"]) if r["old_json"] else None,
                "new": json.loads(r["new_json"]) if r["new_json"] else None,
                "reason": r["reason"],
            }
            for r in rows
        ]

    @staticmethod
    def _row_to_run(r: sqlite3.Row) -> dict[str, Any]:
        keys = set(r.keys())
        cond_raw = r["conditions_json"] if "conditions_json" in keys else None
        return {
            "id": r["id"],
            "recipe": r["recipe"],
            "status": r["status"],
            "started_at": r["started_at"],
            "ended_at": r["ended_at"],
            "operator": r["operator"],
            "note": r["note"],
            "params": json.loads(r["params_json"] or "{}"),
            "instruments": json.loads(r["instruments_json"] or "{}"),
            "summary": json.loads(r["summary_json"] or "{}"),
            "warnings_ack": json.loads(r["warnings_ack_json"] or "[]"),
            "parent_run_id": r["parent_run_id"] if "parent_run_id" in keys else None,
            "step_index": r["step_index"] if "step_index" in keys else None,
            "conditions": json.loads(cond_raw) if cond_raw else {},
        }
