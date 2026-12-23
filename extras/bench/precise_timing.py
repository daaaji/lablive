"""81110A 주기·폭 정밀 검증 (스코프 원본 파형 + 50% 교차 시각 보간)

방법
- 스코프를 STOP(:DIGitize)한 뒤 RAW 모드로 수집 메모리 원본(최대 200만 점)을 받음
- 상·하단 레벨의 중간(50%)을 지나는 시각을 샘플 사이 선형 보간으로 구함 (히스테리시스로 잡음 교차 제거)
- 주기 = 상승 에지 시각들의 직선 기울기(최소제곱), 폭 = 각 펄스의 하강 − 상승 평균
- 주기 지터 = 연속 에지 간격의 표준편차 (스코프 잡음 포함 → 상한값)
- 스코프 타임베이스 자체 오차를 지우려고, 같은 설정에서 VFO 주기를 PLL 주기와 비교 (PLL 사양 ±0.01%)

연결: 81110A OUTPUT 1 → 스코프 CH1 (50 Ω). 레벨 0/1.0 V. 끝나거나 오류 시 출력 OFF
바뀌는 설정: 81110A *RST 후 설정, 스코프 CH1·타임베이스·트리거·획득 NORM·파형 RAW
결과: 화면 + precise_timing_results.csv. 폭이 튀는 획득은 원본 파형을 raw_<경우>_<n>.bin/.txt로 저장
실행: python precise_timing.py [반복 획득 수, 기본 3] [경우 이름 일부, 예: 1us/100ns] [설정 후 대기 s, 기본 2] [dump]
  dump: 경우마다 첫 획득의 원본 파형을 항상 raw_*.bin/.txt로 저장
"""
import csv
import math
import statistics
import sys
import time
import os
import pyvisa

N_ACQ = int(sys.argv[1]) if len(sys.argv) > 1 else 3
ONLY = sys.argv[2] if len(sys.argv) > 2 else ""
SETTLE = float(sys.argv[3]) if len(sys.argv) > 3 else 2.0
DUMP = "dump" in sys.argv[4:]
PG_ADDR = "GPIB0::10::INSTR"
MAX_POINTS = 2000000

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


def acquire():
    """단발 획득(STOP 상태) 후 원본 기록 요청. 원본은 멈춘 상태에서만 받을 수 있음 (매뉴얼 p.648)"""
    sc.write(":DIG CHAN1")
    sc.query("*OPC?")
    sc.write(":WAV:POIN:MODE RAW")
    avail = int(float(sc.query(":ACQ:POIN?")))
    sc.write(f":WAV:POIN {min(avail, MAX_POINTS)}")
    sc.query("*OPC?")
    pre = [float(x) for x in sc.query(":WAV:PRE?").split(",")]
    data = read_block(":WAV:DATA?")
    return pre, data


def find_edges(codes, pre):
    """50% 교차 시각(초) 목록: rises, falls. 레벨은 코드 분포에서 추정"""
    xinc, xorg, xref = pre[4], pre[5], pre[6]
    srt = sorted(codes[::max(1, len(codes) // 200000)])
    mean = sum(srt) / len(srt)
    lo_vals = [v for v in srt if v < mean]
    hi_vals = [v for v in srt if v >= mean]
    base, top = statistics.median(lo_vals), statistics.median(hi_vals)
    amp = top - base
    mid = (top + base) / 2
    lo_th, hi_th = base + 0.2 * amp, top - 0.2 * amp
    rises, falls = [], []
    state = None
    cand_r = cand_f = None
    prev = codes[0]
    for i in range(1, len(codes)):
        v = codes[i]
        if prev <= mid < v:
            cand_r = i - 1
        elif prev > mid >= v:
            cand_f = i - 1
        if v > hi_th:
            if state == "low" and cand_r is not None:
                k = cand_r
                t = xorg + ((k - xref) + (mid - codes[k]) / (codes[k + 1] - codes[k])) * xinc
                rises.append(t)
            state = "high"
        elif v < lo_th:
            if state == "high" and cand_f is not None:
                k = cand_f
                t = xorg + ((k - xref) + (codes[k] - mid) / (codes[k] - codes[k + 1])) * xinc
                falls.append(t)
            state = "low"
        prev = v
    return rises, falls, amp


def fit_period(ts):
    """에지 시각 → 주기(기울기), 표준오차, 주기 지터(연속 간격 표준편차)"""
    d = [b - a for a, b in zip(ts, ts[1:])]
    p0 = statistics.median(d)
    ks = [round((t - ts[0]) / p0) for t in ts]
    n = len(ts)
    kbar, tbar = sum(ks) / n, sum(ts) / n
    sxx = sum((k - kbar) ** 2 for k in ks)
    P = sum((k - kbar) * (t - tbar) for k, t in zip(ks, ts)) / sxx
    res = [t - (tbar + P * (k - kbar)) for k, t in zip(ks, ts)]
    s = math.sqrt(sum(r * r for r in res) / (n - 2))
    jit = statistics.stdev(d) if len(d) > 2 else float("nan")
    return P, s / math.sqrt(sxx), jit


def pulse_widths(rises, falls):
    ws, j = [], 0
    for r in rises:
        while j < len(falls) and falls[j] <= r:
            j += 1
        if j < len(falls):
            ws.append(falls[j] - r)
    return ws


# (이름, 소스, 주기, 폭, 스코프 s/div) — 화면 10칸에 약 100주기
CASES = [
    ("1us/100ns", 1e-6, 100e-9, 10e-6),
    ("100ns/20ns", 100e-9, 20e-9, 1e-6),
    ("10us/1us", 10e-6, 1e-6, 100e-6),
]

input("81110A OUTPUT 1 → 스코프 CH1만 연결돼 있는지 확인 후 Enter (중단: Ctrl+C) ")
rows = []
try:
    outputs_off()
    pg.write("*RST")
    pg.write("*CLS")
    pg.query("*OPC?")
    for cmd in (":HOLD VOLT", ":VOLT1:LIM:STAT OFF", ":OUTP1:IMP 50OHM", ":OUTP1:IMP:EXT 50OHM",
                ":VOLT1:HIGH 1.0", ":VOLT1:LOW 0", ":ARM:SOUR IMM", ":TRIG:COUN 1", ":DIG:PATT OFF",
                ":PULS:TRAN1:TRA:AUTO ON"):
        pg.write(cmd)
    pg.query("*OPC?")
    if errors(pg, "81110A 초기화"):
        raise SystemExit("중단")
    hi, lo = float(pg.query(":VOLT1:HIGH?")), float(pg.query(":VOLT1:LOW?"))
    if not (-0.2 <= lo <= hi <= 1.2):
        raise SystemExit(f"레벨 {lo}~{hi} V가 범위 밖 → 중단")
    print("81110A :CAL? (0=통과):", pg.query(":CAL?").strip())

    for cmd in ("*CLS", ":TIM:MODE MAIN", ":ACQ:TYPE NORM", ":CHAN1:DISP ON", ":CHAN1:PROB 1", ":CHAN1:COUP DC",
                ":CHAN1:IMP FIFT", ":CHAN1:SCAL 0.2", ":CHAN1:OFFS 0.5", ":TIM:REF CENT", ":TIM:POS 0",
                ":TRIG:MODE EDGE", ":TRIG:EDGE:SOUR CHAN1", ":TRIG:EDGE:LEV 0.5", ":TRIG:EDGE:SLOP POS",
                ":TRIG:SWE NORM", ":WAV:SOUR CHAN1", ":WAV:FORM BYTE", ":WAV:POIN:MODE RAW"):
        sc.write(cmd)
    sc.query("*OPC?")
    errors(sc, "스코프 초기화")

    pg.write(":OUTP1 ON")
    time.sleep(0.5)
    if errors(pg, "출력 ON"):
        raise SystemExit("중단")

    for name, per, wid, tb in CASES:
        if ONLY and ONLY not in name:
            continue
        res = {}
        for src in ("INT", "INT2"):        # VFO, PLL
            label = f"{'VFO' if src == 'INT' else 'PLL'} {name}"
            print(f"\n== {label}")
            pg.write(f":TRIG:SOUR {src}")
            cur = float(pg.query(":PULS:PER?"))
            seq = ([f":PULS:WIDT1 {wid:.6g}", f":PULS:PER {per:.6g}"] if per < cur
                   else [f":PULS:PER {per:.6g}", f":PULS:WIDT1 {wid:.6g}"])
            for cmd in seq + [":PULS:TRAN1 2E-9"]:
                pg.write(cmd)
            pg.query("*OPC?")
            if errors(pg, label):
                rows.append([label, "", "", "", "", "", "", "", "81110A 설정 오류"])
                continue
            sc.write(f":TIM:SCAL {tb:.6g}")
            sc.query("*OPC?")
            time.sleep(SETTLE)

            # 첫 획득으로 샘플 간격 확인 → 에지가 4샘플 이상 걸치도록 전이 시간 조정
            pre, data = acquire()
            xinc = pre[4]
            if len(data) < 10000 or xinc > wid / 20:
                print(f"  ! 원본 기록이 아님 (점 수 {len(data)}, 샘플 간격 {xinc*1e9:.2f} ns) → 이 경우 분석 안 함")
                errors(sc, label)
                rows.append([label, "", "", "", "", "", "", "", "", "", "", "원본 아님", ""])
                continue
            tran = 2e-9
            if tran < 4 * xinc:
                tran = min(4 * xinc, wid / 5)
                pg.write(f":PULS:TRAN1 {tran:.6g}")
                pg.query("*OPC?")
                errors(pg, label + " 전이")
            print(f"  점 수 {len(data)}, 샘플 간격 {xinc*1e12:.0f} ps, 전이 {tran*1e9:.2f} ns, 획득 형식 {sc.query(':WAV:POIN:MODE?').strip()}")
            print(f"  81110A 되읽기: 소스 {pg.query(':TRIG:SOUR?').strip()}, 주기 {pg.query(':PULS:PER?').strip()},"
                  f" 폭 {pg.query(':PULS:WIDT1?').strip()}, 지연 {pg.query(':PULS:DEL1?').strip()},"
                  f" 이중펄스 {pg.query(':PULS:DOUB1?').strip()}, 전이 {pg.query(':PULS:TRAN1?').strip()}/{pg.query(':PULS:TRAN1:TRA?').strip()},"
                  f" 경고 {pg.query(':SYST:WARN:STR?').strip()}")

            Ps, Pses, jits, Ws, Wses = [], [], [], [], []
            for a in range(N_ACQ):
                pre, data = acquire()
                if len(data) < 10000 or pre[4] > wid / 20:
                    print(f"  획득 {a}: 원본 아님 (점 수 {len(data)}) → 건너뜀")
                    continue
                rises, falls, amp = find_edges(data, pre)
                if len(rises) < 10:
                    print(f"  획득 {a}: 상승 에지 {len(rises)}개 → 부족")
                    continue
                P, Pse, jit = fit_period(rises)
                ws = pulse_widths(rises, falls)
                wmed = statistics.median(ws)
                odd = [w for w in ws if abs(w - wmed) > 0.05 * wid + 1e-9]
                good = [w for w in ws if abs(w - wmed) <= 0.05 * wid + 1e-9]
                W = statistics.mean(good)
                Wse = statistics.stdev(good) / math.sqrt(len(good)) if len(good) > 2 else float("nan")
                d = [b - a2 for a2, b in zip(rises, rises[1:])]
                dmed = statistics.median(d)
                odd_p = [x for x in d if abs(x - dmed) > 0.01 * per + 1e-9]
                Ps.append(P); Pses.append(Pse); jits.append(jit); Ws.append(W); Wses.append(Wse)
                print(f"  획득 {a}: 상승 {len(rises)} / 하강 {len(falls)}개, 진폭 {amp*pre[7]:.3f} V, 주기 {P*1e9:.5f} ns ±{Pse*1e12:.2f} ps,"
                      f" 폭(정상 {len(good)}개) {W*1e9:.4f} ns ±{Wse*1e12:.1f} ps, 주기 지터 {jit*1e12:.1f} ps rms")
                print(f"          폭 최소/중앙/최대 {min(ws)*1e9:.3f}/{wmed*1e9:.3f}/{max(ws)*1e9:.3f} ns,"
                      f" 튀는 폭 {len(odd)}개, 튀는 간격 {len(odd_p)}개 (간격 최소/최대 {min(d)*1e9:.3f}/{max(d)*1e9:.3f} ns)")
                if odd or odd_p or (DUMP and a == 0):
                    tag = f"raw_{label.replace(' ', '_').replace('/', '-')}_{a}"
                    with open(tag + ".bin", "wb") as fh:
                        fh.write(data)
                    with open(tag + ".txt", "w", encoding="utf-8") as fh:
                        fh.write("preamble=" + ",".join(str(x) for x in pre) + "\n")
                        fh.write("odd_widths_ns=" + ",".join(f"{w*1e9:.3f}" for w in odd[:200]) + "\n")
                        fh.write("odd_intervals_ns=" + ",".join(f"{x*1e9:.3f}" for x in odd_p[:200]) + "\n")
                    print(f"          → 원본 저장 {tag}.bin/.txt")
            errors(sc, label)
            if not Ps:
                rows.append([label, "", "", "", "", "", "", "", "에지 부족"])
                continue
            P, W = statistics.mean(Ps), statistics.mean(Ws)
            Pspread = statistics.stdev(Ps) if len(Ps) > 1 else 0.0
            Wspread = statistics.stdev(Ws) if len(Ws) > 1 else 0.0
            jit = statistics.mean(jits)
            res[src] = P
            p_dev = (P / per - 1) * 1e6
            w_dev = W - wid
            p_spec = 5000 if src == "INT" else 100                  # ppm
            w_spec = 0.005 * wid + 250e-12
            j_spec = (1e-4 if src == "INT" else 1e-5) * per + 15e-12
            print(f"  → 주기 {P*1e9:.5f} ns (설정 대비 {p_dev:+.1f} ppm, 사양 ±{p_spec} ppm, 획득 간 흩어짐 {Pspread/per*1e6:.2f} ppm)")
            print(f"  → 폭(튀는 값 제외) {W*1e9:.4f} ns (차이 {w_dev*1e12:+.0f} ps, 사양 ±{w_spec*1e12:.0f} ps, 흩어짐 {Wspread*1e12:.1f} ps)")
            print(f"  → 주기 지터 {jit*1e12:.1f} ps rms (사양 {j_spec*1e12:.0f} ps, 측정값은 스코프 잡음 포함 상한)")
            rows.append([label, per, P, p_dev, p_spec, wid, W, w_dev, w_spec, jit, j_spec,
                         "OK" if abs(p_dev) <= p_spec else "주기 범위 밖",
                         "OK" if abs(w_dev) <= w_spec else "폭 범위 밖"])
        if "INT" in res and "INT2" in res:
            rel = (res["INT"] / res["INT2"] - 1) * 1e6
            print(f"\n  ★ {name}: VFO/PLL 주기 비 {rel:+.1f} ppm (스코프 타임베이스 오차 상쇄, VFO 사양 ±5000 ppm)")
            rows.append([f"VFO/PLL {name}", per, "", rel, 5000, "", "", "", "", "", "",
                         "OK" if abs(rel) <= 5000 else "범위 밖", ""])

    print("\nCH1 보호(끝):", sc.query(":CHAN1:PROT?").strip())
finally:
    outputs_off()
    try:
        print("81110A OUT1/OUT2:", pg.query(":OUTP1?").strip(), "/", pg.query(":OUTP2?").strip())
        sc.write(":WAV:POIN:MODE NORM")
        sc.write(":RUN")
    except Exception:
        pass
    with open("precise_timing_results.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["경우", "설정 주기(s)", "측정 주기(s)", "주기 편차(ppm)", "주기 사양(ppm)", "설정 폭(s)",
                    "측정 폭(s)", "폭 차이(s)", "폭 사양(s)", "주기 지터(s)", "지터 사양(s)", "주기 판정", "폭 판정"])
        w.writerows(rows)
    print("결과 저장: precise_timing_results.csv")
