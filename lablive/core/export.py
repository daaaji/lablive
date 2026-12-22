"""SQLite(lablive.db) 선택 항목 다중 시트 내보내기 (.xlsx / CSV 폴더 / CSV ZIP)."""
from __future__ import annotations

import csv
import io
import json
import os
import re
import zipfile
from pathlib import Path
from typing import Any

from .store import LabStore

_BAD_SHEET_CHARS = re.compile(r"[:\\/?*\[\]]")
_BAD_FILE_CHARS = re.compile(r'[<>:"/\\|?*]')


def _sheet_name(raw: str, used: set[str]) -> str:
    clean = _BAD_SHEET_CHARS.sub("_", raw).strip() or "Sheet"
    cand = clean[:31]
    n = 1
    while cand in used:
        suffix = f"_{n}"
        cand = clean[: 31 - len(suffix)] + suffix
        n += 1
    used.add(cand)
    return cand


def _file_name(raw: str) -> str:
    return _BAD_FILE_CHARS.sub("_", raw).strip() or "item"


def _selected(run_id: str, item_name: str, selected_items: set[str] | None) -> bool:
    if not selected_items:
        return True
    return item_name in selected_items or f"{run_id}:{item_name}" in selected_items


def _run_tag(run: dict[str, Any]) -> str:
    """다중 회차 시트명에 붙일 짧은 태그 (조건 태그 우선, 없으면 HHMMSS)."""
    conds = run.get("conditions") or {}
    if isinstance(conds, dict) and conds:
        parts: list[str] = []
        for k in sorted(conds):
            v = conds[k]
            if k in ("temp_k", "T_K") and isinstance(v, (int, float)):
                parts.append(f"{v:g}K")
            elif k in ("temp_c", "T_C") and isinstance(v, (int, float)):
                parts.append(f"{v:g}C")
            elif isinstance(v, bool):
                parts.append(k if v else f"no_{k}")
            else:
                parts.append(str(v))
        tag = _BAD_SHEET_CHARS.sub("_", "_".join(parts)).replace(" ", "")
        if tag:
            return tag[:16]
    rid = str(run.get("id") or "")
    if len(rid) >= 15 and rid[8] == "_":
        return rid[9:15]
    return rid[-8:] or "run"


def _make_item_label(run: dict[str, Any], item_name: str, multi: bool) -> str:
    if not multi:
        return item_name
    tag = _run_tag(run)
    # 31자 Excel 제한 내에 태그와 항목 핵심 이름이 모두 보이도록 조정
    max_item = max(8, 31 - len(tag) - 1)
    short_item = item_name[:max_item] if len(item_name) > max_item else item_name
    return f"{tag}_{short_item}"


def _expand_run_ids(store: LabStore, run_ids: list[str], include_children: bool = True) -> list[str]:
    expanded: list[str] = []
    seen: set[str] = set()
    for raw_id in run_ids:
        rid = store.resolve_run_id(raw_id)
        if rid not in seen:
            seen.add(rid)
            expanded.append(rid)
        if include_children:
            for child in store.list_child_runs(rid):
                cid = child["id"]
                if cid not in seen:
                    seen.add(cid)
                    expanded.append(cid)
    return expanded


def _collect_tables(
    store: LabStore,
    run_ids: list[str],
    selected_items: list[str] | None = None,
    include_waveforms: bool = True,
) -> tuple[list[list[Any]], list[tuple[str, list[str], list[list[Any]]]], list[list[Any]]]:
    sel = set(selected_items) if selected_items else None
    summary_rows: list[list[Any]] = []
    tables: list[tuple[str, list[str], list[list[Any]]]] = []
    run_id_set = set(run_ids)
    multi = len(run_ids) > 1

    for rid in run_ids:
        run = store.get_run(rid)
        if run is None:
            raise KeyError(f"회차를 찾지 못함: {rid}")
        summary_rows.append(
            [
                run["id"],
                run["recipe"],
                run["status"],
                run["started_at"],
                run["ended_at"] or "",
                run["operator"] or "",
                run["note"] or "",
                run.get("parent_run_id") or "",
                "" if run.get("step_index") is None else run["step_index"],
                json.dumps(run.get("conditions") or {}, ensure_ascii=False),
                json.dumps(run["params"], ensure_ascii=False),
                json.dumps(run["instruments"], ensure_ascii=False),
                json.dumps(run["summary"], ensure_ascii=False),
                json.dumps(run["warnings_ack"], ensure_ascii=False),
            ]
        )
        for s in store.get_series(rid):
            if _selected(rid, s["name"], sel):
                label = _make_item_label(run, s["name"], multi=multi)
                tables.append((label, s["columns"], s["rows"]))
        if include_waveforms:
            for wf in store.get_waveforms(rid, include_data=True):
                if _selected(rid, wf["name"], sel):
                    label = _make_item_label(run, wf["name"], multi=multi)
                    cols = [wf["x_label"] or "x", wf["y_label"] or "y"]
                    rows = [[xv, yv] for xv, yv in zip(wf["x"], wf["y"])]
                    tables.append((label, cols, rows))

    audit_rows: list[list[Any]] = []
    for log in store.list_audit_logs(limit=500):
        tgt = log.get("target") or ""
        if any(rid in tgt for rid in run_id_set):
            audit_rows.append(
                [
                    log["timestamp"],
                    log["event_type"],
                    log["operator"] or "",
                    tgt,
                    json.dumps(log["old"], ensure_ascii=False) if log["old"] is not None else "",
                    json.dumps(log["new"], ensure_ascii=False) if log["new"] is not None else "",
                    log["reason"] or "",
                ]
            )
    return summary_rows, tables, audit_rows


_SUMMARY_COLS = [
    "run_id",
    "recipe",
    "status",
    "started_at",
    "ended_at",
    "operator",
    "note",
    "parent_run_id",
    "step_index",
    "conditions_json",
    "params_json",
    "instruments_json",
    "summary_json",
    "warnings_ack_json",
]
_AUDIT_COLS = ["timestamp", "event_type", "operator", "target", "old_json", "new_json", "reason"]


def _rows_to_csv_bytes(cols: list[str], rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")


def export_runs(
    store: LabStore,
    run_ids: list[str],
    out_path: str | os.PathLike[str],
    fmt: str = "xlsx",
    selected_items: list[str] | None = None,
    include_waveforms: bool = True,
    include_children: bool = True,
) -> Path:
    """선택된 회차·항목들을 다중 시트 .xlsx, CSV 폴더, 또는 CSV ZIP으로 내보낸다."""
    fmt_l = fmt.lower()
    if fmt_l not in ("xlsx", "csv", "csv-zip"):
        raise ValueError(f"지원하지 않는 내보내기 형식: {fmt} (xlsx / csv / csv-zip)")

    resolved_ids = _expand_run_ids(store, run_ids, include_children=include_children)
    summary_rows, tables, audit_rows = _collect_tables(
        store, resolved_ids, selected_items=selected_items, include_waveforms=include_waveforms
    )
    out = Path(out_path)

    if fmt_l == "xlsx":
        try:
            import openpyxl
        except ImportError as e:
            raise RuntimeError("xlsx 내보내기에 openpyxl이 필요함 — pip install openpyxl") from e
        out.parent.mkdir(parents=True, exist_ok=True)
        wb = openpyxl.Workbook()
        used: set[str] = set()
        ws = wb.active
        ws.title = _sheet_name("Summary", used)
        ws.append(_SUMMARY_COLS)
        for r in summary_rows:
            ws.append(r)
        for label, cols, rows in tables:
            tws = wb.create_sheet(title=_sheet_name(label, used))
            tws.append(cols)
            for r in rows:
                tws.append(r)
        if audit_rows:
            aws = wb.create_sheet(title=_sheet_name("Audit", used))
            aws.append(_AUDIT_COLS)
            for r in audit_rows:
                aws.append(r)
        wb.save(str(out))
        return out

    if fmt_l == "csv":
        out.mkdir(parents=True, exist_ok=True)
        (out / "summary.csv").write_bytes(_rows_to_csv_bytes(_SUMMARY_COLS, summary_rows))
        for label, cols, rows in tables:
            (out / f"{_file_name(label)}.csv").write_bytes(_rows_to_csv_bytes(cols, rows))
        if audit_rows:
            (out / "audit.csv").write_bytes(_rows_to_csv_bytes(_AUDIT_COLS, audit_rows))
        return out

    # csv-zip
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(str(out), "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("summary.csv", _rows_to_csv_bytes(_SUMMARY_COLS, summary_rows))
        used_names: set[str] = set()
        for label, cols, rows in tables:
            base = _file_name(label)
            fname = f"{base}.csv"
            n = 1
            while fname in used_names:
                fname = f"{base}_{n}.csv"
                n += 1
            used_names.add(fname)
            zf.writestr(fname, _rows_to_csv_bytes(cols, rows))
        if audit_rows:
            zf.writestr("audit.csv", _rows_to_csv_bytes(_AUDIT_COLS, audit_rows))
    return out
