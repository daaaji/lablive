"""lablive 범용 계측 플랫폼 코어 계층.

구성:
  bus     물리 버스별 전용 워커 + 우선순위 큐 (EMERGENCY > CONTROL > BULK > POLL)
  driver  역할(Capability) 인터페이스 + 모델별 YAML 명령 스펙 + Python 안전 훅
  bench   bench.yaml + 자동(*IDN?)/수동 바인딩 + 사용자 확장 폴더 로더
  safety  2단계 안전(경고 체크 / 절대 상한 차단) + 관리자 PIN 잠금 limits.json
  store   SQLite(lablive.db) 통합 저장 (회차, 시계열, 압축 파형, 감사 로그)
  export  체크 항목 선택 내보내기 (.xlsx 다중 시트 / CSV 폴더 / CSV ZIP)
  recipe  Python 레시피 + 파라미터 선언 + 실행 컨텍스트 (자동 safe_off)
"""
