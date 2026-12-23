"""81110A OUT1 → BNC T → (CH1, ITO 경로 → CH2) 2단자 연결부의 지연·저항 측정

권장 연결
  81110A OUT1 ─ T ─┬─ 짧은 케이블 → CH1 (1 MΩ: 분기점 전압만 봄, 경로에 부하를 거의 안 줌)
                   └─ 케이블 → ITO 접점1 ─ ITO ─ 접점2 → 케이블 → CH2 (50 Ω: 경로 끝 종단)
  - CH2 50 Ω이면 ITO 경로 저항 R과 50 Ω이 분압기 → V2/V1 비로 R 계산
  - CH2 1 MΩ이면 R은 직접 못 구함 → CH2 상승 시간(R × 케이블 정전용량)만 보고
  - 스크립트는 스코프 CH1/CH2 임피던스를 이 권장값으로 설정함 (인자로 바꿀 수 있음)

순서
  1) cal  : ITO와 클립을 빼고 두 케이블 끝을 BNC 배럴로 직결 → 케이블·T 자체의 지연차와 채널 이득비 저장 (ito_cal.json)
  2) meas : ITO를 다시 연결 → 보정값을 빼서 ITO 경로(접점·클립·ITO)만의 지연과 저항 계산

측정
  - 81110A PLL, 주기 10 µs, 폭 2 µs, 레벨 0 → HIGH (기본 0.5 V), 전이 2 ns
  - 레벨: 넓은 시간축 획득에서 펄스 윗부분 50~90% 구간 평균 (경로가 안정된 값)
  - 지연: 5 ns/div 원본 파형에서 채널마다 자기 50% 지점 교차 시각 보간, 상승·하강 따로, N회 평균
  - R = 50 Ω × (k_cal / k − 1),  k = 진폭 CH2/CH1 (채널 이득 차이는 cal 비로 상쇄)
  - 2단자라 R = ITO + 접점 2개 + 클립·배선. 접점만 따로 보려면 길이가 다른 패턴(TLM)이나 4단자 DC 측정 필요

안전: 출력 0 ~ HIGH V (기본 0.5 V, 최대 2 V로 제한), 50 Ω 경로 전류 ≤ HIGH/50. 끝나거나 오류 시 OUT1/OUT2 OFF
     ITO가 소자(다이오드 등) 적층의 일부면 HIGH를 소자 정격에 맞출 것

실행: python ito_link_test.py cal|meas [HIGH V, 기본 0.5] [반복 N, 기본 20] [CH2 임피던스 FIFT|ONEM, 기본 FIFT]
결과: 화면 + ito_link_results.csv (meas), ito_cal.json (cal)
"""
import csv
import json
import math
import os
import statistics
import sys
import time
import pyvisa

MODE = sys.argv[1] if len(sys.argv) > 1 else "meas"
HIGH = float(sys.argv[2]) if len(sys.argv) > 2 else 0.5
N = int(sys.argv[3]) if len(sys.argv) > 3 else 20
CH2_IMP = (sys.argv[4] if len(sys.argv) > 4 else "FIFT").upper()
if MODE not in ("cal", "meas"):
    raise SystemExit("첫 인자는 cal 또는 meas")
if not (0.05 <= HIGH <= 2.0):
    raise SystemExit("HIGH는 0.05 ~ 2.0 V")
if CH2_IMP not in ("FIFT", "ONEM"):
    raise SystemExit("CH2 임피던스는 FIFT 또는 ONEM")

PER, WID, TRAN = 10e-6, 2e-6, 2e-9
PG_ADDR = "GPIB0::10::INSTR"
CAL_FILE = "ito_cal.json"

rm = pyvisa.ResourceManager()
SC_ADDR = os.environ.get("LABLIVE_SCOPE_ADDR", "").strip()
if not SC_ADDR or SC_ADDR not in rm.list_resources("USB?*INSTR"):
    raise SystemExit("LABLIVE_SCOPE_ADDR에 연결된 스코프의 USB VISA 주소를 지정하세요.")


def open_inst(addr, timeout):
    i = rm.open_resource(addr)
    i.timeout = timeout
    i.write_termination = "\n"
    i.read_termination = None
    i.clear()
    return i


pg = open_inst(PG_ADDR, 60000)
sc = open_inst(SC_ADDR, 60000)
sc.chunk_size = 1024 * 1024


def errors(inst, tag):
    out = []
    for _ in range(31):
        e = inst.query(":SYST:ERR?").strip()
        if e.startswith(("+0", "0")):
            break
        out.append(e)
    if out:
        print(f"  [{tag} 오류] {out}")
    return out


def outputs_off():
    for cmd in (":OUTP1 OFF", ":OUTP2 OFF"):
        try:
            pg.write(cmd)
        except Exception:
            pass


def read_block(cmd):
    sc.write(cmd)
    raw = sc.read_raw()
    nd = int(raw[1:2])
    ln = int(raw[2:2 + nd])
    data = raw[2 + nd:2 + nd + ln]
    if raw[:1] != b"#" or len(data) != ln:
        raise ValueError("블록 형식/길이 오류")
    return data


def acquire2(mode="RAW", show=""):
    """CH1, CH2 동시 단발 획득 → 채널별 (xinc, xorg, xref, 전압 배열)
    RAW: 수집 메모리 원본 (넓은 시간축용), NORM: 1000점 기록 (짧은 창에서 RAW 점 수가 적을 때)"""
    sc.write(":DIG CHAN1,CHAN2")
    sc.query("*OPC?")
    out = {}
    for ch in (1, 2):
        sc.write(f":WAV:SOUR CHAN{ch}")
        sc.write(":WAV:FORM BYTE")
        sc.write(f":WAV:POIN:MODE {mode}")
        if mode == "RAW":
            avail = int(float(sc.query(":ACQ:POIN?")))
            sc.write(f":WAV:POIN {min(avail, 2000000)}")
        else:
            sc.write(":WAV:POIN 1000")
        sc.query("*OPC?")
        pre = [float(x) for x in sc.query(":WAV:PRE?").split(",")]
        data = read_block(":WAV:DATA?")
        xinc, xorg, xref, yinc, yorg, yref = pre[4], pre[5], pre[6], pre[7], pre[8], pre[9]
        v = [(b - yref) * yinc + yorg for b in data]
        out[ch] = (xinc, xorg, xref, v)
        if show:
            t0, t1_ = t_of(0, xinc, xorg, xref), t_of(len(v) - 1, xinc, xorg, xref)
            print(f"  [{show}] CH{ch}: {mode} {len(v)}점, 간격 {xinc*1e12:.0f} ps, 시간 {t0*1e9:.1f} ~ {t1_*1e9:.1f} ns,"
                  f" 전압 {min(v)*1e3:.0f} ~ {max(v)*1e3:.0f} mV")
    return out


def t_of(i, xinc, xorg, xref):
    return xorg + (i - xref) * xinc


def crossings(v, thr, rising, xinc, xorg, xref):
    ts = []
    for i in range(len(v) - 1):
        a, b = v[i], v[i + 1]
        if (rising and a < thr <= b) or (not rising and a > thr >= b):
            ts.append(t_of(i + (thr - a) / (b - a), xinc, xorg, xref))
    return ts


def levels(wf, t_edge):
    """펄스 전(기저)과 윗부분 50~90% 구간(상단) 평균 전압"""
    xinc, xorg, xref, v = wf
    base, top = [], []
    for i, x in enumerate(v):
        t = t_of(i, xinc, xorg, xref)
        if t_edge - 0.4 * WID <= t <= t_edge - 0.05 * WID:
            base.append(x)
        elif t_edge + 0.5 * WID <= t <= t_edge + 0.9 * WID:
            top.append(x)
    if len(base) < 3 or len(top) < 3:
        raise SystemExit(f"레벨 구간 점이 부족 (기저 {len(base)}, 상단 {len(top)})")
    return statistics.mean(base), statistics.mean(top), statistics.stdev(top)


def rise_time(wf, b, t, t_edge):
    """10–90% 상승 시간 (t_edge 이후 첫 교차)"""
    xinc, xorg, xref, v = wf
    lo, hi = b + 0.1 * (t - b), b + 0.9 * (t - b)
    t10 = [x for x in crossings(v, lo, True, xinc, xorg, xref) if x > t_edge]
    t90 = [x for x in crossings(v, hi, True, xinc, xorg, xref) if x > t_edge]
    return (t90[0] - t10[0]) if t10 and t90 else float("nan")


cal = None
if MODE == "meas" and os.path.exists(CAL_FILE):
    cal = json.load(open(CAL_FILE, encoding="utf-8"))
    if cal.get("ch2_imp") != CH2_IMP:
        print(f"! 보정 파일 CH2 임피던스({cal.get('ch2_imp')})가 지금({CH2_IMP})과 다름 → 보정 안 씀")
        cal = None
if MODE == "meas" and cal is None:
    print("! 보정값 없음 → 케이블·T 지연과 채널 이득 차이가 결과에 섞임 (먼저 cal 권장)")

what = "ITO를 빼고 두 케이블 끝(클립끼리 또는 BNC 배럴)을 직결한" if MODE == "cal" else "ITO 경로를 연결한"
input(f"\n[{MODE}] {what} 상태인지 확인 후 Enter (CH1 1 MΩ, CH2 {'50 Ω' if CH2_IMP == 'FIFT' else '1 MΩ'}로 설정됨, 중단: Ctrl+C) ")

rows = []
try:
    # ---- 81110A
    outputs_off()
    pg.write("*RST")
    pg.write("*CLS")
    pg.query("*OPC?")
    for cmd in (":HOLD VOLT", ":VOLT1:LIM:STAT OFF", ":OUTP1:IMP 50OHM", ":OUTP1:IMP:EXT 50OHM",
                f":VOLT1:HIGH {HIGH}", ":VOLT1:LOW 0", ":ARM:SOUR IMM", ":TRIG:COUN 1", ":DIG:PATT OFF",
                ":TRIG:SOUR INT2", f":PULS:PER {PER}", f":PULS:WIDT1 {WID}",
                ":PULS:TRAN1:TRA:AUTO ON", f":PULS:TRAN1 {TRAN}"):
        pg.write(cmd)
    pg.query("*OPC?")
    if errors(pg, "81110A 설정"):
        raise SystemExit("중단")
    hi, lo = float(pg.query(":VOLT1:HIGH?")), float(pg.query(":VOLT1:LOW?"))
    if not (-0.05 <= lo <= hi <= 2.0):
        raise SystemExit(f"레벨 {lo}~{hi} V 범위 밖 → 중단")
    print("81110A :CAL? (0=통과):", pg.query(":CAL?").strip())

    # ---- 스코프
    # 81110A는 50 Ω 부하 기준으로 HIGH를 맞추므로 개방 전압은 2×HIGH.
    # CH1(분기점)은 경로 저항에 따라 HIGH ~ 2×HIGH → 화면 −HIGH ~ +3×HIGH
    # CH2는 50 Ω이면 ≤ HIGH (화면 −0.5×HIGH ~ +1.5×HIGH), 1 MΩ이면 CH1과 같게
    s1, o1 = HIGH / 2, HIGH
    s2, o2 = (HIGH / 4, HIGH / 2) if CH2_IMP == "FIFT" else (HIGH / 2, HIGH)
    for cmd in ("*CLS", ":TIM:MODE MAIN", ":ACQ:TYPE NORM",
                ":CHAN1:DISP ON", ":CHAN1:PROB 1", ":CHAN1:COUP DC", ":CHAN1:IMP ONEM",
                f":CHAN1:SCAL {s1}", f":CHAN1:OFFS {o1}",
                ":CHAN2:DISP ON", ":CHAN2:PROB 1", ":CHAN2:COUP DC", f":CHAN2:IMP {CH2_IMP}",
                f":CHAN2:SCAL {s2}", f":CHAN2:OFFS {o2}",
                ":TRIG:MODE EDGE", ":TRIG:EDGE:SOUR CHAN1", f":TRIG:EDGE:LEV {HIGH*0.25}",
                ":TRIG:EDGE:SLOP POS", ":TRIG:SWE NORM", ":TIM:REF CENT"):
        sc.write(cmd)
    sc.query("*OPC?")
    errors(sc, "스코프 설정")

    pg.write(":OUTP1 ON")
    time.sleep(0.5)
    if errors(pg, "출력 ON"):
        raise SystemExit("중단")

    # ---- 1) 레벨: 넓은 시간축 (트리거를 왼쪽에서 1칸)
    # 화면 10칸 = 2.5×폭, 중심을 트리거 뒤 +폭으로 → 약 −0.25W ~ +2.25W 구간
    sc.write(f":TIM:SCAL {WID/4:.6g}")

    def covers(wf):
        xinc, xorg, xref, v = wf
        t0, t1_ = t_of(0, xinc, xorg, xref), t_of(len(v) - 1, xinc, xorg, xref)
        return t0 <= -0.1 * WID and t1_ >= 0.9 * WID

    for pos in (WID, -WID):                 # 위치 부호 규약이 반대면 한 번 뒤집어 재시도
        sc.write(f":TIM:POS {pos:.6g}")
        sc.query("*OPC?")
        time.sleep(0.5)
        wf = acquire2("RAW", show="넓은 시간축")
        if covers(wf[1]):
            break
    else:
        raise SystemExit("레벨 측정 구간을 화면에 못 담음 → 시간축 확인")
    L = {1: [], 2: []}
    for a in range(5):
        wf = acquire2()
        for ch in (1, 2):
            L[ch].append(levels(wf[ch], 0.0))
    b1 = statistics.mean(x[0] for x in L[1]); t1 = statistics.mean(x[1] for x in L[1])
    b2 = statistics.mean(x[0] for x in L[2]); t2 = statistics.mean(x[1] for x in L[2])
    A1, A2 = t1 - b1, t2 - b2
    k = A2 / A1
    print(f"\n레벨: CH1 기저 {b1*1e3:.1f} mV / 상단 {t1*1e3:.1f} mV (진폭 {A1*1e3:.1f} mV),"
          f"  CH2 기저 {b2*1e3:.1f} mV / 상단 {t2*1e3:.1f} mV (진폭 {A2*1e3:.1f} mV),  k = CH2/CH1 = {k:.5f}")
    if A1 < 0.2 * HIGH:
        raise SystemExit("CH1 진폭이 너무 작음 → 연결 확인")
    if A2 < 0.05 * A1:
        print("  ! CH2 진폭이 CH1의 5% 미만 → ITO 경로가 끊겼거나 저항이 매우 큼")
    tr2 = float("nan")   # 상승 시간은 확대 획득에서 잼

    # ---- 2) 지연: 5 ns/div 확대, 상승·하강
    thr1, thr2 = (b1 + t1) / 2, (b2 + t2) / 2
    sc.write(f":TRIG:EDGE:LEV {thr1:.4f}")
    D = {}
    for slope, rising in (("POS", True), ("NEG", False)):
        sc.write(f":TRIG:EDGE:SLOP {slope}")
        sc.write(":TIM:SCAL 5E-9")
        sc.write(":TIM:REF CENT")
        sc.write(":TIM:POS 10E-9")
        sc.query("*OPC?")
        time.sleep(0.3)
        ds, tr = [], {1: [], 2: []}
        for a in range(N):
            wf = acquire2("NORM", show=("확대 " + ("상승" if rising else "하강")) if a == 0 else "")
            x1 = crossings(wf[1][3], thr1, rising, *wf[1][:3])
            x2 = crossings(wf[2][3], thr2, rising, *wf[2][:3])
            if not x1:
                continue
            c1 = min(x1, key=abs)                     # 트리거(0 s)에 가장 가까운 CH1 교차
            later = [x for x in x2 if x > c1 - 5e-9]
            if later:
                ds.append(later[0] - c1)
            if rising:
                for ch, (b, t) in ((1, (b1, t1)), (2, (b2, t2))):
                    r = rise_time(wf[ch], b, t, c1 - 20e-9)
                    if r == r:
                        tr[ch].append(r)
        if rising and tr[1] and tr[2]:
            tr1m, tr2 = statistics.median(tr[1]), statistics.median(tr[2])
            print(f"  10–90% 상승: CH1 {tr1m*1e9:.2f} ns, CH2 {tr2*1e9:.2f} ns (중앙값)")
        if len(ds) < 3:
            print(f"  {'상승' if rising else '하강'}: 교차를 충분히 못 찾음 ({len(ds)}개) → 시간축/레벨 확인")
            continue
        D[slope] = (statistics.mean(ds), statistics.stdev(ds) / math.sqrt(len(ds)), len(ds))
        m, se, n = D[slope]
        print(f"  {'상승' if rising else '하강'} 지연 CH2−CH1 (원값): {m*1e12:+.1f} ± {se*1e12:.1f} ps (n={n})")
    errors(sc, "측정")

    # ---- 결과
    if MODE == "cal":
        out = {"ch2_imp": CH2_IMP, "high": HIGH, "k": k,
               "d_rise": D.get("POS", (float("nan"),))[0], "d_fall": D.get("NEG", (float("nan"),))[0], "tr2": tr2,
               "date": time.strftime("%Y-%m-%d %H:%M")}
        json.dump(out, open(CAL_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"\n보정 저장 {CAL_FILE}: k_cal={k:.5f}, 지연 상승 {out['d_rise']*1e12:+.1f} ps / 하강 {out['d_fall']*1e12:+.1f} ps")
        print("  k에는 채널 이득 차이·50 Ω 허용차·케이블 손실·클립 접촉이 섞여 있고 측정에서 상쇄됨."
              " 클립을 다시 물고 cal을 2–3번 반복해 k 흔들림을 보면 그게 저항 측정 하한 (k 0.1% ≈ 0.05 Ω)")
    else:
        print("\n=== ITO 경로 결과 ===")
        kc = cal["k"] if cal else 1.0
        if CH2_IMP == "FIFT":
            R = 50.0 * (kc / k - 1)
            # 상단 잡음으로 k 불확도 추정 → R 불확도
            n1 = statistics.mean(x[2] for x in L[1]); n2 = statistics.mean(x[2] for x in L[2])
            dk = k * math.hypot(n1 / A1, n2 / A2) / math.sqrt(5)
            dR = 50.0 * kc / k**2 * dk
            print(f"  경로 저항 R = {R:.2f} Ω  (통계 ±{dR:.2f} Ω, 스코프 50 Ω 입력 허용차 수 % 는 별도)"
                  f"{'' if cal else '  ← 보정 없음'}")
            rows.append(["R(ohm)", R, dR])
        else:
            print(f"  CH2 1 MΩ: 저항 직접 계산 안 함. CH2 상승 {tr2*1e9:.2f} ns → τ ≈ {tr2/2.2*1e9:.2f} ns (≈ R × 케이블·입력 C)")
            rows.append(["CH2 rise(s)", tr2, ""])
        for slope, name in (("POS", "상승"), ("NEG", "하강")):
            if slope in D:
                m, se, n = D[slope]
                ref = (cal["d_rise"] if slope == "POS" else cal["d_fall"]) if cal else 0.0
                print(f"  {name} 지연 (ITO 경로만) {(m-ref)*1e12:+.1f} ± {se*1e12:.1f} ps"
                      f"{'' if cal else '  ← 보정 없음'}")
                rows.append([f"delay_{name}(s)", m - ref, se])
        if tr2 == tr2:
            ref_tr = cal.get("tr2", float("nan")) if cal else float("nan")
            print(f"  CH2 10–90% 상승 {tr2*1e9:.2f} ns (보정 때 {ref_tr*1e9:.2f} ns)")
            rows.append(["CH2 rise(s)", tr2, ""])
        rows.append(["k", k, ""]); rows.append(["k_cal", kc, ""])
        rows.append(["CH1 amp(V)", A1, ""]); rows.append(["CH2 amp(V)", A2, ""])

    print("\nCH2 보호:", sc.query(":CHAN2:PROT?").strip())
finally:
    outputs_off()
    try:
        print("81110A OUT1/OUT2:", pg.query(":OUTP1?").strip(), "/", pg.query(":OUTP2?").strip())
        sc.write(":WAV:POIN:MODE NORM")
        sc.write(":RUN")
    except Exception:
        pass
    if MODE == "meas" and rows:
        with open("ito_link_results.csv", "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["항목", "값(SI)", "불확도(SI)"])
            w.writerows(rows)
        print("결과 저장: ito_link_results.csv")
