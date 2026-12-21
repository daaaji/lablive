"""lablive — 연구실 계측 모듈 (RS-232 / GPIB 장비 드라이버 + 샘플링 + 안정도 판정 + 실시간 화면).

계층 (아래로 갈수록 장비와 무관):
  serialdev     RS-232 포트 탐색, lock 걸린 write/query, 재연결
  gpibdev       GPIB (NI-VISA / pyvisa) 리소스 탐색, lock 걸린 write/query, 재연결 (선택 의존성)
  newport1936   1936-R 드라이버 (광전류, RS-232)
  keithley2400  2400 드라이버 (정전류·정전압 구동, RS-232 / GPIB 듀얼 모드, *OPC? 동기화)
  sampler       장비 1대 = 스레드 1개 주기 샘플링 → 버퍼 + CSV
  stability     (t, y)만 받는 안정도 판정 (window drift + 다중지수 최종값 예측)
  thermfit      다중 지수 피팅 / settling 외삽
  led_session   위를 묶은 LED 구동 세션 (안전 점검, watchdog, 원복)
  liveplot      세션을 읽어 그리는 실시간 화면 (matplotlib)
  profiles      광원 프로파일 (장비 설정 + 전류별 기준 열 모델 + 회차 목록) JSON
  runfit        회차 폴더(live/settle 형식) → 시계열 + 열 모델 요약 (runfit.json 캐시)
  history       한 프로파일의 회차 비교 표/그림
  ivsweep       I-V-L 스윕 (새 LED 특성 파악, 발진 구간 검출)
  config        데이터 폴더 (LABLIVE_HOME)
  sim           장비 없는 시뮬레이터 (--sim, RS-232 + GPIB 2400)
  cli/          명령: led-live, led-iv, led-profile, led-check, led-gui, led-pulses, led-k2400, lablive-selftest
"""
__version__ = "0.9.0b8"

_EXPORTS = {
    "Keithley2400": (".keithley2400", "Keithley2400"),
    "GpibDevice": (".gpibdev", "GpibDevice"),
    "LedSession": (".led_session", "LedSession"),
    "fmt_t": (".led_session", "fmt_t"),
    "status_line": (".led_session", "status_line"),
    "Newport1936": (".newport1936", "Newport1936"),
    "BW": (".newport1936", "BW"),
    "FS": (".newport1936", "FS"),
    "Sampler": (".sampler", "Sampler"),
    "Profile": (".profiles", "Profile"),
    "StabilityTracker": (".stability", "StabilityTracker"),
}

__all__ = list(_EXPORTS)


def __getattr__(name):
    if name in _EXPORTS:
        import importlib
        mod, attr = _EXPORTS[name]
        val = getattr(importlib.import_module(mod, __name__), attr)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
