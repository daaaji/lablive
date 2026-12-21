"""DSO6104A USB(USBTMC) 연결 점검
1) *IDN? N회 반복 비교 (gpib_integrity.py와 같은 방식)
2) 파형 바이너리 반복 비교: 한 번 획득 후 STOP 상태에서 같은 파형을 M회 읽어 바이트 단위로 대조
   (멈춘 화면이라 매번 같아야 함 → 한 바이트라도 다르면 전송 오류)

바뀌는 스코프 설정: 트리거 스윕 AUTO, 파형 소스 CH1, 형식 BYTE, 점 수 1000, 끝나면 STOP 상태
권장: 앞판 Probe Comp 단자를 CH1에 연결 (값이 다양해야 비트 시험이 됨)

실행: python scope_usb_test.py [IDN 반복, 기본 2000] [파형 반복, 기본 200] [리소스, 생략 시 자동 검색]
"""
import sys
import time
import pyvisa

N_IDN = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
N_WAV = int(sys.argv[2]) if len(sys.argv) > 2 else 200

rm = pyvisa.ResourceManager()
usb = rm.list_resources("USB?*INSTR")
print("USB 장비:", usb)
if len(sys.argv) > 3:
    res = sys.argv[3]
else:
    cands = [r for r in usb if "MY44001915" in r] or [r for r in usb if "0x0957" in r.lower()]
    if not cands:
        raise SystemExit("스코프 USB 리소스를 못 찾음 → 케이블(DEVICE 포트), Utility→I/O→Control의 USB 체크, 장치 관리자 확인")
    res = cands[0]
print("사용:", res)

sc = rm.open_resource(res)
sc.timeout = 10000
sc.write_termination = "\n"
sc.read_termination = None
sc.clear()
sc.write("*CLS")


def bitdiff(a: bytes, b: bytes):
    """다른 바이트 수, 비트별 뒤집힘 횟수"""
    nbyte, bits = 0, [0] * 8
    for x, y in zip(a, b):
        if x != y:
            nbyte += 1
            d = x ^ y
            for k in range(8):
                if d >> k & 1:
                    bits[k] += 1
    return nbyte, bits


# ---- 1) *IDN? 반복
reads = [sc.query("*IDN?") for _ in range(5)]
ref = max(set(reads), key=reads.count)
print(f"\n[1] *IDN? 기준: {ref!r}")
bad = 0
t0 = time.time()
for n in range(N_IDN):
    r = sc.query("*IDN?")
    if r != ref:
        bad += 1
        nb, bits = bitdiff(ref.encode(), r.encode())
        print(f"  [{n}] 불일치 {r!r}  (바이트 {nb}, DIO1..8 뒤집힘 {bits})")
dt = time.time() - t0
print(f"  결과: {bad}/{N_IDN} 불일치, {dt:.1f} s ({N_IDN/dt:.0f} 회/s)")


# ---- 2) 파형 반복
def read_block(cmd):
    sc.write(cmd)
    raw = sc.read_raw()
    if raw[:1] != b"#":
        raise ValueError(f"블록 헤더 아님: {raw[:20]!r}")
    nd = int(raw[1:2])
    ln = int(raw[2:2 + nd])
    data = raw[2 + nd:2 + nd + ln]
    if len(data) != ln:
        raise ValueError(f"길이 불일치: 헤더 {ln}, 받은 {len(data)}")
    return data


print("\n[2] 파형 반복 읽기")
sc.write(":TRIG:SWE AUTO")
sc.write(":RUN")
time.sleep(1.0)
sc.write(":STOP")
sc.query("*OPC?")
sc.write(":WAV:SOUR CHAN1")
sc.write(":WAV:FORM BYTE")
sc.write(":WAV:POIN 1000")
print("  PREAMBLE:", sc.query(":WAV:PRE?").strip())
w0 = read_block(":WAV:DATA?")
print(f"  기준 파형 {len(w0)} 바이트, 서로 다른 값 {len(set(w0))}개 (최소 {min(w0)}, 최대 {max(w0)})")
if len(set(w0)) < 10:
    print("  ! 값 종류가 적음 → CH1에 Probe Comp 신호를 넣으면 시험이 더 엄격해짐")

wbad, total_bits = 0, [0] * 8
t0 = time.time()
for n in range(N_WAV):
    try:
        w = read_block(":WAV:DATA?")
    except Exception as e:
        wbad += 1
        print(f"  [{n}] 읽기 오류: {e}")
        sc.clear()
        continue
    if w != w0:
        wbad += 1
        nb, bits = bitdiff(w0, w)
        total_bits = [a + b for a, b in zip(total_bits, bits)]
        print(f"  [{n}] 불일치: 바이트 {nb}개, 길이 {len(w)}, DIO1..8 뒤집힘 {bits}")
dt = time.time() - t0
kb = N_WAV * len(w0) / 1000
print(f"  결과: {wbad}/{N_WAV} 불일치, {kb:.0f} kB, {dt:.1f} s ({kb/dt:.0f} kB/s)")
if wbad:
    print(f"  비트별 누적 뒤집힘 DIO1..8: {total_bits}")

print("\nERR 큐:", sc.query(":SYST:ERR?").strip())
sc.close()
