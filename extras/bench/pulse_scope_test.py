"""81110A OUTPUT 1 → DSO6104A CH1 펄스 측정 시험 (81111A 모듈 사양과 비교)

연결: 81110A OUTPUT 1 → BNC 케이블 → 스코프 CH1 (스코프 50 Ω 입력으로 종단)
      OUTPUT 1에는 다른 것(DUT 등)을 연결하지 말 것
안전: 레벨 0 V ~ 1.0 V. 출력 켜기 전에 레벨을 되읽어 -0.2 ~ +1.2 V 밖이면 중단. 81110A 오류가 나면 중단, 끝나면 OUT1/OUT2를 끔
권장: 두 장비 30분 예열 (81110A 사양 조건). 시작할 때 :CAL? 자가 교정을 함
판정 허용 = 81111A 사양(매뉴얼 p.105–109, 자가 교정 후 typical) + 스코프 여유(가정값: 시간 0.1%+100 ps, 전압 2% FS, 상승 150 ps)

바뀌는 설정: 81110A는 *RST 후 설정(저장된 설정은 어차피 지워진 상태), 스코프는 CH1 50 Ω·스케일·타임베이스·트리거·획득 모드 NORM
결과: 화면 표 + pulse_scope_results.csv

실행: python pulse_scope_test.py [스코프 리소스, 생략 시 LABLIVE_SCOPE_ADDR]
"""
import csv
import statistics
import sys
import time
import os
import pyvisa

PG_ADDR = "GPIB0::10::INSTR"
N_SHOTS = 5            # 경우마다 단발 획득 횟수 (중앙값 사용)
SCOPE_RISE = 0.35e-9   # 1 GHz 스코프 상승 시간 근사 (0.35/BW)

rm = pyvisa.ResourceManager()
if len(sys.argv) > 1:
    SC_ADDR = sys.argv[1]
else:
    SC_ADDR = os.environ.get("LABLIVE_SCOPE_ADDR", "").strip()
    if not SC_ADDR or SC_ADDR not in rm.list_resources("USB?*INSTR"):
        raise SystemExit("LABLIVE_SCOPE_ADDR에 연결된 스코프의 USB VISA 주소를 지정하세요.")


def open_inst(addr, timeout=10000):
    i = rm.open_resource(addr)
    i.timeout = timeout
    i.write_termination = "\n"
    i.read_termination = None
    i.clear()
    return i


pg = open_inst(PG_ADDR, 60000)
sc = open_inst(SC_ADDR)
print("81110A:", pg.query("*IDN?").strip())
print("스코프:", sc.query("*IDN?").strip())


def pg_errors(tag):
    out = []
    for _ in range(31):
        e = pg.query(":SYST:ERR?").strip()
        if e.startswith(("+0", "0")):
            break
        out.append(e)
    w = pg.query(":SYST:WARN:STR?").strip()
    if out:
        print(f"  [81110A 오류 {tag}] {out}")
    if w and w not in ('""', ""):
        print(f"  [81110A 경고 {tag}] {w}")
    return out


def sc_errors(tag):
    out = []
    for _ in range(31):
        e = sc.query(":SYST:ERR?").strip()
        if e.startswith(("+0", "0")):
            break
        out.append(e)
    if out:
        print(f"  [스코프 오류 {tag}] {out}")
    return out


def outputs_off():
    for cmd in (":OUTP1 OFF", ":OUTP2 OFF"):
        try:
            pg.write(cmd)
        except Exception:
            pass


# 경우 정의: 81110A 설정, 스코프 타임베이스(s/div)·트리거 기울기, 측정 항목(이름, 기대값, 사양 허용, 스코프 여유)
def lvl_tol(ampl):  # 81111A 레벨 정확도 ±(1% 진폭 + 50 mV)
    return 0.01 * ampl + 0.050


SC_VSCALE = 0.2                     # V/div
SC_VFS = 8 * SC_VSCALE              # 전체 화면 전압 범위
SC_VTOL = 0.02 * SC_VFS             # 스코프 DC 정확도 여유(가정 2% FS)


def ttol(rel, abs_=0.0):
    return lambda v: rel * v + abs_


CASES = [
    dict(name="VFO 1us/100ns", src="INT", per=1e-6, wid=100e-9, tran=None, tb=200e-9, slope="POS",
         meas=[("PER", 1e-6, ttol(0.005)(1e-6), 0.001 * 1e-6 + 100e-12),
               ("PWID", 100e-9, ttol(0.005, 250e-12)(100e-9), 100e-12),
               ("VTOP", 1.0, lvl_tol(1.0), SC_VTOL),
               ("VBAS", 0.0, lvl_tol(1.0), SC_VTOL)]),
    dict(name="VFO 100ns/20ns", src="INT", per=100e-9, wid=20e-9, tran=None, tb=20e-9, slope="POS",
         meas=[("PER", 100e-9, ttol(0.005)(100e-9), 100e-12),
               ("PWID", 20e-9, ttol(0.005, 250e-12)(20e-9), 100e-12)]),
    dict(name="VFO 10us/1us", src="INT", per=10e-6, wid=1e-6, tran=None, tb=2e-6, slope="POS",
         meas=[("PER", 10e-6, ttol(0.005)(10e-6), 0.001 * 10e-6),
               ("PWID", 1e-6, ttol(0.005, 250e-12)(1e-6), 0.001 * 1e-6)]),
    dict(name="PLL 1us/100ns", src="INT2", per=1e-6, wid=100e-9, tran=None, tb=200e-9, slope="POS",
         meas=[("PER", 1e-6, ttol(0.0001)(1e-6), 0.001 * 1e-6 + 100e-12)]),
    dict(name="상승 5ns", src="INT", per=1e-6, wid=200e-9, tran=5e-9, tb=2e-9, slope="POS",
         meas=[("RIS", (5e-9**2 + SCOPE_RISE**2) ** 0.5, 0.10 * 5e-9 + 200e-12, 150e-12)]),
    dict(name="하강 5ns", src="INT", per=1e-6, wid=200e-9, tran=5e-9, tb=2e-9, slope="NEG",
         meas=[("FALL", (5e-9**2 + SCOPE_RISE**2) ** 0.5, 0.10 * 5e-9 + 200e-12, 150e-12)]),
    dict(name="최소 상승 2ns", src="INT", per=1e-6, wid=200e-9, tran=2e-9, tb=1e-9, slope="POS",
         meas=[("RIS", (2e-9**2 + SCOPE_RISE**2) ** 0.5, 0.10 * 2e-9 + 200e-12, 150e-12)]),
]

MEAS_CMD = {"PER": ":MEAS:PER? CHAN1", "PWID": ":MEAS:PWID? CHAN1", "VTOP": ":MEAS:VTOP? CHAN1",
            "VBAS": ":MEAS:VBAS? CHAN1", "RIS": ":MEAS:RIS? CHAN1", "FALL": ":MEAS:FALL? CHAN1"}
UNIT = {"PER": ("ns", 1e9), "PWID": ("ns", 1e9), "RIS": ("ns", 1e9), "FALL": ("ns", 1e9),
        "VTOP": ("V", 1), "VBAS": ("V", 1)}

input("\n81110A OUTPUT 1 → 스코프 CH1만 연결돼 있는지 확인 후 Enter (중단: Ctrl+C) ")

rows = []
try:
    # ---- 81110A 초기화
    outputs_off()
    pg.write("*RST")
    pg.write("*CLS")
    pg.query("*OPC?")
    pg.write(":HOLD VOLT")
    pg.write(":VOLT1:LIM:STAT OFF")
    pg.write(":OUTP1:IMP 50OHM")
    pg.write(":OUTP1:IMP:EXT 50OHM")
    pg.write(":VOLT1:HIGH 1.0")
    pg.write(":VOLT1:LOW 0")
    pg.write(":ARM:SOUR IMM")
    pg.write(":TRIG:COUN 1")
    pg.write(":DIG:PATT OFF")
    pg.query("*OPC?")
    if pg_errors("초기화"):
        raise SystemExit("81110A 초기화 오류 → 중단")
    # 출력 켜기 전에 레벨을 되읽어 확인 (스코프 보호: -0.2 ~ +1.2 V 밖이면 중단)
    rb = {k: float(pg.query(q)) for k, q in
          (("HIGH", ":VOLT1:HIGH?"), ("LOW", ":VOLT1:LOW?"), ("LIM", ":VOLT1:LIM?"), ("LIM:LOW", ":VOLT1:LIM:LOW?"))}
    print("81110A 레벨 되읽기:", rb, " 한계 STAT:", pg.query(":VOLT1:LIM:STAT?").strip(),
          " 부하:", pg.query(":OUTP1:IMP:EXT?").strip())
    if not (-0.2 <= rb["LOW"] <= rb["HIGH"] <= 1.2):
        raise SystemExit("레벨이 -0.2 ~ +1.2 V 밖 → 중단")
    print("81110A :CAL? (0=통과):", pg.query(":CAL?").strip())

    # ---- 스코프 초기화
    sc.write("*CLS")
    sc.write(":ACQ:TYPE NORM")
    sc.write(":CHAN1:DISP ON")
    sc.write(":CHAN1:PROB 1")
    sc.write(":CHAN1:COUP DC")
    sc.write(":CHAN1:IMP FIFT")
    sc.write(f":CHAN1:SCAL {SC_VSCALE}")
    sc.write(":CHAN1:OFFS 0.5")
    sc.write(":TIM:REF CENT")
    sc.write(":TIM:POS 0")
    sc.write(":TRIG:MODE EDGE")
    sc.write(":TRIG:EDGE:SOUR CHAN1")
    sc.write(":TRIG:EDGE:LEV 0.5")
    sc.write(":TRIG:SWE NORM")
    sc.write(":MEAS:DEF THR,STAN")
    sc.query("*OPC?")
    sc_errors("초기화")

    pg.write(":OUTP1 ON")
    time.sleep(0.5)
    if pg_errors("출력 ON"):
        raise SystemExit("출력 켠 뒤 81110A 오류 → 중단 (출력 끔)")
    print("CH1 보호:", sc.query(":CHAN1:PROT?").strip(), " 임피던스:", sc.query(":CHAN1:IMP?").strip())

    for case in CASES:
        print(f"\n== {case['name']}")
        pg.write(f":TRIG:SOUR {case['src']}")
        # 주기를 줄일 때는 폭을 먼저, 늘릴 때는 주기를 먼저 (폭 > 주기 충돌 방지)
        cur_per = float(pg.query(":PULS:PER?"))
        if case["per"] < cur_per:
            pg.write(f":PULS:WIDT1 {case['wid']:.6g}")
            pg.write(f":PULS:PER {case['per']:.6g}")
        else:
            pg.write(f":PULS:PER {case['per']:.6g}")
            pg.write(f":PULS:WIDT1 {case['wid']:.6g}")
        if case["tran"]:
            pg.write(":PULS:TRAN1:TRA:AUTO ON")
            pg.write(f":PULS:TRAN1 {case['tran']:.6g}")
        else:
            pg.write(":PULS:TRAN1:TRA:AUTO ON")
            pg.write(":PULS:TRAN1 2NS")
        pg.query("*OPC?")
        if pg_errors(case["name"]):
            print("  81110A 설정 오류 → 이 경우 건너뜀")
            rows.append([case["name"], "", "", "", "", "", "", "81110A 설정 오류"])
            continue
        sc.write(f":TIM:SCAL {case['tb']:.6g}")
        sc.write(f":TRIG:EDGE:SLOP {case['slope']}")
        sc.query("*OPC?")
        time.sleep(0.5)

        vals = {m[0]: [] for m in case["meas"]}
        no_trig = False
        for _ in range(N_SHOTS):
            sc.write(":DIG CHAN1")
            try:
                sc.query("*OPC?", delay=0)
            except pyvisa.errors.VisaIOError:
                print("  트리거 안 걸림(신호 없음?) → 이 경우 건너뜀")
                sc.clear()
                sc.write(":STOP")
                no_trig = True
                break
            for m in case["meas"]:
                v = float(sc.query(MEAS_CMD[m[0]]))
                if abs(v) < 9e37:
                    vals[m[0]].append(v)
        sc_errors(case["name"])
        if no_trig:
            rows.append([case["name"], "", "", "", "", "", "", "트리거 없음"])
            continue

        for key, exp, spec, scope_allow in case["meas"]:
            u, k = UNIT[key]
            if not vals[key]:
                print(f"  {key}: 측정 불가")
                rows.append([case["name"], key, exp, "", "", spec, scope_allow, "측정 불가"])
                continue
            med = statistics.median(vals[key])
            spread = (max(vals[key]) - min(vals[key])) if len(vals[key]) > 1 else 0
            err = med - exp
            ok = abs(err) <= spec + scope_allow
            verdict = "OK" if ok else "범위 밖"
            print(f"  {key:5s} 기대 {exp*k:10.4f} {u}  측정 {med*k:10.4f} {u}  차이 {err*k:+8.4f}"
                  f"  허용 ±{spec*k:.4f}(사양)+{scope_allow*k:.4f}(스코프)  흩어짐 {spread*k:.4f}  → {verdict}")
            rows.append([case["name"], key, exp, med, err, spec, scope_allow, verdict])

    # 스코프 하드웨어 카운터로 PLL 주파수 확인 (펌웨어에 따라 없을 수 있음)
    print("\n== PLL 1 MHz, 스코프 카운터")
    pg.write(":TRIG:SOUR INT2")
    pg.write(":PULS:WIDT1 100E-9")
    pg.write(":PULS:PER 1E-6")
    pg.query("*OPC?")
    sc.write(":TIM:SCAL 200E-9")
    sc.write(":TRIG:EDGE:SLOP POS")
    sc.write(":MEAS:CLE")
    sc.write(":RUN")
    time.sleep(1.5)
    try:
        f = float(sc.query(":MEAS:COUN? CHAN1"))
        print(f"  카운터 {f:.3f} Hz  (설정 1 MHz 대비 {(f/1e6-1)*1e6:+.1f} ppm, 81110A PLL 사양 ±100 ppm, 스코프 기준 오차 포함)")
        rows.append(["PLL 카운터", "COUN", 1e6, f, f - 1e6, 100.0, "", ""])
    except Exception as e:
        print("  카운터 측정 안 됨:", e)
        sc.clear()
    sc_errors("카운터")

    print("\nCH1 보호(끝):", sc.query(":CHAN1:PROT?").strip())

finally:
    outputs_off()
    try:
        print("81110A OUT1/OUT2:", pg.query(":OUTP1?").strip(), "/", pg.query(":OUTP2?").strip())
        sc.write(":RUN")
    except Exception:
        pass
    with open("pulse_scope_results.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["경우", "항목", "기대(SI)", "측정 중앙값(SI)", "차이(SI)", "사양 허용(SI)", "스코프 여유(SI)", "판정"])
        w.writerows(rows)
    print("결과 저장: pulse_scope_results.csv")
