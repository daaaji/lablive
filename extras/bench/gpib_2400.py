"""Keithley 2400 GPIB 명령 모드 진입 스크립트 (lablive.cli.k2400 래퍼).

lablive 패키지가 설치되지 않은 환경(pyvisa만 설치된 벤치 PC 등)에서도
저장소 루트의 lablive/keithley2400.py, lablive/gpibdev.py, lablive/cli/k2400.py를 직접 불러 실행한다.

사용 예:
  python gpib_2400.py                              # 읽기 전용 상태 점검 (GPIB 자동 탐색)
  python gpib_2400.py scan                         # GPIB 버스 전체 장비 탐색
  python gpib_2400.py off                          # 비상/안전 OUTPUT OFF
  python gpib_2400.py cmd "*IDN?" ":OUTP?"         # SCPI 명령/쿼리 실행
  python gpib_2400.py repl                         # 대화형 GPIB 명령 콘솔
  python gpib_2400.py -p GPIB0::24::INSTR speed    # GPIB 속도 측정 (0 A, 2 V 상한)
  python gpib_2400.py --sim repl                   # 장비 없이 시뮬레이터로 연습
"""
import os
import sys

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _ROOT not in sys.path and os.path.isdir(os.path.join(_ROOT, "lablive")):
    sys.path.insert(0, _ROOT)

from lablive.cli.k2400 import entry  # noqa: E402

if __name__ == "__main__":
    entry()
