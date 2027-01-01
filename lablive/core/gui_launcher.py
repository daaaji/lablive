"""lablive 범용 계측 플랫폼 GUI 런처 (Tkinter / ttk).

4개 탭:
  - 벤치(Bench): 버스 스캔, bench.yaml 저장, auto/manual 바인딩, 드라이버 목록
  - 레시피 실행(Run): 파라미터 폼 자동 생성, 2단계 안전 배너·확인 체크, 실행/중단, 실시간 로그
  - 데이터 탐색(Data): 부모→자식 회차·시계열·파형 트리(☑/☐ 체크), 미리보기, 다중 시트 내보내기
  - 상한 / 감사 로그(Limits): limits.json 조회, 관리자 PIN 설정·변경, 상한 수정 모달, 감사 로그
"""
from __future__ import annotations

import json
import os
import queue
import threading
import tkinter as tk
from types import SimpleNamespace
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any

from .. import __version__, config
from .bench import SIM_DEVICES, emergency_shutdown, load_bench, save_bench, scan_all_buses
from .driver import DriverRegistry, run_status_label, safe_off_status_label
from .identity import address_key, manual_ids
from .export import export_runs
from .recipe import Recipe, RecipeRegistry, RecipeRunner, RunAbortedError, coerce_param
from .safety import LimitsStore, SafetyGate, SafetyReport
from .store import LabStore

ROLE_ALIAS = {
    "source_meter": "smu",
    "optical_detector": "detector",
    "pulse_generator": "pulser",
    "oscilloscope": "scope",
}


class BenchTab(ttk.Frame):
    def __init__(self, parent: ttk.Notebook, app: PlatformApp):
        super().__init__(parent, padding=8)
        self.app = app
        self._scan_hits: dict[str, dict[str, Any]] = {}

        top = ttk.Frame(self)
        top.pack(fill="x", pady=(0, 6))
        ttk.Button(top, text="전체 버스 스캔", command=self.scan).pack(side="left")
        ttk.Button(top, text="bench.yaml 저장", command=self.save).pack(side="left", padx=(6, 0))
        ttk.Label(top, text="바인딩 모드:").pack(side="left", padx=(16, 4))
        self.mode_var = tk.StringVar(value=str(load_bench(app.bench_path).get("mode") or "auto"))
        ttk.Radiobutton(top, text="자동 (auto)", variable=self.mode_var, value="auto").pack(side="left")
        ttk.Radiobutton(top, text="수동 (manual)", variable=self.mode_var, value="manual").pack(side="left", padx=(6, 0))
        self.status_lbl = ttk.Label(top, text="", foreground="#444")
        self.status_lbl.pack(side="right")

        # 장비 테이블
        dev_lf = ttk.LabelFrame(self, text="벤치 장비 (bench.yaml / 스캔 결과)", padding=6)
        dev_lf.pack(fill="both", expand=True, pady=(0, 6))
        cols = ("alias", "driver", "address", "transport", "idn", "physical_id")
        self.dev_tree = ttk.Treeview(dev_lf, columns=cols, show="headings", height=7)
        for c, label, w in (
            ("alias", "별칭", 90),
            ("driver", "드라이버", 150),
            ("address", "주소", 240),
            ("transport", "버스", 70),
            ("idn", "IDN / 비고", 260),
            ("physical_id", "확인한 장비 ID", 120),
        ):
            self.dev_tree.heading(c, text=label)
            self.dev_tree.column(c, width=w, anchor="w")
        self.dev_tree.pack(fill="both", expand=True)
        self.dev_tree.bind("<<TreeviewSelect>>", self._on_dev_select)

        # 수동 추가/수정
        edit = ttk.Frame(dev_lf)
        edit.pack(fill="x", pady=(6, 0))
        ttk.Label(edit, text="별칭:").pack(side="left")
        self.alias_var = tk.StringVar()
        ttk.Entry(edit, textvariable=self.alias_var, width=12).pack(side="left", padx=(3, 8))
        ttk.Label(edit, text="드라이버:").pack(side="left")
        self.drv_var = tk.StringVar()
        drv_names = sorted(s.name for s in app.drv_reg.list())
        ttk.Combobox(edit, textvariable=self.drv_var, values=drv_names, width=18, state="readonly").pack(
            side="left", padx=(3, 8)
        )
        ttk.Label(edit, text="주소:").pack(side="left")
        self.addr_var = tk.StringVar()
        ttk.Entry(edit, textvariable=self.addr_var, width=28).pack(side="left", padx=(3, 8))
        ttk.Label(edit, text="확인한 장비 ID:").pack(side="left")
        self.physical_var = tk.StringVar()
        ttk.Entry(edit, textvariable=self.physical_var, width=14).pack(side="left", padx=(3, 8))
        ttk.Button(edit, text="추가/수정", command=self.add_or_update).pack(side="left")
        ttk.Button(edit, text="삭제", command=self.remove_selected).pack(side="left", padx=(4, 0))

        # 드라이버 목록
        drv_lf = ttk.LabelFrame(self, text="로드된 드라이버 (내장 + <home>/drivers)", padding=6)
        drv_lf.pack(fill="both", expand=False)
        dcols = ("name", "roles", "bus", "source")
        self.drv_tree = ttk.Treeview(drv_lf, columns=dcols, show="headings", height=5)
        for c, label, w in (
            ("name", "드라이버", 160),
            ("roles", "역할 (Capability)", 220),
            ("bus", "전송", 120),
            ("source", "출처", 80),
        ):
            self.drv_tree.heading(c, text=label)
            self.drv_tree.column(c, width=w, anchor="w")
        self.drv_tree.pack(fill="x")

        self.refresh_drivers()
        self.load_from_bench()

    def refresh_drivers(self) -> None:
        self.drv_tree.delete(*self.drv_tree.get_children())
        for s in self.app.drv_reg.list():
            self.drv_tree.insert(
                "",
                "end",
                values=(s.name, ", ".join(s.roles), ", ".join(s.transports), "사용자" if s.is_user else "내장"),
            )

    def load_from_bench(self) -> None:
        bench = load_bench(self.app.bench_path)
        self.mode_var.set(str(bench.get("mode") or "auto"))
        self.dev_tree.delete(*self.dev_tree.get_children())
        for alias, entry in (bench.get("devices") or {}).items():
            if isinstance(entry, dict):
                drv = str(entry.get("driver") or "")
                addr = str(entry.get("address") or "")
                self.dev_tree.insert("", "end", iid=alias, values=(
                    alias, drv, addr, "-", "bench.yaml", entry.get("physical_id") or "",
                ))
        self.status_lbl.config(text=f"bench.yaml 로드됨 ({len(self.dev_tree.get_children())}대)")

    def scan(self) -> None:
        self.status_lbl.config(text="스캔 중...")

        def _worker() -> None:
            warns: list[str] = []
            try:
                hits = scan_all_buses(self.app.drv_reg, sim=self.app.sim, warn=warns.append)
                self.app.post_ui(lambda: self._apply_scan_hits(hits, warns))
            except Exception as e:  # noqa: BLE001
                self.app.post_ui(lambda err=e: self.status_lbl.config(text=f"스캔 오류: {err}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_scan_hits(self, hits: list[dict[str, Any]], warns: list[str]) -> None:
        confirmed = manual_ids(load_bench(self.app.bench_path).get("devices") or {})
        self._scan_hits.clear()
        self.dev_tree.delete(*self.dev_tree.get_children())
        for h in hits:
            drv = h.get("driver") or ""
            roles = h.get("roles") or []
            alias = ROLE_ALIAS.get(roles[0] if roles else "", drv or h["address"])
            # 중복 별칭 방지
            base = alias
            idx = 2
            while alias in self._scan_hits:
                alias = f"{base}{idx}"
                idx += 1
            self._scan_hits[alias] = h
            self.dev_tree.insert(
                "",
                "end",
                iid=alias,
                values=(alias, drv or "-", h["address"], h["transport"], h.get("idn", ""),
                        confirmed.get((drv, address_key(h["address"])), "")),
            )
        msg = f"스캔 완료: {len(hits)}대 감지"
        if warns:
            msg += f" (경고 {len(warns)}건)"
        self.status_lbl.config(text=msg)

    def _on_dev_select(self, _evt=None) -> None:
        sel = self.dev_tree.selection()
        if not sel:
            return
        vals = self.dev_tree.item(sel[0], "values")
        if vals:
            self.alias_var.set(vals[0])
            if vals[1] and vals[1] != "-":
                self.drv_var.set(vals[1])
            self.addr_var.set(vals[2])
            self.physical_var.set(vals[5])

    def add_or_update(self) -> None:
        alias = self.alias_var.get().strip()
        drv = self.drv_var.get().strip()
        addr = self.addr_var.get().strip()
        if not alias or not drv or not addr:
            messagebox.showwarning("입력 부족", "별칭, 드라이버, 주소를 모두 입력하세요.", parent=self)
            return
        values = (alias, drv, addr, "-", "수동 입력", self.physical_var.get().strip())
        if self.dev_tree.exists(alias):
            self.dev_tree.item(alias, values=values)
        else:
            self.dev_tree.insert("", "end", iid=alias, values=values)
        self.app.run_tab.evaluate_safety_preview()

    def remove_selected(self) -> None:
        for iid in self.dev_tree.selection():
            self.dev_tree.delete(iid)
        self.app.run_tab.evaluate_safety_preview()

    def save(self) -> None:
        devs: dict[str, dict[str, str]] = {}
        for iid in self.dev_tree.get_children():
            vals = self.dev_tree.item(iid, "values")
            if vals[1] and vals[1] != "-":
                devs[vals[0]] = {"driver": vals[1], "address": vals[2]}
                if vals[5]:
                    devs[vals[0]]["physical_id"] = vals[5]
        try:
            manual_ids(devs)
        except RuntimeError as exc:
            messagebox.showwarning("장비 ID 확인", str(exc), parent=self)
            return
        data = {"mode": self.mode_var.get(), "devices": devs}
        save_bench(self.app.bench_path, data)
        self.status_lbl.config(text=f"저장됨: {self.app.bench_path}")
        self.app.run_tab.evaluate_safety_preview()


class RunTab(ttk.Frame):
    def __init__(self, parent: ttk.Notebook, app: PlatformApp):
        super().__init__(parent, padding=8)
        self.app = app
        self._param_vars: dict[str, tk.Variable] = {}
        self._param_specs: list[Any] = []
        self._current_recipe: Recipe | None = None
        self._abort_event: threading.Event | None = None
        self._active_runner: RecipeRunner | None = None
        self._running = False
        self._last_report = SafetyReport()

        # 레시피 선택
        sel_f = ttk.Frame(self)
        sel_f.pack(fill="x", pady=(0, 6))
        ttk.Label(sel_f, text="레시피:").pack(side="left")
        names = [r["name"] for r in app.rec_reg.list()]
        self.recipe_var = tk.StringVar(value=names[0] if names else "")
        self.recipe_cb = ttk.Combobox(sel_f, textvariable=self.recipe_var, values=names, width=22, state="readonly")
        self.recipe_cb.pack(side="left", padx=(4, 10))
        self.recipe_cb.bind("<<ComboboxSelected>>", lambda _e: self.rebuild_form())
        self.desc_lbl = ttk.Label(sel_f, text="", foreground="#333")
        self.desc_lbl.pack(side="left", fill="x", expand=True)

        # 파라미터 폼 + 메타
        mid = ttk.Frame(self)
        mid.pack(fill="x", pady=(0, 6))
        self.form_lf = ttk.LabelFrame(mid, text="파라미터", padding=6)
        self.form_lf.pack(side="left", fill="both", expand=True, padx=(0, 6))

        meta_lf = ttk.LabelFrame(mid, text="회차 정보", padding=6)
        meta_lf.pack(side="right", fill="y")
        ttk.Label(meta_lf, text="작업자:").grid(row=0, column=0, sticky="w", pady=2)
        self.operator_var = tk.StringVar(value=os.environ.get("USERNAME", ""))
        ttk.Entry(meta_lf, textvariable=self.operator_var, width=18).grid(row=0, column=1, pady=2)
        ttk.Label(meta_lf, text="메모:").grid(row=1, column=0, sticky="w", pady=2)
        self.note_var = tk.StringVar()
        ttk.Entry(meta_lf, textvariable=self.note_var, width=18).grid(row=1, column=1, pady=2)
        self.roles_lbl = ttk.Label(meta_lf, text="", foreground="#555", justify="left", wraplength=210)
        self.roles_lbl.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))

        # 2단계 안전 배너
        self.safety_frame = tk.Frame(self, bg="#e8f5e9", bd=1, relief="solid", padx=8, pady=6)
        self.safety_frame.pack(fill="x", pady=(0, 6))
        self.safety_lbl = tk.Label(
            self.safety_frame,
            text="안전 검증 대기",
            bg="#e8f5e9",
            fg="#1b5e20",
            justify="left",
            anchor="w",
        )
        self.safety_lbl.pack(fill="x")
        self.ack_var = tk.BooleanVar(value=False)
        self.ack_chk = ttk.Checkbutton(
            self.safety_frame,
            text="위 위험 내용을 숙지했습니다 (경고 기준 초과 실행 확인)",
            variable=self.ack_var,
            command=self._update_run_button,
        )

        # 실행 / 중단 버튼
        btn_f = ttk.Frame(self)
        btn_f.pack(fill="x", pady=(0, 6))
        self.run_btn = ttk.Button(btn_f, text="실행", command=self.start_run)
        self.run_btn.pack(side="left")
        self.stop_btn = ttk.Button(btn_f, text="중단", command=self.stop_run, state="disabled")
        self.stop_btn.pack(side="left", padx=(6, 0))
        self.run_state_lbl = ttk.Label(btn_f, text="대기", foreground="#444")
        self.run_state_lbl.pack(side="right")

        # 실시간 로그
        log_lf = ttk.LabelFrame(self, text="실행 로그", padding=4)
        log_lf.pack(fill="both", expand=True)
        self.log_text = scrolledtext.ScrolledText(log_lf, height=12, state="disabled", font=("Consolas", 9))
        self.log_text.pack(fill="both", expand=True)

        if names:
            self.rebuild_form()

    def rebuild_form(self) -> None:
        for child in self.form_lf.winfo_children():
            child.destroy()
        self._param_vars.clear()
        self._param_specs.clear()
        self.ack_var.set(False)
        name = self.recipe_var.get().strip()
        if not name:
            return
        recipe = self.app.rec_reg.create(name)
        self._current_recipe = recipe
        self.desc_lbl.config(text=recipe.description)
        roles_lines = []
        if recipe.required_roles:
            roles_lines.append("필수: " + ", ".join(f"{k}={v}" for k, v in recipe.required_roles.items()))
        if recipe.optional_roles:
            roles_lines.append("선택: " + ", ".join(f"{k}={v}" for k, v in recipe.optional_roles.items()))
        self.roles_lbl.config(text="\n".join(roles_lines) or "장비 역할 없음")

        self._param_specs = list(recipe.params)
        if not self._param_specs:
            ttk.Label(self.form_lf, text="(설정 파라미터 없음)", foreground="#666").grid(row=0, column=0, sticky="w")
        for r_idx, p in enumerate(self._param_specs):
            unit_txt = f" ({p.unit})" if p.unit else ""
            ttk.Label(self.form_lf, text=f"{p.name}{unit_txt}:").grid(row=r_idx, column=0, sticky="w", padx=(0, 6), pady=2)
            if p.type is bool:
                var: tk.Variable = tk.BooleanVar(value=bool(p.default))
                w = ttk.Checkbutton(self.form_lf, variable=var)
            elif p.choices:
                var = tk.StringVar(value=str(p.default))
                w = ttk.Combobox(
                    self.form_lf, textvariable=var, values=[str(c) for c in p.choices], width=14, state="readonly"
                )
            else:
                var = tk.StringVar(value="" if p.default is None else str(p.default))
                w = ttk.Entry(self.form_lf, textvariable=var, width=16)
            w.grid(row=r_idx, column=1, sticky="w", pady=2)
            ttk.Label(self.form_lf, text=p.help, foreground="#666").grid(row=r_idx, column=2, sticky="w", padx=(8, 0))
            var.trace_add("write", lambda *_a: self.evaluate_safety_preview())
            self._param_vars[p.name] = var

        self.evaluate_safety_preview()

    def _collect_raw_params(self) -> dict[str, Any]:
        return {k: v.get() for k, v in self._param_vars.items()}

    def _stub_devices_for_safety(self, recipe: Recipe) -> dict[str, Any]:
        """하드웨어를 열지 않고 safety_checks()를 평가하기 위한 가벼운 드라이버 스텁."""
        bench_devs = load_bench(self.app.bench_path).get("devices") or {}
        stubs: dict[str, Any] = {}
        all_roles = {**recipe.required_roles, **recipe.optional_roles}
        for alias, role in all_roles.items():
            drv_name = ""
            if isinstance(bench_devs.get(alias), dict):
                drv_name = str(bench_devs[alias].get("driver") or "")
            if not drv_name and self.app.sim:
                for sd in SIM_DEVICES:
                    if sd["driver"]:
                        spec = self.app.drv_reg.get(sd["driver"])
                        if role in spec.roles:
                            drv_name = spec.name
                            break
            if not drv_name:
                candidates = self.app.drv_reg.by_role(role)
                if candidates:
                    drv_name = candidates[0].name
            if drv_name:
                spec = self.app.drv_reg.get(drv_name)
                stubs[alias] = SimpleNamespace(spec=spec)
        return stubs

    def evaluate_safety_preview(self) -> SafetyReport:
        recipe = self._current_recipe
        if recipe is None:
            return SafetyReport()
        try:
            params = {p.name: coerce_param(p, self._param_vars[p.name].get()) for p in self._param_specs}
            stubs = self._stub_devices_for_safety(recipe)
            # 필수 역할이 모두 채워진 경우에만 안전 평가
            if all(alias in stubs for alias in recipe.required_roles):
                checks = recipe.safety_checks(params, stubs)
                report = SafetyGate.evaluate(checks, self.app.limits.data)
            else:
                report = SafetyReport()
        except Exception as e:  # noqa: BLE001
            self._set_banner("#ffebee", "#b71c1c", f"파라미터 오류: {e}", show_ack=False)
            self._last_report = SafetyReport()
            self.run_btn.config(state="disabled")
            return self._last_report

        self._last_report = report
        if report.hard_violations:
            msg = "절대 상한 초과 — 실행 차단됨 (체크로 우회 불가):\n" + "\n".join(
                f"  • {v.message()}" for v in report.hard_violations
            )
            self._set_banner("#ffebee", "#b71c1c", msg, show_ack=False)
        elif report.warnings:
            msg = "경고 기준 초과 — 아래 확인 체크 후 실행 가능:\n" + "\n".join(
                f"  • {w.message()}" for w in report.warnings
            )
            self._set_banner("#fff8e1", "#e65100", msg, show_ack=True)
        else:
            self._set_banner("#e8f5e9", "#1b5e20", "안전 범위 내", show_ack=False)
            self.ack_var.set(False)
        self._update_run_button()
        return report

    def _set_banner(self, bg: str, fg: str, text: str, show_ack: bool) -> None:
        self.safety_frame.config(bg=bg)
        self.safety_lbl.config(bg=bg, fg=fg, text=text)
        if show_ack:
            if not self.ack_chk.winfo_ismapped():
                self.ack_chk.pack(anchor="w", pady=(4, 0))
        else:
            if self.ack_chk.winfo_ismapped():
                self.ack_chk.pack_forget()

    def _update_run_button(self) -> None:
        if self._running or self._current_recipe is None:
            self.run_btn.config(state="disabled")
            return
        if self._last_report.hard_violations:
            self.run_btn.config(state="disabled")
            return
        if self._last_report.warnings and not self.ack_var.get():
            self.run_btn.config(state="disabled")
            return
        self.run_btn.config(state="normal")

    def append_log(self, msg: str) -> None:
        self.log_text.config(state="normal")
        self.log_text.insert("end", str(msg) + "\n")
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def _ask_user_from_worker(self, message: str) -> bool:
        ev = threading.Event()
        holder: list[bool] = [False]

        def _ask() -> None:
            holder[0] = bool(messagebox.askyesno("사용자 확인 필요", message, parent=self))
            ev.set()

        self.app.post_ui(_ask)
        ev.wait()
        return holder[0]

    def start_run(self) -> None:
        if self._running or self._current_recipe is None:
            return
        report = self.evaluate_safety_preview()
        if report.hard_violations:
            return
        if report.warnings and not self.ack_var.get():
            return

        recipe = self.app.rec_reg.create(self._current_recipe.name)
        raw_params = self._collect_raw_params()
        operator = self.operator_var.get().strip()
        note = self.note_var.get().strip()
        ack = bool(self.ack_var.get())
        mode = self.app.bench_tab.mode_var.get()

        self._abort_event = threading.Event()
        self._running = True
        self.run_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.run_state_lbl.config(text="실행 중...")
        self.append_log(f"=== [{recipe.name}] 실행 시작 (sim={self.app.sim}) ===")

        runner = RecipeRunner(
            self.app.drv_reg,
            self.app.store,
            self.app.limits,
            self.app.bench_path,
            log=lambda line: self.app.post_ui(lambda s=str(line): self.append_log(s)),
        )
        self._active_runner = runner

        def _worker() -> None:
            try:
                run_id, summary, status = runner.execute(
                    recipe=recipe,
                    raw_params=raw_params,
                    mode=mode,
                    operator=operator,
                    note=note,
                    ack_warnings=ack,
                    sim=self.app.sim,
                    recipe_registry=self.app.rec_reg,
                    abort_event=self._abort_event,
                    prompt_callback=self._ask_user_from_worker,
                )
                label = run_status_label(status.upper(), summary)
                self.app.post_ui(
                    lambda: self._on_run_done(f"[{label}] {run_id}\n요약: {json.dumps(summary, ensure_ascii=False)}", label)
                )
            except Exception as e:  # noqa: BLE001
                status = "ABORTED" if isinstance(e, RunAbortedError) else "FAILED"
                label = run_status_label(status, {"shutdown": runner.last_shutdown})
                message = f"[{label}] {type(e).__name__}: {e}"
                self.app.post_ui(lambda: self._on_run_done(message, label))
            finally:
                self._active_runner = None

        threading.Thread(target=_worker, daemon=True).start()

    def stop_run(self) -> None:
        if self._abort_event is not None:
            self._abort_event.set()
            self.run_state_lbl.config(text="중단 요청됨...")
            self.append_log("!! 중단 요청됨 (abort_event) — 현재 단계 종료 후 safe_off 수행 !!")

    def _on_run_done(self, msg: str, status: str) -> None:
        self._running = False
        self._abort_event = None
        self.stop_btn.config(state="disabled")
        self.run_state_lbl.config(text=status)
        self.append_log(msg)
        self._update_run_button()
        self.app.data_tab.refresh()
        self.app.limits_tab.refresh()


class DataTab(ttk.Frame):
    def __init__(self, parent: ttk.Notebook, app: PlatformApp):
        super().__init__(parent, padding=8)
        self.app = app
        self._checked: set[str] = set()
        self._meta: dict[str, dict[str, Any]] = {}

        top = ttk.Frame(self)
        top.pack(fill="x", pady=(0, 6))
        ttk.Button(top, text="새로고침", command=self.refresh).pack(side="left")
        ttk.Label(top, text="형식:").pack(side="left", padx=(14, 4))
        self.fmt_var = tk.StringVar(value="xlsx")
        ttk.Combobox(top, textvariable=self.fmt_var, values=("xlsx", "csv", "csv-zip"), width=10, state="readonly").pack(
            side="left"
        )
        self.wf_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="파형 포함", variable=self.wf_var).pack(side="left", padx=(10, 0))
        ttk.Button(top, text="선택 항목 내보내기", command=self.export_selected).pack(side="right")

        pane = ttk.PanedWindow(self, orient="horizontal")
        pane.pack(fill="both", expand=True)

        left = ttk.Frame(pane)
        pane.add(left, weight=3)
        self.tree = ttk.Treeview(left, columns=("kind", "info"), show="tree headings")
        self.tree.heading("#0", text="회차 / 항목 (클릭·Space 체크)")
        self.tree.heading("kind", text="종류")
        self.tree.heading("info", text="상태 / 요약")
        self.tree.column("#0", width=330)
        self.tree.column("kind", width=80, anchor="center")
        self.tree.column("info", width=220, anchor="w")
        vsb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<ButtonRelease-1>", self._on_click)
        self.tree.bind("<space>", self._on_space)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        right = ttk.LabelFrame(pane, text="미리보기", padding=4)
        pane.add(right, weight=2)
        self.preview = scrolledtext.ScrolledText(right, state="disabled", font=("Consolas", 9), width=42)
        self.preview.pack(fill="both", expand=True)

        self.refresh()

    def _label_with_box(self, iid: str, raw: str) -> str:
        return f"{'☑' if iid in self._checked else '☐'} {raw}"

    def refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self._meta.clear()
        self._checked.clear()

        runs = self.app.store.list_runs(limit=100)
        by_parent: dict[str | None, list[dict[str, Any]]] = {}
        run_ids = {r["id"] for r in runs}
        for r in runs:
            p = r.get("parent_run_id")
            key = p if p in run_ids else None
            by_parent.setdefault(key, []).append(r)

        def _insert_run(parent_iid: str, run: dict[str, Any]) -> None:
            rid = run["id"]
            iid = f"run:{rid}"
            conds = run.get("conditions") or {}
            cond_txt = f" [{conds}]" if conds else ""
            raw = f"{rid}{cond_txt}"
            self._meta[iid] = {"type": "run", "run_id": rid, "raw": raw, "run": run}
            self.tree.insert(
                parent_iid,
                "end",
                iid=iid,
                text=self._label_with_box(iid, raw),
                values=(run["recipe"], run_status_label(run["status"], run.get("summary") or {})),
                open=parent_iid == "",
            )
            for s in self.app.store.get_series(rid):
                s_iid = f"item:{rid}:{s['name']}"
                s_raw = s["name"]
                self._meta[s_iid] = {"type": "series", "run_id": rid, "name": s["name"], "raw": s_raw, "data": s}
                self.tree.insert(
                    iid,
                    "end",
                    iid=s_iid,
                    text=self._label_with_box(s_iid, s_raw),
                    values=("시계열", f"{len(s['rows'])}행"),
                )
            for wf in self.app.store.get_waveforms(rid, include_data=False):
                w_iid = f"item:{rid}:{wf['name']}"
                w_raw = wf["name"]
                self._meta[w_iid] = {"type": "waveform", "run_id": rid, "name": wf["name"], "raw": w_raw, "data": wf}
                self.tree.insert(
                    iid,
                    "end",
                    iid=w_iid,
                    text=self._label_with_box(w_iid, w_raw),
                    values=("파형", f"{wf['n_points']}점"),
                )
            children = sorted(by_parent.get(rid, []), key=lambda x: (x.get("step_index") or 0, x["started_at"]))
            for ch in children:
                _insert_run(iid, ch)

        for r in by_parent.get(None, []):
            _insert_run("", r)

    def toggle_item(self, iid: str) -> None:
        if iid not in self._meta:
            return
        new_state = iid not in self._checked

        def _set_rec(node: str, checked: bool) -> None:
            if checked:
                self._checked.add(node)
            else:
                self._checked.discard(node)
            meta = self._meta.get(node)
            if meta:
                self.tree.item(node, text=self._label_with_box(node, meta["raw"]))
            for ch in self.tree.get_children(node):
                _set_rec(ch, checked)

        _set_rec(iid, new_state)

    def _on_click(self, event) -> None:
        row = self.tree.identify_row(event.y)
        col = self.tree.identify_column(event.x)
        if row and col == "#0":
            elem = self.tree.identify_element(event.x, event.y)
            if "indicator" not in str(elem):
                self.toggle_item(row)

    def _on_space(self, _event=None) -> str:
        for iid in self.tree.selection():
            self.toggle_item(iid)
        return "break"

    def _on_select(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        meta = self._meta.get(sel[0])
        if not meta:
            return
        if meta["type"] == "run":
            txt = json.dumps(meta["run"], ensure_ascii=False, indent=2)
        elif meta["type"] == "series":
            s = meta["data"]
            lines = [f"시계열: {s['name']} ({len(s['rows'])}행)", "열: " + ", ".join(s["columns"]), ""]
            for row in s["rows"][:30]:
                lines.append(", ".join(str(x) for x in row))
            if len(s["rows"]) > 30:
                lines.append(f"... (+{len(s['rows']) - 30}행)")
            txt = "\n".join(lines)
        else:
            wf = meta["data"]
            txt = json.dumps(wf, ensure_ascii=False, indent=2)
        self.preview.config(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", txt)
        self.preview.config(state="disabled")

    def collect_export_selection(self) -> tuple[list[str], list[str] | None, bool]:
        """체크된 노드에서 (run_ids, selected_items, include_children)을 추출."""
        run_ids: list[str] = []
        selected_items: list[str] = []
        seen_runs: set[str] = set()
        for iid in sorted(self._checked):
            meta = self._meta[iid]
            rid = meta["run_id"]
            if rid not in seen_runs:
                seen_runs.add(rid)
                run_ids.append(rid)
            if meta["type"] in ("series", "waveform"):
                selected_items.append(f"{rid}:{meta['name']}")
        if not run_ids:
            return [], None, True
        return run_ids, (selected_items or None), False

    def export_selected(self) -> None:
        run_ids, selected_items, include_children = self.collect_export_selection()
        if not run_ids:
            messagebox.showinfo("선택 없음", "내보낼 회차 또는 항목을 ☑ 체크하세요.", parent=self)
            return
        fmt = self.fmt_var.get()
        if fmt == "csv":
            out = filedialog.askdirectory(title="CSV 저장 폴더 선택", parent=self)
        elif fmt == "csv-zip":
            out = filedialog.asksaveasfilename(
                title="CSV ZIP 저장", defaultextension=".zip", filetypes=[("ZIP", "*.zip")], parent=self
            )
        else:
            out = filedialog.asksaveasfilename(
                title="Excel 저장", defaultextension=".xlsx", filetypes=[("Excel", "*.xlsx")], parent=self
            )
        if not out:
            return
        try:
            saved = export_runs(
                self.app.store,
                run_ids,
                out,
                fmt=fmt,
                selected_items=selected_items,
                include_waveforms=bool(self.wf_var.get()),
                include_children=include_children,
            )
            messagebox.showinfo("내보내기 완료", str(saved), parent=self)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("내보내기 오류", str(e), parent=self)


class LimitsTab(ttk.Frame):
    def __init__(self, parent: ttk.Notebook, app: PlatformApp):
        super().__init__(parent, padding=8)
        self.app = app

        top = ttk.Frame(self)
        top.pack(fill="x", pady=(0, 6))
        self.pin_lbl = ttk.Label(top, text="")
        self.pin_lbl.pack(side="left")
        ttk.Button(top, text="새로고침", command=self.refresh).pack(side="right")
        ttk.Button(top, text="상한 수정", command=self.open_edit_modal).pack(side="right", padx=(0, 6))
        ttk.Button(top, text="관리자 PIN 설정/변경", command=self.open_pin_modal).pack(side="right", padx=(0, 6))

        lim_lf = ttk.LabelFrame(self, text="장비별 안전 상한 (limits.json)", padding=6)
        lim_lf.pack(fill="both", expand=True, pady=(0, 6))
        self.lim_tree = ttk.Treeview(lim_lf, columns=("driver", "param", "warn", "hard", "unit"), show="headings", height=7)
        for c, label, w in (
            ("driver", "드라이버", 170),
            ("param", "파라미터", 160),
            ("warn", "경고 (warn)", 110),
            ("hard", "절대 (hard)", 110),
            ("unit", "단위", 70),
        ):
            self.lim_tree.heading(c, text=label)
            self.lim_tree.column(c, width=w, anchor="w")
        self.lim_tree.pack(fill="both", expand=True)

        log_lf = ttk.LabelFrame(self, text="감사 로그 (상한 변경 / 경고 확인 / ESTOP)", padding=6)
        log_lf.pack(fill="both", expand=True)
        self.log_tree = ttk.Treeview(
            log_lf,
            columns=("ts", "type", "op", "target", "old", "new", "reason"),
            show="headings",
            height=8,
        )
        for c, label, w in (
            ("ts", "시각", 130),
            ("type", "유형", 100),
            ("op", "작업자", 80),
            ("target", "대상", 180),
            ("old", "변경 전", 120),
            ("new", "변경 후", 120),
            ("reason", "사유", 160),
        ):
            self.log_tree.heading(c, text=label)
            self.log_tree.column(c, width=w, anchor="w")
        self.log_tree.pack(fill="both", expand=True)

        self.refresh()

    def refresh(self) -> None:
        self.pin_lbl.config(
            text=f"관리자 PIN: {'설정됨' if self.app.limits.has_pin() else '미설정'}  |  파일: {self.app.limits.path}"
        )
        self.lim_tree.delete(*self.lim_tree.get_children())
        for drv, params in (self.app.limits.data.get("drivers") or {}).items():
            for pn, pv in params.items():
                self.lim_tree.insert(
                    "",
                    "end",
                    values=(drv, pn, pv.get("warn"), pv.get("hard"), pv.get("unit", "")),
                )
        self.log_tree.delete(*self.log_tree.get_children())
        for lg in self.app.store.list_audit_logs(limit=100):
            self.log_tree.insert(
                "",
                "end",
                values=(
                    lg["timestamp"],
                    lg["event_type"],
                    lg["operator"] or "",
                    lg["target"] or "",
                    json.dumps(lg["old"], ensure_ascii=False) if lg["old"] is not None else "",
                    json.dumps(lg["new"], ensure_ascii=False) if lg["new"] is not None else "",
                    lg["reason"] or "",
                ),
            )

    def open_pin_modal(self) -> None:
        win = tk.Toplevel(self)
        win.title("관리자 PIN 설정/변경")
        win.transient(self.winfo_toplevel())
        win.grab_set()
        has_pin = self.app.limits.has_pin()
        old_v = tk.StringVar()
        new_v = tk.StringVar()
        op_v = tk.StringVar(value=os.environ.get("USERNAME", "admin"))
        rsn_v = tk.StringVar(value="PIN 설정")
        row = 0
        if has_pin:
            ttk.Label(win, text="기존 PIN:").grid(row=row, column=0, sticky="w", padx=8, pady=4)
            ttk.Entry(win, textvariable=old_v, show="*", width=22).grid(row=row, column=1, padx=8, pady=4)
            row += 1
        ttk.Label(win, text="새 PIN (4자 이상):").grid(row=row, column=0, sticky="w", padx=8, pady=4)
        ttk.Entry(win, textvariable=new_v, show="*", width=22).grid(row=row, column=1, padx=8, pady=4)
        row += 1
        ttk.Label(win, text="작업자:").grid(row=row, column=0, sticky="w", padx=8, pady=4)
        ttk.Entry(win, textvariable=op_v, width=22).grid(row=row, column=1, padx=8, pady=4)
        row += 1
        ttk.Label(win, text="사유:").grid(row=row, column=0, sticky="w", padx=8, pady=4)
        ttk.Entry(win, textvariable=rsn_v, width=22).grid(row=row, column=1, padx=8, pady=4)
        row += 1

        def _save() -> None:
            try:
                self.app.limits.set_admin_pin(
                    new_v.get(),
                    old_pin=old_v.get() if has_pin else None,
                    operator=op_v.get().strip(),
                    reason=rsn_v.get().strip(),
                    store=self.app.store,
                )
                self.refresh()
                win.destroy()
            except Exception as e:  # noqa: BLE001
                messagebox.showerror("PIN 오류", str(e), parent=win)

        ttk.Button(win, text="저장", command=_save).grid(row=row, column=0, columnspan=2, pady=8)

    def open_edit_modal(self) -> None:
        sel = self.lim_tree.selection()
        if not sel:
            messagebox.showinfo("선택 없음", "수정할 상한 항목을 선택하세요.", parent=self)
            return
        drv, pn, warn_v, hard_v, unit_v = self.lim_tree.item(sel[0], "values")
        win = tk.Toplevel(self)
        win.title(f"상한 수정 — {drv}.{pn}")
        win.transient(self.winfo_toplevel())
        win.grab_set()

        w_var = tk.StringVar(value=str(warn_v))
        h_var = tk.StringVar(value=str(hard_v))
        pin_var = tk.StringVar()
        op_var = tk.StringVar(value=os.environ.get("USERNAME", ""))
        rsn_var = tk.StringVar()

        for idx, (label, var, show) in enumerate(
            (
                (f"경고 (warn) [{unit_v}]:", w_var, ""),
                (f"절대 (hard) [{unit_v}]:", h_var, ""),
                ("관리자 PIN:", pin_var, "*"),
                ("변경자:", op_var, ""),
                ("변경 사유:", rsn_var, ""),
            )
        ):
            ttk.Label(win, text=label).grid(row=idx, column=0, sticky="w", padx=8, pady=4)
            ttk.Entry(win, textvariable=var, show=show, width=22).grid(row=idx, column=1, padx=8, pady=4)

        def _apply() -> None:
            try:
                self.app.limits.update_limit(
                    drv,
                    pn,
                    warn=float(w_var.get()),
                    hard=float(h_var.get()),
                    pin=pin_var.get(),
                    operator=op_var.get().strip(),
                    reason=rsn_var.get().strip(),
                    store=self.app.store,
                    unit=unit_v,
                )
                self.refresh()
                self.app.run_tab.evaluate_safety_preview()
                win.destroy()
            except Exception as e:  # noqa: BLE001
                messagebox.showerror("수정 오류", str(e), parent=win)

        ttk.Button(win, text="저장", command=_apply).grid(row=5, column=0, columnspan=2, pady=8)


class PlatformApp(tk.Tk):
    def __init__(self, home: str | None = None, sim: bool = False):
        super().__init__()
        self.sim = bool(sim)
        if home:
            config.set_home(home)
        elif sim:
            config.set_home(os.path.join(config.home(), "sim"))

        self.bench_path = config.bench_file()
        self.drv_reg = DriverRegistry().load_all(extra_dirs=(config.drivers_dir(),))
        self.rec_reg = RecipeRegistry().load_all(extra_dirs=(config.recipes_dir(),))
        self.store = LabStore(config.db_file())
        self.limits = LimitsStore(config.limits_file(), defaults=self.drv_reg.limits_defaults())

        self._ui_queue: queue.Queue[Any] = queue.Queue()
        self._after_id: str | None = None

        self.title(f"lablive 범용 계측 플랫폼 v{__version__}" + (" [SIM]" if self.sim else ""))
        self.geometry("1040x700")
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        # 상단 바
        bar = ttk.Frame(self, padding=(10, 6))
        bar.pack(fill="x")
        ttk.Label(bar, text="lablive", font=("", 13, "bold")).pack(side="left")
        ttk.Label(bar, text=f"  v{__version__}  |  데이터: {config.home()}", foreground="#555").pack(side="left")
        if self.sim:
            tk.Label(bar, text=" SIM 모드 ", bg="#1976d2", fg="white", font=("", 9, "bold")).pack(side="left", padx=8)
        tk.Button(
            bar,
            text="  비상 OFF (ESTOP)  ",
            bg="#c62828",
            fg="white",
            activebackground="#8e0000",
            activeforeground="white",
            font=("", 10, "bold"),
            relief="raised",
            command=self.trigger_estop,
        ).pack(side="right")

        # 탭
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.bench_tab = BenchTab(self.nb, self)
        self.run_tab = RunTab(self.nb, self)
        self.data_tab = DataTab(self.nb, self)
        self.limits_tab = LimitsTab(self.nb, self)
        self.nb.add(self.bench_tab, text="  벤치  ")
        self.nb.add(self.run_tab, text="  레시피 실행  ")
        self.nb.add(self.data_tab, text="  데이터 탐색  ")
        self.nb.add(self.limits_tab, text="  상한 / 감사 로그  ")

        self._poll_ui_queue()

    def post_ui(self, fn) -> None:
        self._ui_queue.put(fn)

    def _poll_ui_queue(self) -> None:
        while True:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        self._after_id = self.after(80, self._poll_ui_queue)

    def trigger_estop(self) -> None:
        self.run_tab.stop_run()
        runner = self.run_tab._active_runner
        request = runner.latch_emergency_stop() if runner is not None else None
        operator = self.run_tab.operator_var.get().strip() or "gui"
        self.run_tab.append_log("!! 비상 OFF (ESTOP) 실행 중 !!")

        def _worker() -> None:
            statuses = emergency_shutdown(self.drv_reg, self.sim, request)
            ok_all = all(st in ("verified_off", "passive") for _, _, st in statuses)
            results = [f"{name} @ {addr}: {safe_off_status_label(st)}" for name, addr, st in statuses]
            self.store.log_audit(
                event_type="estop",
                operator=operator,
                target="all",
                new_obj={"ok": ok_all},
                reason="GUI 비상 정지",
            )
            summary = "\n".join(results) if results else "감지된 출력 장비 없음"
            self.post_ui(lambda: self._on_estop_done(summary, ok_all))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_estop_done(self, summary: str, ok_all: bool) -> None:
        self.run_tab.append_log(f"ESTOP 결과:\n{summary}")
        self.limits_tab.refresh()
        if ok_all:
            messagebox.showinfo("ESTOP 완료", summary, parent=self)
        else:
            messagebox.showerror("ESTOP 경고", "일부 장비 OFF 확인 실패 — 전면 패널 확인!\n" + summary, parent=self)

    def on_close(self) -> None:
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except Exception:  # noqa: BLE001
                pass
            self._after_id = None
        self.destroy()


def run_platform_gui(home: str | None = None, sim: bool = False) -> None:
    app = PlatformApp(home=home, sim=sim)
    app.mainloop()
