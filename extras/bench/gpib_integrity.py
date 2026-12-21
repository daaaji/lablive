"""GPIB/USB/LAN 데이터 무결성 반복 시험: 장비마다 *IDN?을 번갈아 N번 보내고 응답이 한 글자라도 바뀌는지 셈
틀린 응답은 기준과 바이트별 XOR(어느 비트가 뒤집혔는지)로 표시
실행: python gpib_integrity.py [반복횟수, 기본 500] [리소스 ...]
  리소스를 안 주면 81110A(GPIB 10) + DSO6104A(GPIB 15)
  예) python gpib_integrity.py 1000 GPIB0::10::INSTR GPIB0::24::INSTR   (81110A + 2400)
      python gpib_integrity.py 1000 "USB0::0x0957::<PID>::MY44001915::INSTR"
"""
import sys
import time
import pyvisa

N = int(sys.argv[1]) if len(sys.argv) > 1 else 500
if len(sys.argv) > 2:
    ADDRS = {a: a for a in sys.argv[2:]}
else:
    ADDRS = {"81110A": "GPIB0::10::INSTR", "DSO6104A": "GPIB0::15::INSTR"}

rm = pyvisa.ResourceManager()
print("USB/LAN 장비:", [r for r in rm.list_resources("?*") if not r.startswith(("GPIB", "ASRL"))])
inst, ref, bad = {}, {}, {}
for name, a in ADDRS.items():
    try:
        i = rm.open_resource(a)
        i.timeout = 5000
        i.write_termination = "\n"
        i.read_termination = None
        i.clear()
        i.write("*CLS")
        # 기준값 자체가 깨질 수 있으므로 5번 읽어 가장 많이 나온 값으로
        reads = [i.query("*IDN?") for _ in range(5)]
        r = max(set(reads), key=reads.count)
    except pyvisa.errors.VisaIOError as e:
        print(f"{name} ({a}) 응답 없음 → 건너뜀: {e.abbreviation}")
        continue
    inst[name] = i
    ref[name] = r
    bad[name] = []
    print(f"{name} 기준: {r!r}")
if not inst:
    raise SystemExit("응답하는 장비가 없음")


def show_diff(a, b):
    out = []
    for k, (x, y) in enumerate(zip(a, b)):
        if x != y:
            out.append(f"  위치 {k}: {x!r}->{y!r}  XOR=0b{ord(x) ^ ord(y):08b}")
    if len(a) != len(b):
        out.append(f"  길이 {len(a)} -> {len(b)}")
    return "\n".join(out)


t0 = time.time()
for n in range(N):
    for name, i in inst.items():
        try:
            r = i.query("*IDN?")
        except pyvisa.errors.VisaIOError as e:
            bad[name].append((n, f"<{e.abbreviation}>"))
            print(f"[{n}] {name} 통신 오류 {e.abbreviation}")
            i.clear()
            continue
        if r != ref[name]:
            bad[name].append((n, r))
            print(f"[{n}] {name} 불일치: {r!r}\n{show_diff(ref[name], r)}")
    if (n + 1) % 100 == 0:
        print(f"  {n + 1}/{N}  ({time.time() - t0:.0f} s)")

print("\n=== 결과 ===")
for name, i in inst.items():
    nbytes = N * len(ref[name])
    print(f"{name}: 불일치/오류 {len(bad[name])}/{N}회, 약 {nbytes/1000:.0f} kB 전송")
    print(f"  ERR 큐: {i.query(':SYST:ERR?').strip()}")
    i.close()
