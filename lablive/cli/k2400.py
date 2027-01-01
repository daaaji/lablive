"""led-k2400 — Keithley 2400 GPIB(및 RS-232) 명령 모드 / 상태 점검 / 대화형 콘솔.

lablive.Keithley2400 드라이버의 SCPI 명령·안전 검증 로직을 그대로 사용해
2400 단독으로 GPIB 명령을 보내거나 상태 점검, 정전류/정전압 제어, 속도 측정을 수행한다.

예시:
  led-k2400                                         # GPIB 2400 읽기 전용 상태 점검 (출력/설정 변경 없음)
  led-k2400 scan                                    # GPIB 버스의 모든 장비 *IDN? 탐색
  led-k2400 off                                     # 비상/안전 OUTPUT OFF (확인까지 재시도)
  led-k2400 cmd "*IDN?" ":OUTP?" ":SYST:ERR?"       # SCPI 명령/쿼리 단발 실행
  led-k2400 repl                                    # 대화형 GPIB SCPI + 안전 단축 명령 콘솔
  led-k2400 source-i --current 0.01 --compliance 12 --read 5
  led-k2400 source-v --voltage 5.0 --ilim 0.02 --read 5
  led-k2400 speed -n 30                             # GPIB 통신·:READ? 속도 측정 (0 A, 2 V 상한)
  led-k2400 --port GPIB0::24::INSTR status          # 특정 GPIB 주소 지정
  led-k2400 --bus rs232 --port COM4 status          # RS-232로도 동일하게 사용 가능
"""
import argparse
import shlex
import statistics
import time

from .. import __version__
from ..gpibdev import gpib_available, scan_gpib_instruments
from ..keithley2400 import Keithley2400
from ..output_state import output_state
from . import common


REPL_HELP = """
단축 명령 (lablive Keithley2400 안전 래퍼):
  status                      현재 상태 조회 (읽기 전용: 출력, 소스, 상한, 4-wire, 오류)
  err                         오류 큐 비우기 (:SYST:ERR?)
  iset <A> [compliance_V]     정전류 소스 준비 + 전류 설정 + 상태 검증 (기본 상한 12 V, 출력은 OFF 유지)
  vset <V> [ilim_A]           정전압 소스 준비 + 전압 설정 (기본 전류 제한 0.01 A, 출력은 OFF 유지)
  on                          출력 ON (:OUTP ON;*OPC?)
  off                         안전 OUTPUT OFF (레벨 0 + :OUTP?==0 확인)
  read [N] [간격s]            V, I, compliance trip 측정 (출력 ON 필요)
  speed [N]                   GPIB *OPC? / 설정 / :READ?(NPLC 1, 0.1) 속도 측정 (0 A, 2 V 상한)
  help                        이 도움말
  quit / exit                 종료 (세션 중 켠 출력이 있으면 자동 safe_off)

그 외 입력은 SCPI 명령으로 그대로 전송:
  ?로 끝나면 쿼리 응답 출력 (예: *IDN?, :SOUR:CURR:LEV?, :SENS:VOLT:PROT?)
  그 외에는 명령;*OPC? 로 실행 완료 확인 후 오류 큐 확인 (예: :SYST:BEEP 1000,0.1)
""".strip()


def build_parser():
    ap = argparse.ArgumentParser(
        prog="led-k2400",
        description=f"Keithley 2400 GPIB/RS-232 명령 모드 (lablive {__version__})",
    )
    ap.add_argument("--port", "-p", default=None,
                    help="2400 리소스/포트 (예: GPIB0::24::INSTR, gpib:24, COM4 — 기본: --bus 기준 자동 탐색)")
    ap.add_argument("--bus", choices=("gpib", "rs232", "auto"), default="gpib",
                    help="통신 방식 (기본: gpib)")
    ap.add_argument("--sim", action="store_true", help="시뮬레이터 모드 (가상 GPIB0::24::INSTR)")

    sub = ap.add_subparsers(dest="action")

    sub.add_parser("status", help="읽기 전용 상태 요약 (출력/설정 변경 없음)")
    sub.add_parser("scan", help="GPIB 버스의 모든 장비 *IDN? 탐색")
    sub.add_parser("off", help="안전 OUTPUT OFF (레벨 0 + :OUTP?==0 확인)")

    p_cmd = sub.add_parser("cmd", help="SCPI 명령/쿼리 순차 실행")
    p_cmd.add_argument("commands", nargs="+", help="보낼 SCPI 명령들 (예: '*IDN?' ':OUTP?')")
    p_cmd.add_argument("--raw", action="store_true", help="설정 명령 뒤에 ;*OPC?를 붙이지 않고 바로 전송")
    p_cmd.add_argument("--no-err-check", action="store_true", help="실행 후 :SYST:ERR? 확인 생략")

    p_repl = sub.add_parser("repl", help="대화형 GPIB SCPI / 단축 명령 콘솔")
    p_repl.add_argument("--keep-on", action="store_true", help="종료 시 출력 유지 (기본: 세션에서 켠 경우 자동 OFF)")

    p_si = sub.add_parser("source-i", help="정전류 소스 설정·구동·측정 (종료 시 자동 OFF)")
    p_si.add_argument("--current", "-i", type=float, required=True, help="출력 전류 (A)")
    p_si.add_argument("--compliance", "-c", type=float, default=12.0, help="전압 상한 (V, 기본 12)")
    p_si.add_argument("--rsense", action="store_true", help="4-wire (remote sense)")
    p_si.add_argument("--nplc", type=float, default=1.0, help="적분 시간 NPLC (기본 1.0)")
    p_si.add_argument("--read", "-n", type=int, default=5, help="측정 횟수 (기본 5)")
    p_si.add_argument("--interval", type=float, default=0.2, help="측정 간격 (s, 기본 0.2)")
    p_si.add_argument("--keep-on", action="store_true", help="측정 후 출력을 끄지 않고 유지 (주의)")

    p_sv = sub.add_parser("source-v", help="정전압 소스 설정·구동·측정 (종료 시 자동 OFF)")
    p_sv.add_argument("--voltage", "-v", type=float, required=True, help="출력 전압 (V)")
    p_sv.add_argument("--ilim", type=float, default=0.01, help="전류 상한 (A, 기본 0.01)")
    p_sv.add_argument("--vrange", type=float, default=20.0, help="전압 소스 range (V, 기본 20)")
    p_sv.add_argument("--rsense", action="store_true", help="4-wire (remote sense)")
    p_sv.add_argument("--nplc", type=float, default=1.0, help="적분 시간 NPLC (기본 1.0)")
    p_sv.add_argument("--read", "-n", type=int, default=5, help="측정 횟수 (기본 5)")
    p_sv.add_argument("--interval", type=float, default=0.2, help="측정 간격 (s, 기본 0.2)")
    p_sv.add_argument("--keep-on", action="store_true", help="측정 후 출력을 끄지 않고 유지 (주의)")

    p_sp = sub.add_parser("speed", help="2400 통신·판독 속도 측정 (0 A, 2 V 상한)")
    p_sp.add_argument("-n", type=int, default=30, help="반복 횟수 (기본 30)")
    return ap


def _print_status(k):
    st = k.status_summary()
    print(f"연결        {st['port']} ({k.bus_info})")
    print(f"IDN         {st['idn']}")
    state = output_state("keithley2400", st["output"])
    print(f"출력        {state} ({st['output']})")
    print(f"소스 모드   {st['source_func']}  (4-wire: {'ON' if str(st['rsense']).endswith('1') else 'OFF'})")
    print(f"전류 소스   level={st['curr_level']} A, range={st['curr_range']} A, V-compliance={st['volt_prot']} V")
    print(f"전압 소스   level={st['volt_level']} V, range={st['volt_range']} V, I-compliance={st['curr_prot']} A")
    print(f"오류 큐     {st['errors'] or '비어 있음'}")
    return state != "UNKNOWN"


def _timeit(fn, n):
    ts = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        ts.append(time.perf_counter() - t0)
    ts.sort()
    m = statistics.fmean(ts)
    return {"mean_ms": 1e3 * m, "median_ms": 1e3 * ts[len(ts) // 2],
            "p95_ms": 1e3 * ts[int(0.95 * (n - 1))], "max_hz": 1.0 / m}


def _run_speed(k, n=30):
    failed, errs = k.setup_current_source(2.0)
    k.set_current(0.0)
    ok, func, lev = k.verify_current(0.0)
    if failed or errs or not ok:
        raise RuntimeError(f"2400 준비 실패 (0 A 확인 안 됨): {failed} {errs} {func} {lev}")
    res = {}
    print(f"2400 {k.port} ({k.bus_info}), {n}회씩 측정 …")
    res["조회 왕복 (*OPC?)"] = _timeit(lambda: k.query("*OPC?"), n)
    res["설정 1회 (명령;*OPC?)"] = _timeit(lambda: k.ws(":SOUR:CURR:LEV 0"), min(n, 20))
    try:
        k.output(True)
        if abs(k.read()[1]) > 1e-9:
            raise RuntimeError("출력 전류가 0이 아님 — 중단")
        for nplc in (1.0, 0.1):
            k.ws(f":SENS:VOLT:NPLC {nplc:g}")
            res[f":READ? (NPLC {nplc:g})"] = _timeit(k.read, n)
    finally:
        off = common.finish_speed_test(k)
    print(f"\n{'항목':26s} {'평균 ms':>8s} {'중앙 ms':>8s} {'p95 ms':>8s} {'최대 Hz':>8s}")
    for name, r in res.items():
        print(f"{name:26s} {r['mean_ms']:8.1f} {r['median_ms']:8.1f} {r['p95_ms']:8.1f} {r['max_hz']:8.1f}")
    return off


def _send_scpi(k, cmd, raw=False, check_err=True):
    c = cmd.strip()
    if not c:
        return
    if c.endswith("?"):
        print(f"  <- {k.query(c)}")
    elif raw:
        k.write(c)
        print("  (전송됨)")
    else:
        ok = k.ws(c)
        print(f"  {'OK (*OPC?=1)' if ok else '!! *OPC? 미확인'}")
    if check_err and not c.upper().startswith(":SYST:ERR"):
        errs = k.errors()
        if errs:
            print(f"  [ERR] {errs}")


def _run_source_i(k, a):
    if not -1.05 <= a.current <= 1.05:
        raise ValueError("전류는 -1.05 ~ +1.05 A 범위")
    if not 0 < a.compliance <= 210:
        raise ValueError("전압 상한은 0 < V ≤ 210 V")
    failed, errs = k.setup_current_source(a.compliance, rsense=a.rsense, nplc=a.nplc)
    if failed or errs:
        raise RuntimeError(f"2400 정전류 설정 실패: 미확인={failed}, 오류={errs}")
    k.set_current(a.current)
    ok, func, lev = k.verify_current(a.current)
    if not ok:
        raise RuntimeError(f"상태 불일치: FUNC={func}, LEV={lev}")
    print(f"정전류 구동: {a.current * 1e3:g} mA, 상한 {a.compliance:g} V, 4-wire={a.rsense}, NPLC={a.nplc:g}")
    try:
        k.output(True)
        for idx in range(1, a.read + 1):
            v, i = k.read()
            trip = k.tripped()
            print(f"  [{idx:3d}/{a.read}] V = {v:+.6f} V   I = {i * 1e3:+.4f} mA" + ("   [COMPLIANCE TRIP!]" if trip else ""))
            if trip:
                print("  !! compliance 도달 — 중단")
                break
            if idx < a.read and a.interval > 0:
                time.sleep(a.interval)
    finally:
        if not a.keep_on:
            off = k.safe_off()
            print(f"OUTPUT OFF: {'확인' if off else '실패 — 전면 OUTPUT 버튼으로 끌 것'}")
        else:
            print("주의: --keep-on 지정으로 출력이 ON 상태로 유지됨")
    return a.keep_on or off


def _run_source_v(k, a):
    if not -210 <= a.voltage <= 210:
        raise ValueError("전압은 -210 ~ +210 V 범위")
    if not 0 < a.ilim <= 1.05:
        raise ValueError("전류 상한은 0 < I ≤ 1.05 A")
    failed, errs = k.setup_voltage_source(a.ilim, rsense=a.rsense, nplc=a.nplc, vrange=a.vrange)
    if failed or errs:
        raise RuntimeError(f"2400 정전압 설정 실패: 미확인={failed}, 오류={errs}")
    k.set_voltage(a.voltage)
    print(f"정전압 구동: {a.voltage:g} V, 전류 상한 {a.ilim * 1e3:g} mA, 4-wire={a.rsense}, NPLC={a.nplc:g}")
    try:
        k.output(True)
        for idx in range(1, a.read + 1):
            v, i = k.read()
            trip = k.tripped()
            print(f"  [{idx:3d}/{a.read}] V = {v:+.6f} V   I = {i * 1e3:+.4f} mA" + ("   [COMPLIANCE TRIP!]" if trip else ""))
            if trip:
                print("  !! compliance 도달 — 중단")
                break
            if idx < a.read and a.interval > 0:
                time.sleep(a.interval)
    finally:
        if not a.keep_on:
            off = k.safe_off()
            print(f"OUTPUT OFF: {'확인' if off else '실패 — 전면 OUTPUT 버튼으로 끌 것'}")
        else:
            print("주의: --keep-on 지정으로 출력이 ON 상태로 유지됨")
    return a.keep_on or off


def _run_repl(k, keep_on=False):
    print(f"Keithley 2400 대화형 명령 모드 — {k.port} ({k.bus_info})")
    print(f"  IDN: {k.idn()}")
    print("  'help'로 단축 명령 확인, 'quit' 또는 Ctrl+C로 종료\n")
    turned_on = False
    off = True
    try:
        while True:
            try:
                line = input(f"2400[{k.port}]> ").strip()
            except EOFError:
                break
            if not line:
                continue
            parts = shlex.split(line)
            head = parts[0].lower()
            try:
                if head in ("quit", "exit", "q"):
                    break
                if head in ("help", "?"):
                    print(REPL_HELP)
                elif head == "status":
                    _print_status(k)
                elif head == "err":
                    print("  오류 큐:", k.errors() or "비어 있음")
                elif head == "off":
                    off = k.safe_off()
                    print("  OUTPUT OFF:", "확인" if off else "실패 — 전면 OUTPUT 버튼")
                    turned_on = not off
                elif head == "on":
                    ok = k.output(True)
                    turned_on = True
                    print("  OUTPUT ON:", "OK" if ok else "미확인", "  ERR:", k.errors() or "없음")
                elif head == "iset":
                    if len(parts) < 2:
                        print("  사용: iset <전류_A> [전압상한_V=12]")
                        continue
                    amps = float(parts[1])
                    comp = float(parts[2]) if len(parts) >= 3 else 12.0
                    failed, errs = k.setup_current_source(comp)
                    ok_set = k.set_current(amps)
                    ok_v, func, lev = k.verify_current(amps)
                    print(f"  정전류 준비: {amps * 1e3:g} mA (상한 {comp:g} V) — "
                          f"{'OK' if (not failed and not errs and ok_set and ok_v) else '확인 필요'} "
                          f"(FUNC={func}, LEV={lev}, ERR={errs or '없음'})  [출력은 OFF, 켜려면 'on']")
                elif head == "vset":
                    if len(parts) < 2:
                        print("  사용: vset <전압_V> [전류상한_A=0.01]")
                        continue
                    volts = float(parts[1])
                    ilim = float(parts[2]) if len(parts) >= 3 else 0.01
                    failed, errs = k.setup_voltage_source(ilim)
                    ok_set = k.set_voltage(volts)
                    print(f"  정전압 준비: {volts:g} V (전류 상한 {ilim * 1e3:g} mA) — "
                          f"{'OK' if (not failed and not errs and ok_set) else '확인 필요'} "
                          f"(ERR={errs or '없음'})  [출력은 OFF, 켜려면 'on']")
                elif head == "read":
                    n = int(parts[1]) if len(parts) >= 2 else 1
                    iv = float(parts[2]) if len(parts) >= 3 else 0.2
                    for idx in range(1, n + 1):
                        v, i = k.read()
                        trip = k.tripped()
                        print(f"  [{idx}/{n}] V = {v:+.6f} V   I = {i * 1e3:+.4f} mA"
                              + ("   [TRIP]" if trip else ""))
                        if idx < n and iv > 0:
                            time.sleep(iv)
                elif head == "speed":
                    n = int(parts[1]) if len(parts) >= 2 else 20
                    off = _run_speed(k, n)
                    turned_on = not off
                else:
                    if ":OUTP" in line.upper() and "ON" in line.upper():
                        turned_on = True
                    _send_scpi(k, line)
            except Exception as e:  # noqa: BLE001
                print(f"  오류: {type(e).__name__}: {e}")
    except KeyboardInterrupt:
        print("\n중단 (Ctrl+C)")
    finally:
        if turned_on and not keep_on:
            off = k.safe_off()
            print(f"종료 정리 OUTPUT OFF: {'확인' if off else '실패 — 전면 OUTPUT 버튼'}")
    return off


def main(argv=None):
    a = build_parser().parse_args(argv)
    common._utf8_console()
    if a.sim:
        from .. import sim
        sim.install()
        print("*** SIMULATOR 모드 (가상 2400) ***")

    action = a.action or "status"
    if action == "scan":
        ok_visa, info = gpib_available()
        print(f"VISA: {info}")
        if not ok_visa:
            return 1
        res = scan_gpib_instruments([("2400", "KEITHLEY"), ("81110A", "81110"), ("DSO6104A", "6104")])
        if not res:
            print("GPIB 장비 없음 — 전원, GPIB-USB-HS, NI MAX 확인")
            return 1
        for r in res:
            print(f"{r['port']:20s} {r['kind'] or '-':9s} {r['idn'] or '응답 없음'}")
        return 0

    k = Keithley2400(a.port, transport=a.bus)
    try:
        if action == "status":
            return 0 if _print_status(k) else 1
        elif action == "off":
            off = k.safe_off()
            print(f"2400 {k.port} ({k.bus_info}) OUTPUT OFF: {'확인' if off else '실패 — 전면 OUTPUT 버튼'}")
            return 0 if off else 1
        elif action == "cmd":
            for c in a.commands:
                print(f"> {c}")
                _send_scpi(k, c, raw=a.raw, check_err=not a.no_err_check)
        elif action == "repl":
            return 0 if _run_repl(k, keep_on=a.keep_on) else 1
        elif action == "source-i":
            return 0 if _run_source_i(k, a) else 1
        elif action == "source-v":
            return 0 if _run_source_v(k, a) else 1
        elif action == "speed":
            return 0 if _run_speed(k, a.n) else 1
    finally:
        k.close()
    return 0


def entry():
    raise SystemExit(common.run(main, "k2400"))


if __name__ == "__main__":
    entry()
