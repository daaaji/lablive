"""GPIB 주소를 1~30번까지 하나씩 직접 물어봄 (보조 주소 없이, *IDN?만 보냄)
list_resources() 목록에 기대지 않는 점검용. 실행: python gpib_scan.py
"""
import pyvisa

rm = pyvisa.ResourceManager()

# 버스 초기화(IFC): 장비들의 talk/listen 지정 상태만 풀고 설정은 그대로 둠
try:
    bus = rm.open_resource("GPIB0::INTFC")
    bus.send_ifc()
    bus.close()
    print("IFC 보냄")
except Exception as e:
    print("IFC 실패:", e)

for pad in range(1, 31):
    r = f"GPIB0::{pad}::INSTR"
    inst = None
    try:
        inst = rm.open_resource(r)
        inst.timeout = 800
        inst.read_termination = "\n"
        inst.write_termination = "\n"
        print(f"{pad:2d}  {inst.query('*IDN?').strip()}")
    except pyvisa.errors.VisaIOError as e:
        print(f"{pad:2d}  -- {e.abbreviation}")
    finally:
        if inst is not None:
            inst.close()
