"""lablive — 범용 계측 플랫폼 통합 CLI (Phase 1).

  lablive bench scan [--sim] [--save]         전체 물리 버스(GPIB/USB/RS-232) 읽기 전용 스캔
  lablive bench show                         현재 bench.yaml 구성 보기
  lablive bench set <alias> <driver> <addr>  수동 장비 바인딩 저장
  lablive drivers                            로드된 드라이버 목록 (내장 + <home>/drivers)
  lablive recipes                            로드된 레시피 목록 (내장 + <home>/recipes)
  lablive run <recipe> [옵션]                레시피 실행 (2단계 안전 확인 + SQLite 저장 + 자동 safe_off)
  lablive limits show                        장비별 경고/절대 상한 조회 (limits.json)
  lablive limits init-pin                    관리자 PIN/비밀번호 최초 설정 또는 변경
  lablive limits set <driver> <param> ...    관리자 PIN + 변경자/사유 입력 후 상한 수정 + 감사 로그
  lablive limits log [-n 20]                 상한 변경·경고 확인 감사 로그 조회
  lablive runs list [-n 20]                  SQLite(lablive.db) 회차 목록
  lablive runs show <run_id|latest|-1>       특정 회차 상세 및 하위 단계 조회
  lablive export <run_ids...> -o <out>       체크 항목 다중 시트 .xlsx / CSV 폴더 / CSV ZIP 내보내기
  lablive gui [--sim]                        범용 플랫폼 GUI 런처 실행
  lablive studio [--sim]                     PySide6/pyqtgraph 노드형 실시간 감시 스튜디오
  lablive estop [--sim]                      감지된 출력 장비 비상 OFF (별도 실행 중단 미보장)
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sqlite3
import sys

from .. import __version__, config
from ..core.bench import emergency_shutdown, load_bench, save_bench, scan_all_buses
from ..core.driver import SWITCHABLE_OUTPUT_ROLES, DriverRegistry, run_status_label
from ..core.estop import perform_estop
from ..core.identity import address_key, manual_ids
from ..core.export import export_runs
from ..core.recipe import RecipeRegistry, RecipeRunner
from ..core.safety import LimitsStore
from ..core.store import LabStore
from . import common


def _configure_home(args):
    common._utf8_console()
    if getattr(args, "home", None):
        config.set_home(args.home)
    if getattr(args, "sim", False) and not getattr(args, "home", None):
        config.set_home(os.path.join(config.home(), "sim"))


def _init_env(args):
    _configure_home(args)
    if args.cmd == "runs":
        # Historical records must be readable even with missing or broken plugins.
        return None, None, LabStore(config.db_file()), None
    drv_reg = DriverRegistry().load_all(extra_dirs=(config.drivers_dir(),))
    rec_reg = RecipeRegistry().load_all(extra_dirs=(config.recipes_dir(),))
    store = LabStore(config.db_file())
    limits = LimitsStore(config.limits_file(), defaults=drv_reg.limits_defaults())
    return drv_reg, rec_reg, store, limits


def _parse_kv(items: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"key=value 형식이 아님: {item}")
        k, v = item.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _prompt_warning_ack(messages: list[str]) -> bool:
    print("\n=== 안전 경고 (경고 기준 초과) ===")
    for m in messages:
        print("  - " + m)
    try:
        ans = input("위 위험 내용을 숙지하셨습니까? 계속하려면 'yes' 또는 'y' 입력: ").strip().lower()
    except EOFError:
        return False
    return ans in ("y", "yes", "예", "숙지")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="lablive", description=f"lablive 범용 계측 플랫폼 ({__version__})")
    ap.add_argument("--home", help="데이터 폴더 (기본: ~/.lablive.json 또는 ~/lablive_data)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    monitor = sub.add_parser("monitor", help="SQLite 측정 현황 읽기 전용 웹 모니터")
    monitor.add_argument("--sim", action="store_true", help="기본 데이터 폴더의 sim 하위 폴더 사용")
    monitor.add_argument("--bind", default="127.0.0.1", help="수신 IPv4 주소 (외부 주소는 TLS 필수)")
    monitor.add_argument("--port", type=int, default=8766)
    monitor.add_argument("--cert", help="TLS 인증서 체인 PEM 파일")
    monitor.add_argument("--key", help="TLS 개인 키 PEM 파일")

    reserve = sub.add_parser("reserve", help="공유 벤치 장비 예약 및 점유 조회")
    actions = reserve.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create", help="장비를 한 번에 예약")
    create.add_argument("--device", action="append", required=True, help="벤치 별칭 (여러 번 지정 가능)")
    create.add_argument("--operator", required=True, help="예약자 표시 이름")
    create.add_argument("--start", help="ISO 8601 시작 시각 (기본 현재, 시간대 생략 시 로컬)")
    create.add_argument("--minutes", type=int, default=60)
    cancel = actions.add_parser("cancel", help="예약 토큰으로 예약 취소")
    cancel.add_argument("id")
    listing = actions.add_parser("list", help="유효한 예약과 실행 점유 조회")
    for action in (create, listing, cancel):
        action.add_argument("--sim", action="store_true", help="모의 장비 전용")

    # bench
    p_bench = sub.add_parser("bench", help="벤치 장비 구성 및 자동/수동 바인딩")
    bsub = p_bench.add_subparsers(dest="bcmd", required=True)
    pb_scan = bsub.add_parser("scan", help="전체 버스(GPIB/USB/RS-232) 읽기 전용 스캔")
    pb_scan.add_argument("--sim", action="store_true")
    pb_scan.add_argument("--save", action="store_true", help="발견된 장비를 bench.yaml에 저장")
    bsub.add_parser("show", help="현재 bench.yaml 표시")
    pb_set = bsub.add_parser("set", help="수동 장비 바인딩 저장")
    pb_set.add_argument("alias")
    pb_set.add_argument("driver")
    pb_set.add_argument("address")
    pb_set.add_argument("--physical-id", help="실물 확인 후 지정한 장비 고유 ID (주소가 달라도 같은 장비에는 같은 값)")
    pb_set.add_argument("--mode", choices=("auto", "manual"), default=None)

    replay = sub.add_parser("fault-replay", help="가상 시계로 모의 장애와 재시작 검증")
    replay.add_argument("--sim", action="store_true", required=True)
    replay.add_argument("--at", type=int, default=4, help="장애 주입 포인트 번호 (1부터)")
    plan = replay.add_mutually_exclusive_group()
    plan.add_argument("--full", action="store_true", help="25,272점 전체 조합")
    plan.add_argument("--source", help="저장된 정상 가상 회차 ID 사용")

    pb_poll = sub.add_parser("poll-benchmark", help="모의 Hold 폴링 간격과 후처리 부하 비교")
    pb_poll.add_argument("--sim", action="store_true", required=True)
    pb_poll.add_argument("--period-ms", type=int, default=50)
    pb_poll.add_argument("--slots", type=int, default=120)

    # drivers / recipes
    sub.add_parser("drivers", help="로드된 드라이버 목록 (내장 + 사용자)")
    sub.add_parser("recipes", help="로드된 레시피 목록 (내장 + 사용자)")

    # run
    p_run = sub.add_parser("run", help="측정 레시피 실행")
    p_run.add_argument("recipe", help="레시피 이름 (lablive recipes 참고)")
    p_run.add_argument("--sim", action="store_true", help="시뮬레이터 모드")
    p_run.add_argument("--mode", choices=("auto", "manual"), default=None, help="장비 바인딩 방식")
    p_run.add_argument("--bind", action="append", default=[], help="역할 직접 지정 (alias=driver@addr 또는 alias=addr)")
    p_run.add_argument("--param", "-P", action="append", default=[], help="레시피 파라미터 (key=value)")
    p_run.add_argument("--operator", default="", help="실행자 이름")
    p_run.add_argument("--note", default="", help="회차 메모")
    p_run.add_argument("--ack-warnings", action="store_true", help="경고 기준 초과 내용을 숙지했음을 미리 확인")

    # limits
    p_lim = sub.add_parser("limits", help="2단계 안전 상한(limits.json) 및 관리자 PIN 잠금")
    lsub = p_lim.add_subparsers(dest="lcmd", required=True)
    lsub.add_parser("show", help="현재 경고/절대 상한 조회")
    pl_pin = lsub.add_parser("init-pin", help="관리자 PIN/비밀번호 설정 또는 변경")
    pl_pin.add_argument("--pin", help="새 PIN (생략 시 숨김 입력)")
    pl_pin.add_argument("--old-pin", help="기존 PIN (변경 시)")
    pl_pin.add_argument("--operator", default="admin")
    pl_pin.add_argument("--reason", default="PIN 설정")
    pl_set = lsub.add_parser("set", help="상한 수정 (관리자 PIN + 변경자 + 사유 필수)")
    pl_set.add_argument("driver")
    pl_set.add_argument("param")
    pl_set.add_argument("--warn", type=float, default=None)
    pl_set.add_argument("--hard", type=float, default=None)
    pl_set.add_argument("--unit", default=None)
    pl_set.add_argument("--operator", required=True)
    pl_set.add_argument("--reason", required=True)
    pl_set.add_argument("--pin", help="관리자 PIN (생략 시 숨김 입력)")
    pl_log = lsub.add_parser("log", help="감사 로그 조회 (상한 변경 / 경고 확인)")
    pl_log.add_argument("-n", type=int, default=20)

    # runs
    p_runs = sub.add_parser("runs", help="통합 SQLite(lablive.db) 회차 조회")
    rsub = p_runs.add_subparsers(dest="rcmd", required=True)
    pr_list = rsub.add_parser("list", help="최근 회차 목록")
    pr_list.add_argument("-n", type=int, default=20)
    pr_quality = rsub.add_parser("quality", help="포인트별 원시값과 품질 판정 근거 조회")
    pr_quality.add_argument("run_id")
    pr_quality.add_argument("--flagged", action="store_true", help="품질 플래그가 있는 포인트만 표시")
    pr_trace = rsub.add_parser("virtual-trace", help="가상 측정 요청·응답과 종료 순서 조회")
    pr_trace.add_argument("run_id")
    pr_trace.add_argument("--point", type=int, help="포인트 번호 (기본값은 장애 지점 또는 1)")
    pr_poll = rsub.add_parser("polling", help="저장된 폴링 비교 회차의 통계 조회")
    pr_poll.add_argument("run_id")
    pr_time = rsub.add_parser("timeline", help="저장된 Studio 실행 타임라인 조회")
    pr_time.add_argument("run_id")
    pr_show = rsub.add_parser("show", help="회차 상세 정보 조회 (latest / -1 지원)")
    pr_show.add_argument("run_id")
    pr_show.add_argument("--workflow-out", metavar="PATH", help="회차에 저장된 워크플로우 JSON 복사")

    # export
    p_exp = sub.add_parser("export", help="선택 항목 다중 시트 .xlsx / CSV 묶음 내보내기")
    p_exp.add_argument("run_ids", nargs="+", help="내보낼 run_id 목록 (latest / -1 지원)")
    p_exp.add_argument("-o", "--output", required=True, help="출력 경로 (.xlsx, 폴더, 또는 .zip)")
    p_exp.add_argument("--format", choices=("xlsx", "csv", "csv-zip"), default="xlsx")
    p_exp.add_argument("--items", default="", help="쉼표로 구분된 선택 항목 이름 (생략 시 전체)")
    p_exp.add_argument("--no-waveforms", action="store_true", help="대용량 파형 시트 제외")
    p_exp.add_argument("--no-children", action="store_true", help="하위 단계(자식 회차) 자동 포함 안 함")

    # gui
    p_gui = sub.add_parser("gui", help="범용 계측 플랫폼 GUI 런처 실행")
    p_gui.add_argument("--sim", action="store_true", help="시뮬레이터 모드")

    # studio
    p_st = sub.add_parser("studio", help="PySide6/pyqtgraph 노드형 실시간 감시 스튜디오")
    p_st.add_argument("--sim", action="store_true", help="시뮬레이터 모드")

    verify = sub.add_parser("verify", allow_abbrev=False, help="지정 장비 식별·출력 상태·연결 종료 검증")
    target = verify.add_mutually_exclusive_group(required=True)
    target.add_argument("--sim", action="store_true", help="내장 모의 장비")
    target.add_argument("--live", action="store_true", help="bench.yaml에 등록된 실장비")
    verify.add_argument("--device", action="append", default=[], help="벤치 별칭 (반복 가능)")
    verify.add_argument("--off", action="store_true", help="선택한 한 대의 출력 OFF 명령 및 상태 재조회")
    verify.add_argument("--out", help="검증 보고서 상위 폴더")

    # estop
    p_es = sub.add_parser("estop", help="감지된 출력 장비 비상 OFF",
                          description="장비 OFF만 확인합니다. 다른 프로세스의 중단과 재출력 방지는 보장하지 않습니다.")
    p_es.add_argument("--sim", action="store_true")

    return ap


def main(argv=None):
    ap = build_parser()
    a = ap.parse_args(argv)
    if a.cmd == "reserve":
        from ..core.reservations import command
        common._utf8_console()
        if a.home:
            config.set_home(a.home)
        elif a.sim:
            config.set_home(os.path.join(config.home(), "sim"))
        try:
            return command(a, config.bench_file())
        except (ValueError, RuntimeError, OverflowError, OSError, sqlite3.Error) as exc:
            print(f"예약 처리 실패 · {exc}", file=sys.stderr)
            return 1
    if a.cmd == "monitor":
        from ..core.monitor import serve

        common._utf8_console()
        if a.home:
            config.set_home(a.home)
        elif a.sim:
            config.set_home(os.path.join(config.home(), "sim"))
        if not os.path.isfile(config.db_file()):
            print("lablive.db가 없습니다. 측정에 사용한 --home 또는 --sim 설정을 확인하세요.", file=sys.stderr)
            return 1
        try:
            serve(config.db_file(), bind=a.bind, port=a.port, cert=a.cert, key=a.key)
        except (ValueError, OSError, sqlite3.Error) as exc:
            print(f"모니터 시작 실패 · {exc}", file=sys.stderr)
            return 1
        return 0
    if a.cmd == "verify":
        from ..core.verify import verify_bench
        if a.live and not a.device:
            ap.error("--live에는 --device 별칭이 필요합니다")
        if a.off and len(a.device) != 1:
            ap.error("--off에는 --device 한 대를 지정하세요")
        common._utf8_console()
        if a.home:
            config.set_home(a.home)
        bench_path = (os.path.join(config.home(), "sim", "bench.yaml")
                      if a.sim and not a.home else config.bench_file())
        return verify_bench(sim=a.sim, aliases=a.device, off=a.off, out=a.out, bench_path=bench_path)
    if a.cmd == "fault-replay":
        from ..core.fault_replay import run_suite
        common._utf8_console()
        config.set_home(a.home or os.path.join(config.home(), "sim"))
        try:
            report = run_suite(LabStore(config.db_file()), full=a.full, at=a.at, source=a.source)
        except (KeyError, RuntimeError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["passed"] else 1
    if a.cmd == "poll-benchmark":
        from ..core.poll_benchmark import compare_polling
        common._utf8_console()
        config.set_home(a.home or os.path.join(config.home(), "sim"))
        try:
            runs = compare_polling(LabStore(config.db_file()), config.limits_file(), config.bench_file(),
                                   period_ms=a.period_ms, slots=a.slots)
        except (RuntimeError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps(runs, ensure_ascii=False, indent=2))
        return 0
    if a.cmd == "estop":
        _configure_home(a)
        registry_error = None
        try:
            registry = DriverRegistry().load_all(extra_dirs=(os.path.join(config.home(), "drivers"),))
        except Exception as exc:
            registry_error = str(exc)
            registry = DriverRegistry().load_all()
        report = perform_estop(
            emergency_shutdown, registry, a.sim, None, bench_path=config.bench_file(),
            store_factory=lambda: LabStore(config.db_file()), operator="cli", registry_error=registry_error)
        print(report.summary)
        return 0 if report.ok else 1

    drv_reg, rec_reg, store, limits = _init_env(a)

    if a.cmd == "bench":
        bench_path = config.bench_file()
        if a.bcmd == "scan":
            hits = scan_all_buses(drv_reg, sim=a.sim, warn=print)
            if not hits:
                print("감지된 장비 없음")
                return 1
            for h in hits:
                print(
                    f"{h['address']:40s} [{h['transport']:5s}] "
                    f"{(h.get('driver') or '-'):18s} {h.get('idn', '')}"
                )
            if a.save:
                bench = load_bench(bench_path)
                devs = bench.setdefault("devices", {})
                confirmed = manual_ids(devs)
                # 같은 역할이 여러 대(예: 2400 2대 @ GPIB 23, 24)면 smu, smu2, ... 로 모두 저장
                role_alias_map = {
                    "source_meter": "smu",
                    "optical_detector": "detector",
                    "pulse_generator": "pulser",
                    "oscilloscope": "scope",
                    "impedance_analyzer": "lcr",
                }
                assigned: set[str] = set()
                for h in hits:
                    if h.get("driver"):
                        roles = h.get("roles") or []
                        base = role_alias_map.get(roles[0] if roles else "", h["driver"])
                        alias = base
                        idx = 2
                        while alias in assigned:
                            alias = f"{base}{idx}"
                            idx += 1
                        assigned.add(alias)
                        devs[alias] = {"driver": h["driver"], "address": h["address"]}
                        physical = confirmed.get((h["driver"], address_key(h["address"])))
                        if physical:
                            devs[alias]["physical_id"] = physical
                save_bench(bench_path, bench)
                print(f"저장됨: {bench_path}")
            return 0
        if a.bcmd == "show":
            print(f"파일: {bench_path}")
            print(json.dumps(load_bench(bench_path), ensure_ascii=False, indent=2))
            return 0
        if a.bcmd == "set":
            drv_reg.get(a.driver)  # 유효성 확인
            bench = load_bench(bench_path)
            if a.mode:
                bench["mode"] = a.mode
            devs = bench.setdefault("devices", {})
            entry = {"driver": a.driver, "address": a.address}
            physical = a.physical_id
            if physical is None:
                physical = manual_ids(devs).get((a.driver, address_key(a.address)))
            if physical and physical.strip():
                entry["physical_id"] = physical.strip()
            devs[a.alias] = entry
            manual_ids(devs)
            save_bench(bench_path, bench)
            print(f"저장됨: {a.alias} -> {a.driver} @ {a.address} ({bench_path})")
            return 0

    if a.cmd == "drivers":
        for s in drv_reg.list():
            tag = "user" if s.is_user else "builtin"
            print(f"{s.name:18s} [{tag:7s}] roles={','.join(s.roles):30s} bus={','.join(s.transports)}")
        return 0

    if a.cmd == "recipes":
        for r in rec_reg.list():
            tag = "user" if r["is_user"] else "builtin"
            print(f"{r['name']:18s} [{tag:7s}] {r['description']}")
            if r["required_roles"]:
                print(f"  필수 역할: {r['required_roles']}")
            if r["optional_roles"]:
                print(f"  선택 역할: {r['optional_roles']}")
            for p in r["params"]:
                u = f" ({p.unit})" if p.unit else ""
                print(f"  - {p.name}: {p.type.__name__} = {p.default!r}{u}  {p.help}")
        return 0

    if a.cmd == "run":
        bench = load_bench(config.bench_file())
        mode = a.mode or bench.get("mode") or "auto"
        bindings = _parse_kv(a.bind)
        raw_params = _parse_kv(a.param)
        recipe = rec_reg.create(a.recipe)
        runner = RecipeRunner(drv_reg, store, limits, config.bench_file())
        run_id, summary, status = runner.execute(
            recipe=recipe,
            raw_params=raw_params,
            mode=mode,
            bindings=bindings,
            operator=a.operator,
            note=a.note,
            ack_warnings=a.ack_warnings,
            ack_callback=None if a.ack_warnings else _prompt_warning_ack,
            sim=a.sim,
            recipe_registry=rec_reg,
        )
        print(f"\n[{run_status_label(status.upper(), summary)}] run_id={run_id}")
        print(f"요약: {json.dumps(summary, ensure_ascii=False)}")
        print(f"DB:   {store.db_path}")
        roles = {**recipe.optional_roles, **recipe.required_roles}
        for alias, result in summary.get("shutdown", {}).items():
            if result == "failed" or (roles.get(alias) in SWITCHABLE_OUTPUT_ROLES and result != "verified_off"):
                return 1
        return 0

    if a.cmd == "limits":
        if a.lcmd == "show":
            print(f"파일: {limits.path}  (관리자 PIN: {'설정됨' if limits.has_pin() else '미설정'})")
            for drv, params in (limits.data.get("drivers") or {}).items():
                print(f"  [{drv}]")
                for pn, pv in params.items():
                    u = f" {pv.get('unit')}" if pv.get("unit") else ""
                    print(f"    {pn:18s} warn={pv.get('warn')}{u}  hard={pv.get('hard')}{u}")
            return 0
        if a.lcmd == "init-pin":
            old_pin = a.old_pin
            if limits.has_pin() and old_pin is None:
                old_pin = getpass.getpass("기존 관리자 PIN: ")
            new_pin = a.pin if a.pin is not None else getpass.getpass("새 관리자 PIN (4자 이상): ")
            limits.set_admin_pin(new_pin, old_pin=old_pin, operator=a.operator, reason=a.reason, store=store)
            print("관리자 PIN 설정 완료")
            return 0
        if a.lcmd == "set":
            pin = a.pin if a.pin is not None else getpass.getpass("관리자 PIN: ")
            entry = limits.update_limit(
                a.driver,
                a.param,
                warn=a.warn,
                hard=a.hard,
                pin=pin,
                operator=a.operator,
                reason=a.reason,
                store=store,
                unit=a.unit,
            )
            print(f"상한 변경 완료: {a.driver}.{a.param} -> {entry}")
            return 0
        if a.lcmd == "log":
            logs = store.list_audit_logs(limit=a.n)
            if not logs:
                print("감사 로그 없음")
                return 0
            for lg in logs:
                print(
                    f"{lg['timestamp']} [{lg['event_type']:12s}] by={lg['operator']} "
                    f"target={lg['target']} old={lg['old']} new={lg['new']} reason={lg['reason']}"
                )
            return 0

    if a.cmd == "runs":
        if a.rcmd == "virtual-trace":
            from ..core.fault_replay import virtual_trace
            try:
                trace = virtual_trace(store, store.resolve_run_id(a.run_id), a.point)
            except (KeyError, ValueError) as exc:
                print(str(exc), file=sys.stderr)
                return 1
            print(json.dumps(trace, ensure_ascii=False, indent=2))
            return 0
        if a.rcmd in ("quality", "timeline", "polling"):
            try:
                rid = store.resolve_run_id(a.run_id)
            except KeyError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            if a.rcmd == "quality":
                points = store.get_quality_points(rid)
                if not points:
                    print(f"저장된 품질 판정이 없습니다 ({rid})", file=sys.stderr)
                    return 1
                flagged = [p for p in points if p["quality_flags"] != "OK"]
                print(json.dumps({"run_id": rid, "status": store.get_run(rid)["status"],
                                  "total": len(points), "flagged": len(flagged),
                                  "points": flagged if a.flagged else points}, ensure_ascii=False, indent=2))
                return 0
            timeline = store.get_timeline(rid)
            if timeline is None:
                print(f"저장된 실행 타임라인이 없습니다 ({rid})", file=sys.stderr)
                return 1
            if a.rcmd == "polling":
                from ..core.poll_benchmark import poll_report
                try:
                    timeline = poll_report(timeline)
                except ValueError as exc:
                    print(str(exc), file=sys.stderr)
                    return 1
            print(json.dumps({"run_id": rid, **timeline}, ensure_ascii=False, indent=2))
            return 0
        if a.rcmd == "show":
            rid = store.resolve_run_id(a.run_id)
            run = store.get_run(rid)
            if run is None:
                print(f"회차를 찾지 못함: {a.run_id}")
                return 1
            if a.workflow_out:
                graph = run["params"].get("workflow_snapshot", {}).get("graph")
                if graph is None:
                    print("이 회차에 저장된 워크플로우가 없습니다.", file=sys.stderr)
                    return 1
                try:
                    with open(a.workflow_out, "x", encoding="utf-8") as target:
                        json.dump(graph, target, ensure_ascii=False, indent=2)
                except OSError as exc:
                    print(f"워크플로우 저장 실패: {exc}", file=sys.stderr)
                    return 1
            children = store.list_child_runs(rid)
            out = {
                **run,
                "analysis_results": store.get_analysis(rid),
                "series": [s["name"] for s in store.get_series(rid)],
                "waveforms": [wf["name"] for wf in store.get_waveforms(rid, include_data=False)],
                "children": [
                    {"id": c["id"], "recipe": c["recipe"], "step_index": c["step_index"], "status": c["status"], "conditions": c["conditions"]}
                    for c in children
                ],
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
        runs = store.list_runs(limit=a.n)
        if not runs:
            print(f"저장된 회차 없음 ({store.db_path})")
            return 0
        for r in runs:
            parent_mark = f" (child of {r['parent_run_id']})" if r.get("parent_run_id") else ""
            print(
                f"{r['id']:28s} {r['recipe']:15s} {r['status']:9s} "
                f"{r['started_at']}{parent_mark}  {json.dumps(r['summary'], ensure_ascii=False)}"
            )
        return 0

    if a.cmd == "export":
        items = [x.strip() for x in a.items.split(",") if x.strip()] if a.items else None
        out = export_runs(
            store,
            a.run_ids,
            a.output,
            fmt=a.format,
            selected_items=items,
            include_waveforms=not a.no_waveforms,
            include_children=not a.no_children,
        )
        print(f"내보내기 완료: {out}")
        return 0

    if a.cmd == "gui":
        from ..core.gui_launcher import run_platform_gui

        run_platform_gui(home=config.home(), sim=a.sim)
        return 0

    if a.cmd == "studio":
        try:
            from ..core.studio import run_studio
        except ImportError as e:
            print(f"lablive studio 실행에는 PySide6-Essentials와 pyqtgraph가 필요합니다: {e}")
            print("설치 명령: pip install PySide6-Essentials pyqtgraph")
            return 1
        run_studio(home=config.home(), sim=a.sim)
        return 0

    return 2


def entry():
    raise SystemExit(common.run(main, "platform"))


if __name__ == "__main__":
    entry()
