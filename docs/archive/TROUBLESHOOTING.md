# 개발 중 발생한 문제와 해결 방법

[개발 기록](DEVELOPMENT_LOG.md) · [개발 체크리스트](../../IMPROVEMENTS.md)

> 2026-12-22 개발 기록에서 분리한 내용입니다. 현재 작업 상태는 개발 체크리스트에서 확인하세요.

| 증상 / 문제 | 원인 | 해결 방법 |
|---|---|---|
| `normalize_gpib_spec('gpib24')` 어설션 실패 | 정규식의 greedy `(\d*)` 그룹이 `24`까지 삼켜 파싱 오류 발생 | `lablive/gpibdev.py`에서 구분자 있는 패턴(`_GPIB_SEP`)과 없는 패턴(`_GPIB_NOSEP`)으로 분리 |
| `lablive-selftest` 후 `~/.lablive.json`의 `k` 포트가 `GPIB0::24::INSTR`로 덮어써짐 | `--sim` 모드에서도 최근 포트 기억 함수가 실행됨 | `keithley2400._remember_k_port` 및 `serialdev.remember_port`에 `sim.installed()` 가드 추가 |
| 내장 드라이버/레시피 동적 로드 시 `ImportError: attempted relative import` | `spec_from_file_location`으로 로드하면 패키지 컨텍스트가 없어 상대 import 실패 | 내장 모듈(`is_user=False`)은 `importlib.import_module` 사용, 사용자 플러그인(`is_user=True`)만 `spec_from_file_location` 사용 |
| Windows에서 임시 `lablive.db` 삭제 시 `PermissionError [WinError 32]` 및 `ResourceWarning` | Python `sqlite3`의 `with conn:`은 트랜잭션 커밋/롤백만 수행하고 연결을 닫지 않음 | `LabStore._connect()`를 `@contextlib.contextmanager`로 바꾸고 `finally: conn.close()` 명시 |
| `lablive bench scan` 실행 시 RS-232(`COM7`)만 보이고 GPIB/USB가 누락됨 | `pyvisa`가 선택 의존성에만 있었고 `_scan_visa`가 `ImportError`를 조용히 무시함 | `pyvisa>=1.13`을 기본 의존성으로 승격하고 `_scan_visa`/`scan_all_buses`에 `warn` 콜백 추가 (`843f6b9`) |
| `cmd.exe`에서 `lablive export <run_id>` 실행 시 `The system cannot find the file specified.` | `cmd.exe`에서 `<`가 표준 입력 리다이렉션 기호로 해석됨 | 플레이스홀더 `< >` 생략 안내 및 `latest`, `-1`, `-N` 단축 회차 참조 기능 도입 |
| 다중 회차 Excel 내보내기 시 시트명이 `20261221_150224_148_tdr_tdr_w_1`처럼 31자에서 절삭됨 | `f"{rid}_{s['name']}"` 조합이 너무 길었음 | 조건 태그 우선(`dark_300K_iv`), 없으면 `HHMMSS_<item>` 축약 명명 + 중복 방지 접미사 적용 |
| `--sim` 모드에서 `pulse_scope` / `ito_link` 측정 시 81110A 설정 변경이 DSO6104A 파형에 반영되지 않음 | 두 가상 장비의 `SimBusTransport._state`가 분리되어 있었음 | `BusManager._sim_shared` 공유 상태를 도입해 같은 실행 세션 내 신호 파라미터를 실시간 동기화 |
| `scratch\` 경로에서 `unittest discover` 실행 시 패키지 import 충돌 | cross-drive 이동 후 남은 `scratch\lablive\lablive` 디렉터리가 editable install을 가림 | 항상 `D:\lablive`를 작업 디렉터리로 설정하고 실행 |

---
