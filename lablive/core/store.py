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
from typing import Any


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


class LabStore:
    def __init__(self, db_path: str | os.PathLike[str]):
        self.db_path = Path(db_path)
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

    def finish_run(self, run_id: str, status: str, summary: dict[str, Any] | None = None) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                "UPDATE runs SET status=?, ended_at=?, summary_json=? WHERE id=?",
                (status, now, json.dumps(summary or {}, ensure_ascii=False, default=str), run_id),
            )

    def add_series(self, run_id: str, name: str, columns: list[str], rows: list[list[Any]]) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO series (run_id, name, columns_json, rows_json) VALUES (?, ?, ?, ?)",
                (
                    run_id,
                    name,
                    json.dumps(list(columns), ensure_ascii=False),
                    json.dumps(rows, ensure_ascii=False, default=str),
                ),
            )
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
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT INTO waveforms (run_id, name, x_label, y_label, n_points, meta_json, data_blob)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (run_id, name, x_label, y_label, len(x), json.dumps(meta or {}, ensure_ascii=False), blob),
            )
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
            rows = conn.execute("SELECT * FROM series WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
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
        return out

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
