"""
RG-55 케이블 TDR 점검: 81110A OUT1 -> BNC T (스코프 CH1, 1 MOhm) -> 검사 케이블 (끝 개방)

사용:  python tdr_cable.py A      # 케이블 이름. 결과는 tdr_result.csv에 누적
       python tdr_cable.py A 5    # 같은 케이블 5회 반복
"""
import sys, time, csv, statistics
import os
import pyvisa

PG_ADDR = "GPIB0::10::INSTR"
SRC_R = 50.0  # 81110A 출력 임피던스

def pg_errors(pg):
    errs = []
    while True:
        e = pg.query(":SYST:ERR?").strip()
        if e.startswith("+0") or e.startswith("0"):
            return errs
        errs.append(e)

def setup_pg(pg):
    for c in [
        "*RST", "*CLS",
        ":ARM:SOUR IMM",          # 연속 출력
        ":TRIG:SOUR INT2",        # 주기 기준 = PLL
        ":DIG:PATT OFF",
        ":PULS:PER 1US",
        ":PULS:WIDT1 100NS",
        ":PULS:TRAN1 2NS",        # 하강 전이도 자동으로 2 ns (TRA:AUTO ON 기본)
        ":OUTP1:IMP:EXT 50OHM",   # 레벨은 50 Ohm 부하 기준 값
        ":HOLD VOLT",             # VOLT 명령을 쓰려면 먼저 필요
        ":VOLT1:HIGH 1V",
        ":VOLT1:LOW 0V",
    ]:
        pg.write(c)
    hi = float(pg.query(":VOLT1:HIGH?")); lo = float(pg.query(":VOLT1:LOW?"))
    if not (0.9 < hi < 1.1 and -0.1 < lo < 0.1):
        raise SystemExit(f"81110A 레벨 이상: HIGH {hi}, LOW {lo}")
    pg.write(":OUTP1 ON")         # 설정 충돌은 출력 ON 시점에 오류로 나옴
    time.sleep(0.3)
    errs = pg_errors(pg)
    if errs:
        pg.write(":OUTP1 OFF")
        raise SystemExit("81110A 오류: " + "; ".join(errs))

def setup_scope(sc):
    for c in [
        "*CLS", ":TIM:MODE MAIN",
        ":CHAN1:DISP ON", ":CHAN1:IMP ONEM", ":CHAN1:COUP DC",
        ":CHAN1:PROB 1", ":CHAN1:BWL OFF",
        ":CHAN1:SCAL 0.5", ":CHAN1:OFFS 1.0",
        ":TIM:SCAL 5E-9", ":TIM:REF LEFT", ":TIM:POS -5E-9",   # -5 ~ 45 ns
        ":TRIG:MODE EDGE", ":TRIG:EDGE:SOUR CHAN1",
        ":TRIG:EDGE:SLOP POS", ":TRIG:EDGE:LEV 0.25",
        ":ACQ:TYPE AVER", ":ACQ:COUN 64",
        ":WAV:SOUR CHAN1", ":WAV:FORM WORD", ":WAV:BYT LSBF", ":WAV:UNS ON",
        ":WAV:POIN:MODE NORM",   # WORD: 평균 후 BYTE(약 31 mV 단위) 양자화 제거
    ]:
        sc.write(c)

def grab(sc):
    sc.write(":DIG CHAN1")
    sc.query("*OPC?")
    sc.write(":WAV:POIN 1000")
    pre = [float(x) for x in sc.query(":WAV:PRE?").split(",")]
    xinc, xorg, xref, yinc, yorg, yref = pre[4], pre[5], pre[6], pre[7], pre[8], pre[9]
    raw = sc.query_binary_values(":WAV:DATA?", datatype="H", is_big_endian=False, container=list)
    t = [(i - xref) * xinc + xorg for i in range(len(raw))]
    v = [(r - yref) * yinc + yorg for r in raw]
    return t, v

def crossing(t, v, level, start=0):
    for i in range(max(start, 1), len(v)):
        if v[i - 1] < level <= v[i]:
            f = (level - v[i - 1]) / (v[i] - v[i - 1])
            return t[i - 1] + f * (t[i] - t[i - 1]), i
    return None, None

def analyze(t, v):
    n = len(v)
    v_final = statistics.median(v[int(n * 0.8):])     # 35~45 ns: 반사 후 최종 레벨
    if v_final < 0.5:
        return dict(status="SHORT?", v_final=v_final)
    t1, i1 = crossing(t, v, 0.25 * v_final)           # 첫 계단 중간
    t2, i2 = crossing(t, v, 0.75 * v_final, (i1 or 0) + 5)  # 반사 계단 중간
    if t1 is None or t2 is None:
        return dict(status="NO_STEP", v_final=v_final)
    # 첫 계단 평탄부: 두 교차점 사이 가운데 1/3
    a, b = i1 + (i2 - i1) // 3, i1 + 2 * (i2 - i1) // 3
    v1 = statistics.median(v[a:b]) if b > a else float("nan")
    r = v1 / v_final
    z0 = SRC_R * r / (1 - r) if 0 < r < 1 else float("nan")
    return dict(status="OK", delay_ns=(t2 - t1) * 1e9, v1=v1, v_final=v_final, z0=z0)

def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "cable"
    reps = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    rm = pyvisa.ResourceManager()
    SC_ADDR = os.environ.get("LABLIVE_SCOPE_ADDR", "").strip()
    if not SC_ADDR or SC_ADDR not in rm.list_resources("USB?*INSTR"):
        raise SystemExit("LABLIVE_SCOPE_ADDR에 연결된 스코프의 USB VISA 주소를 지정하세요.")
    pg = rm.open_resource(PG_ADDR); pg.timeout = 30000; pg.read_termination = None
    sc = rm.open_resource(SC_ADDR); sc.timeout = 20000
    try:
        setup_pg(pg)
        setup_scope(sc)
        rows = []
        for k in range(reps):
            t, v = grab(sc)
            res = analyze(t, v)
            rows.append(res)
            with open(f"tdr_wave_{name}_{k+1}.csv", "w", newline="") as f:
                csv.writer(f).writerows(zip([x * 1e9 for x in t], v))   # ns, V
            if res["status"] == "OK":
                print(f"[{name} #{k+1}] 왕복 {res['delay_ns']:.3f} ns  "
                      f"첫 계단 {res['v1']:.3f} V  최종 {res['v_final']:.3f} V  Z0≈{res['z0']:.1f} Ω")
            else:
                print(f"[{name} #{k+1}] {res['status']}  최종 {res['v_final']:.3f} V")
        with open("tdr_result.csv", "a", newline="") as f:
            w = csv.writer(f)
            for r in rows:
                w.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), name, r["status"],
                            r.get("delay_ns", ""), r.get("v1", ""), r.get("v_final", ""), r.get("z0", "")])
    finally:
        pg.write(":OUTP1 OFF")
        sc.write(":RUN")

if __name__ == "__main__":
    main()
