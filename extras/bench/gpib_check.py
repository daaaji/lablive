"""GPIB 버스 점검 (읽기 전용 쿼리만 보냄: *RST/설정 변경 없음)
대상: Agilent DSO6104A, Agilent 81110A (NI GPIB-USB-HS 데이지체인)
실행: python gpib_check.py
필요: NI-488.2 + NI-VISA 드라이버, pip install pyvisa
"""
import pyvisa

def q(inst, cmd):
    try:
        return inst.query(cmd).strip()
    except Exception as e:
        return f"<실패: {type(e).__name__}: {e}>"

rm = pyvisa.ResourceManager()
print("VISA:", rm.visalib)

res = rm.list_resources("GPIB?*::INSTR")
print("GPIB 장비:", res if res else "없음")
if not res:
    print("-> 장비 전원, GPIB-USB-HS 드라이버(NI MAX에서 GPIB0 보이는지), 케이블 확인")
    raise SystemExit

for r in res:
    print("\n==", r)
    try:
        inst = rm.open_resource(r)
    except Exception as e:
        print("  열기 실패:", e)
        continue
    inst.timeout = 3000
    inst.read_termination = "\n"
    inst.write_termination = "\n"
    try:
        inst.clear()  # 장비 입출력 버퍼만 비움 (설정은 그대로)
    except Exception as e:
        print("  clear 실패:", e)

    idn = q(inst, "*IDN?")
    print("  IDN:", idn)
    print("  STB/ESR:", q(inst, "*STB?"), "/", q(inst, "*ESR?"))

    # 오류 큐 비우면서 출력 (최대 10개)
    for _ in range(10):
        err = q(inst, ":SYST:ERR?")
        print("  ERR:", err)
        if err.startswith(("+0", "0")) or err.startswith("<"):
            break

    if "81110" in idn:
        # 펄스 출력이 켜져 있는지 확인 (DUT 연결 전 필수)
        for ch in (1, 2):
            print(f"  OUT{ch}:", q(inst, f":OUTP{ch}?"))
    if "6104" in idn or "DSO6" in idn:
        print("  옵션:", q(inst, "*OPT?"))
        print("  트리거 상태:", q(inst, ":OPER:COND?"))
    inst.close()

print("\n주소 두 개가 다 안 보이면: 두 장비 GPIB 주소가 겹치는지(각 장비 프런트 패널에서 확인) 먼저 볼 것")
