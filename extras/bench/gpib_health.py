"""81110A(GPIB 10) + DSO6104A(GPIB 15) 상태 점검 2단계
- 81110A: *TST? 자가 진단, :CAL? 타이밍 자가 교정(VFO/delay/width), 오류 큐, 출력 상태
- DSO6104A: 오류 큐, 채널별 입력 임피던스와 50 Ω 보호 상태, *TST? 자가 진단
출력 ON, *RST, 설정 저장은 하지 않음.
실행 전: 두 장비 모두 30분 예열 권장(81110A 사양 조건), 스코프 입력 케이블은 빼 둘 것.
실행: python gpib_health.py
"""
import time
import pyvisa

PG_ADDR = "GPIB0::10::INSTR"
SCOPE_ADDR = "GPIB0::15::INSTR"

rm = pyvisa.ResourceManager()


def open_inst(addr):
    inst = rm.open_resource(addr)
    inst.timeout = 5000
    inst.write_termination = "\n"
    inst.read_termination = None  # GPIB EOI로 읽기 종료 (종단 문자 경고 방지)
    inst.clear()
    return inst


def q(inst, cmd, timeout=None):
    old = inst.timeout
    if timeout:
        inst.timeout = timeout
    try:
        return inst.query(cmd).strip()
    except Exception as e:
        return f"<실패: {e}>"
    finally:
        inst.timeout = old


def drain_errors(inst, label):
    for _ in range(31):
        err = q(inst, ":SYST:ERR?")
        print(f"  [{label}] ERR: {err}")
        if err.startswith(("+0", "0", "<")):
            break


print("=== 81110A ===")
pg = open_inst(PG_ADDR)
print("  IDN:", q(pg, "*IDN?"))
print("  OPT:", q(pg, "*OPT?"))
drain_errors(pg, "시작 시")
print("  OUT1/OUT2:", q(pg, ":OUTP1?"), "/", q(pg, ":OUTP2?"))
t = time.time()
print("  *TST? (0=통과):", q(pg, "*TST?", timeout=120000), f"({time.time()-t:.1f} s)")
t = time.time()
print("  :CAL? (0=통과):", q(pg, ":CAL?", timeout=120000), f"({time.time()-t:.1f} s)")
drain_errors(pg, "진단 후")
print("  OUT1/OUT2 (진단 후):", q(pg, ":OUTP1?"), "/", q(pg, ":OUTP2?"))
pg.close()

print("\n=== DSO6104A ===")
sc = open_inst(SCOPE_ADDR)
print("  IDN:", q(sc, "*IDN?"))
print("  OPT:", q(sc, "*OPT?"))
drain_errors(sc, "시작 시")
for ch in range(1, 5):
    print(f"  CH{ch}: IMP={q(sc, f':CHAN{ch}:IMP?')}  PROT={q(sc, f':CHAN{ch}:PROT?')}")
t = time.time()
print("  *TST? (0=통과):", q(sc, "*TST?", timeout=180000), f"({time.time()-t:.1f} s)")
drain_errors(sc, "진단 후")
sc.close()
