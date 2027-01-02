# lablive 0.10.0 개발·배포 체크리스트

> CLI 추가 지침 · [daaaji/lablive](https://github.com/daaaji/lablive) · 검토 기준 [7609140](https://github.com/daaaji/lablive/commit/7609140da87241a7ca1002c54414d4155ad0eff7) · 0.9.0b8 → 0.10.0

**목표**는 연구실 동료가 Python이나 명령창 없이 Windows 설치 파일 하나로 Studio를 설치하고, 저장된 실험을 실행하고, 결과를 내보낼 수 있게 하는 것이다. 모든 기본 실행 경로에 같은 안전 상한과 장비 점유 규칙을 적용한다.

## CLI 실행 원칙

1. 저장소 루트의 `AGENTS.md`, `docs/HANDOFF.md`, `IMPROVEMENTS.md`를 먼저 읽고 작업별 문서를 따른다. 현재 HEAD와 작업 트리 상태를 확인한다. 아래 경로는 저장소 루트 기준이다.
2. 별도 범위 지정이 없으면 **00부터 번호순으로 첫 미완료 항목**을 진행한다. 이미 수정된 항목은 현재 코드와 회귀 테스트로 확인하고 중복 구현하지 않는다. 기존 작업과 사용자 데이터를 보존한다.
3. 각 결함은 먼저 모의 환경에서 재현하고, 최소 변경 후 같은 시험을 다시 실행한다. 정상·실패·사용자 중단을 함께 검사한다. 원래의 안전 검사를 약화하거나 테스트를 건너뛰어 통과시키지 않는다.
4. 체크는 증거가 있을 때만 한다. 해당 줄 끝에 테스트명, 결과 또는 검증 기록 경로를 남긴다. 실장비나 Windows가 없으면 해당 줄을 열린 채로 두고 독립적으로 가능한 다음 작업을 계속한다. 보류된 필수 항목이 있으면 출시 준비 완료로 보고하지 않는다.
5. 기본 실행은 격리된 임시 데이터 폴더의 모의 장비로 한다. 실제 장비 연결·출력 변경과 현장 시험은 담당자가 지정한 장비 및 시험 조건에서 진행한다. 이 문서만으로 실장비 제어, 태그 생성, 원격 푸시나 설치 파일 공개를 실행하지 않는다.

## 우선순위와 선행 관계

| 순서 | 우선순위 | 단계 | 선행 조건과 통과 기준 |
|---|---|---|---|
| 00 | P0 | 기준선 | 기존 실패와 신규 회귀를 구분할 수 있음 |
| 01–05 | P0 | 안전·점유 | 전부 필수. 하나라도 미해결이면 실장비 배포 보류 |
| 06 | P1 | 버퍼·트리거 공통 동작 | 01–05의 안전·점유 규칙을 재사용 |
| 07–08 | P1 | 2400·1936-R | 06 이후 장비별 독립 개발 가능. 실물 미검증 기능은 기본 실장비 경로에서 차단 |
| 09 | P0 | Windows 설치판 | 01–05 이후 진행 가능. 포함 기능 목록은 07–08 결과에 맞춤 |
| 10–11 | P0 | 현장 검증·출시 판정 | 동일한 설치 후보로 검증하고 결함 수정 후 영향 범위 재시험 |
| 12 | P2 | 다음 버전 | 이번 출시 범위에서 제외 |

단계명은 작업 순서용이다. 각 단계마다 버전을 올리거나 중간 릴리스를 만들 필요는 없다.

## 00 · P0 · 기준선 확보

- [x] 현재 브랜치, HEAD, 변경 파일, Python 및 의존성 버전, 실행 환경을 기록한다. PySide6와 pyqtgraph가 포함된 Studio 개발 환경을 사용한다. · 2026-12-31 확인: `main` @ `5880aa5` (변경 파일 0건), Windows 11 10.0.26300 x64, `.venv` Python 3.13.7, lablive 0.9.0b8, PySide6-Essentials 6.12.1, pyqtgraph 0.14.0, numpy 2.5.5, matplotlib 3.11.2, pyserial 3.5, pyvisa 1.16.2, PyYAML 6.0.5, openpyxl 3.1.5, jsonschema 4.26.0 (`lablive.core.studio` import 확인)
- [x] 전체 테스트를 한 번 실행하고 수집·통과·실패·오류·건너뜀 수를 기록한다. 기준 커밋의 개발 기록은 290건이다. 현재 테스트 수를 고정하지 말고 수집 누락과 import 오류를 확인한다. · `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 실행: `tests/test_*.py` 25개 모듈(수집 누락·import 오류 0건), 290건 수집 / 290 통과 / 0 실패 / 0 오류 / 0 건너뜀 (92.259초)
- [x] 기존 워크플로우 JSON, 그룹, 측정 기록, 설정 파일의 비식별 사본을 준비한다. 업그레이드 전후 비교에 사용한다. · [0.9.0b8 사본](upgrade-0.9.0b8/) 및 [test_upgrade_copy](../tests/test_upgrade_baseline.py) 통과.

**00-3 비교 방법** · 공개 `workflow/example.v1.json`을 `workflow.json`으로 복사하고 sequence 그룹을 `groups/Timing.v1.json`으로 저장했다. 기존 모의 `build/poll-20261231`에서 PIN 없는 장비별 상한만 `limits.json`에 담았다. 같은 폴더 DB의 첫 raw_live:bias1 숫자 표 553행을 새 `lablive.db`에 완료 회차 sim-001로 저장했다. 원본 회차 ID·작업자·주소·메모·감사 로그는 복사하지 않았다. 공개 예제와 측정 표는 서로 독립적이다.

09에서는 이 폴더 전체를 별도 시험용 데이터 폴더에 복사하고 설치판이 해당 경로를 사용하는지 확인한다. 실제 운영 설정에 덮어쓰지 않는다. 업데이트 전후 앱을 종료하고 각각 별도 사본을 떠서 아래 명령의 마지막 인수에 사본 경로를 지정한다. JSON 세 파일의 내용, 그래프와 그룹 로드, SQLite 무결성, 회차 상태와 전체 표를 검사한다. 프로파일과 결과 파일 보존은 09에서 따로 확인한다.

```powershell
.\.venv\Scripts\python.exe -B -c "import sys; from pathlib import Path; sys.path.insert(0,'tests'); from test_upgrade_baseline import UpgradeBaselineTest; UpgradeBaselineTest().check_copy(Path(sys.argv[1])); print('OK')" .\build\upgrade-copy
```

저장소 루트에서 사용하는 PowerShell 명령이다. 아래 예시의 가상환경 경로는 실제 환경에 맞춘다.

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p "test_bus_estop.py" -v
.\.venv\Scripts\lablive.exe studio --sim
```

## 01 · P0 · 레시피 노드의 안전 상한 우회 차단

대상은 `lablive/core/`의 `binding.py`, `flow_executor.py`, `recipe.py`, `safety.py`다. 특히 `WorkflowExecutor`의 `source` 분기에서 `rec.run()` 직전까지 추적한다.

- [x] **재현** — 모의 2400의 전류 절대 상한을 1 mA로 설정한다. 한 점 2 mA를 `instrument/iv_sweep`, `source/smu_iv`, 독립 레시피로 각각 요청한다. 세 경로에서 차단 결과와 모의 명령 기록을 비교한다. · `test_three_paths` 수정 전 source만 설정 2건·ON 1건, 수정 후 세 경로 모두 0건
- [x] 정적으로 확정된 값은 가능한 한 연결 전에 검사한다. 루프 변수·동적 값은 매 실행마다 실제 장비와 최종 파라미터를 확정한 뒤 첫 설정·출력 명령 전에 검사한다. 하위 레시피와 수동 변경도 확인한다. · `test_dynamic_current`, `test_loop_static_and_runtime`, `test_child`, `test_manual`
- [x] 절대 상한 위반은 경고 승인으로도 진행할 수 없게 한다. 경고만 있는 경우에는 승인 전 차단하고 승인 범위와 적용값을 남긴다. NaN·무한대·필수값 누락도 거부한다. · `test_warning_scope_and_normal_run`, `test_changed_warning_is_not_approved`, `test_invalid_params`, `test_invalid_limits`
- [x] **통과** — 2 mA 요청에서 해당 설정 명령과 출력 ON이 모두 0건이다. 상한 이내 정상값은 실행된다. 첫 반복은 정상이고 두 번째만 상한을 넘는 경우에도 두 번째 명령이 나가지 않는다. · `test_three_paths`, `test_loop_static_and_runtime`, `test_failure_and_user_abort`

## 02 · P0 · 출력 OFF 판정 통일

대상은 `lablive/core/verify.py`, `lablive/core/driver.py`, `lablive/drivers/keithley2400.py`, `agilent81110a.py`와 기존 LED 경로다.

- [x] 2400과 81110A에 `BAD_REPLY_10`을 주입해 오류 응답이 `verified_off`로 기록되는 문제를 회귀 테스트에 넣는다. · `test_corrupt_reply_never_verifies_off` 수정 전 세 경로 오판, 수정 후 모두 차단
- [x] `endswith("0")` 및 유사 판정을 제거한다. 장비별 허용 응답 전체를 비교하는 공통 판정기를 사용한다. 상태 조회·종료·진단·화면 표시가 동일한 의미를 사용하게 한다. · `lablive/output_state.py`, `test_exact_replies`, `test_status_and_led_shutdown`, `test_status_cli_rejects_damaged_reply`
- [x] 정상 OFF, ON, 빈 응답, 손상, 타임아웃, 조회 미지원, 81110A 한 채널만 확인된 경우를 검사한다. 한 채널이 실패해도 나머지 채널의 OFF 시도를 계속한다. · `test_retry_requires_final_confirmation`, `test_both_channels_must_confirm`, `test_first_write_failure_does_not_skip_second`, `test_verify_continues_after_read_failure`
- [x] **통과** — 최종적으로 모든 출력 채널의 OFF가 확인된 경우에만 `verified_off`다. 확인 실패와 미확인은 GUI·CLI·DB에서 성공으로 표시되지 않는다. 측정 전용 장비는 별도로 구분한다. · `test_manual_off_unconfirmed`, `test_workflow_shutdown_db_and_gui`, `test_platform_cli_failed_readback`, `test_no_readback_is_not_verification`

## 03 · P0 · ESTOP의 성공 조건과 재출력 방지

대상은 `lablive/cli/platform.py`, `lablive/core/bench.py`, `bus.py`, `flow_executor.py`, `recipe.py`다.

- [x] CLI에서 검색 결과가 빈 경우를 재현한다. 대상 0건, 검색 실패, 알려진 활성 대상 누락, 일부 장비 실패를 구분한다. `all([])`로 성공 처리하지 않는다. · `test_no_targets`, `test_search_failure_is_not_a_device`, `test_active_address_missing`, `test_partial_failure`
- [x] 종료 코드, 사용자 메시지, 감사 로그에 대상 수와 장비별 확인 결과를 일치시킨다. 기록 실패로 실제 정지 시도가 생략되지 않도록 한다. · `test_device_confirmation_only`, `test_audit_unavailable_does_not_block_off`, `test_claims_and_audit_errors_preserve_device_results`
- [x] 동일 프로세스에서는 대기 명령 취소, 수동 ON 차단, 종료 경합, 지연된 응답을 검사한다. 별도 CLI에서 정지를 요청한 경우에는 장비 OFF 확인과 실행 중인 다른 프로세스의 정지 확인을 구분한다. · `test_bus_estop.py`, `test_estop_during_restore_never_calls_output`, `test_active_process_not_confirmed_by_readback`
- [x] **통과** — 대상 0건·부분 실패는 0이 아닌 종료 코드와 미확인 사유를 남긴다. 활성 실행의 정지 확인 없이 전체 정지 성공을 표시하지 않는다. 별도 프로세스 정지를 보장할 수 없다면 그 한계를 화면과 설명서에 명시한다. · [ESTOP 결과 읽기](PLATFORM.md#estop-결과-읽기), 03 모의 검증 기록

## 04 · P0 · 장비 명령 실패를 측정 결과에 반영

대상은 `lablive/core/modes.py`, `lablive/recipes/`, `lablive/drivers/` 및 기존 LED 제어 경로다.

- [ ] 설정·출력·복원·실시간 변경 호출부를 조사한다. 반환 규약이 bool, 오류 목록, 예외, 정상 시 None인 경우를 구별한다. `set_current`, `set_voltage`, `output`, `safe_off`부터 점검한다.
- [ ] 설정 실패 후 출력 ON을 차단한다. 출력·설정 변경이 실패하면 요청값을 실제 적용값으로 기록하거나 해당 점을 정상 표본으로 발행하지 않는다. 필요한 경우 장비 지원 범위에서 설정값을 재조회한다.
- [ ] **통과** — 첫 설정 실패, Sweep 중간 실패, 출력 ON 실패, 종료 확인 실패를 각각 주입한다. 앞선 유효 표본과 최초 오류가 보존되고 실패 단계·장비·종료 결과가 남는다. 다른 장비 정리도 수행된다.

## 05 · P0 · 기존 LED와 플랫폼의 장비 점유 통합

대상은 `lablive/core/reservations.py`, `identity.py`, `bench.py`, `lablive/led_session.py`, `lablive/cli/k2400.py`, 기존 GUI·CLI의 직접 연결 및 자동 탐색 경로다.

- [ ] 같은 PC의 동일한 공용 데이터 폴더에서 기존 LED와 Studio가 같은 예약 DB, 주소 정규화, 물리 장비 식별 규칙을 사용하게 한다. 설치판과 소스 실행판의 실제 데이터 경로를 확인한다.
- [ ] 일반 연결은 포트 열기 전 주소 점유를 검사하고 식별 후 물리 ID를 재확인한다. 탐색도 점유 장비에 간섭하지 않게 한다. 명시적인 비상 OFF 예외가 일반 명령 실행에 쓰이지 않게 한다.
- [ ] **통과** — LED 선점 → Studio 차단과 Studio 선점 → LED 차단을 별도 프로세스로 검증한다. 같은 토큰, 별칭 중복, 예약 만료, 연결 실패, 워커 종료 지연, 비정상 종료 후 회수도 검사한다. 서로 다른 장비의 정상 병행 사용은 유지한다.

**P0 회귀 확인** — `test_bus_estop.py`, `test_verify.py`, `test_reservations.py`, `test_identity.py`, `test_dynamic_parameters.py`, `test_partial_runs.py`, `test_platform.py`와 새 회귀 시험을 실행한다. 각 항목의 실패 재현과 수정 후 결과를 기록한다.

## 06 · P1 · 공통 버퍼 취득과 외부 트리거 확장 기반

기존 `InstrumentMode`, `ModeContext`, `Priority.BULK`, `bulk_context()`, 배열 포트와 저장 경로를 우선 재사용한다. 단발·Hold·PC 제어 Sweep과 기존 DSO6104A의 동작을 보존한다.

- [ ] 버퍼 지원 장비에만 선택적으로 설정 → 준비(Arm) → 시작 또는 트리거 대기 → 완료 확인 → 데이터 회수(Fetch) → 검증·저장을 적용한다. 모든 단계에서 취소·시간 초과·정리 경로를 정의한다.
- [ ] 드라이버 또는 모드에 지원 트리거 소스, 에지, 입출력, 준비·완료 확인 방식, 버퍼 크기와 간격 제약을 선언할 수 있게 한다. 미확인 사양은 미확인으로 남긴다. 지원하지 않는 조합은 실행 전 거부한다.
- [ ] 외부 트리거를 선택한 경우 대기 제한 시간을 두고, 신호가 오지 않아도 중단 가능하게 한다. 실제 지원을 확인하지 않은 장비에서는 선택을 비활성화한다. 공통 시작 신호와 샘플 클럭 동기화를 구분한다.
- [ ] 장비 취득 시간축, PC 명령·수신 시각, 요청·실제 점 수, 간격, 결손·과범위, 트리거 출처를 구분해 기록한다. 추정 시각은 표시한다. 긴 데이터 회수 중 같은 장비의 일반 폴링 간섭을 막는다.
- [ ] **통과** — 모의 정상 취득, 트리거 미도착, 취득 중 중단, 전송 중 단절, 불완전한 블록, ESTOP을 시험한다. 확보한 데이터는 부분 기록으로 보존하고 후속 실행에 이전 버퍼가 섞이지 않는다.

## 07 · P1 · Keithley 2400 내부 Sweep·버퍼

대상은 `lablive/drivers/keithley2400.py`, 해당 YAML, `lablive/core/modes.py`, `lablive/recipes/smu_iv.py`다. 기존 PC 방식은 점별 조건 분기와 적응형 실험용으로 유지한다.

- [ ] 실제 2400 모델 매뉴얼에서 지원 Sweep 종류, 트리거 모델, 버퍼 한도, 반환 필드와 중단 동작을 확인한다. 첫 구현이 지원할 범위를 명시하고 기종이 다른 SMU의 명령을 추정해 사용하지 않는다.
- [ ] 별도 내부 Sweep 모드에서 전체 설정점과 compliance·전력 상한을 출력 전에 검사한다. 준비·취득·완료·회수 순서를 구현한다. 내부 실행 중 trip 감시와 중단 보장 수준을 명시한다. 점별 즉시 중단이 필수인 실험에서는 이를 보장할 수 없는 모드를 거부한다.
- [ ] **모의 통과** — PC가 매 점마다 설정·`:READ?`를 반복하지 않는지 명령 기록으로 확인한다. 정방향·역방향, 한도 초과, 중도 trip, 취득 개수 불일치, 취소를 시험한다. 미지원 조건은 사전 거부한다.
- [ ] **현장 통과** — 승인된 시험 부하에서 기존 PC Sweep과 동일한 설정점으로 비교한다. 실제 점 수, 순서, 측정값 차이, 시간축, 전체 소요 시간, trip 및 종료 결과를 남긴다. 미검증 시 해당 모드의 실장비 실행을 차단한다.

## 08 · P1 · Newport 1936-R Data Store 이식

참조는 `lablive/newport1936.py`의 `ds_start()`, `ds_count()`, `ds_stop()`, `ds_get()`과 `lablive/led_session.py`의 `ds_capture()`다. 신규 `lablive/drivers/newport1936.py`와 Studio 모드에 연결한다.

- [ ] 기존 포트 직접 접근 코드를 신규 버스 관리·점유 체계에 맞춘다. 캡처 전 설정 보존, 동일 장비 폴링 일시정지, 버퍼 초기화, 간격·크기 재조회, 취득 진행 확인, 종료 및 분할 회수를 구현한다.
- [ ] 기존 설정 단위 0.1 ms, 최대 250,000점, 500점 단위 회수는 초기 코드의 기준값이다. 실제 지원 범위와 장비 응답을 확인한다. 요청과 확인값이 다르면 조용히 원래 조건으로 기록하지 않는다.
- [ ] 분할 수신 오류, 결손, 과범위, 단위와 필터 설정을 결과에 남긴다. 위치가 불명확한 누락값을 정상 표본으로 취급하지 않는다. 정상·오류·취소 시 저장 중지와 설정 복원 결과를 확인하고 안전한 상태에서만 폴링을 재개한다.
- [ ] **모의 통과** — 정확히 한 블록, 마지막 부분 블록, 짧은 응답, 빈 응답, 캡처·덤프 중 취소를 검사한다. 기존 LED 캡처와 신규 Studio의 시간축·단위·표본 개수를 비교한다.
- [ ] **현장 통과** — 실물의 허용 점 수·간격, 필터 영향, 캡처 시간과 덤프 시간, 설정 복원 여부를 기록한다. 미검증 시 신규 고속 모드의 실장비 실행을 차단한다.

## 09 · P0 · 비개발자용 Windows 설치판

기존 PyInstaller `onedir`와 NSIS 설치 마법사를 활용한다. 전달물은 설치 파일 하나이며 설치 후 사용자에게 별도 Python·pip·셸 조작을 요구하지 않는다.

- [ ] `packaging/build_windows.bat`에서 Studio 의존성을 포함한다. `packaging/lablive.spec`의 PySide6 제외 설정을 해제하고 pyqtgraph, Qt 플랫폼 플러그인, 동적 드라이버·레시피, YAML, 워크플로우 스키마와 모니터 정적 파일의 실제 로딩을 확인한다.
- [ ] `packaging/app_gui.py`와 `packaging/installer.nsi`의 기본 실행 대상을 Studio 또는 Studio가 바로 보이는 런처로 바꾼다. 기존 LED GUI·CLI 호환 경로를 보존한다. 설치 직후 실행과 바탕화면·시작 메뉴가 같은 버전을 연다.
- [ ] 모의와 실장비 모드를 명확히 구분한다. 첫 실행에서 자동 출력하지 않는다. 장비 미연결 또는 VISA 런타임 부재 시 필요한 조치를 한글로 표시하고 시뮬레이터는 계속 사용할 수 있게 한다.
- [ ] 설치판에서 저장된 실험 열기, 장비 선택, 시료명과 조건 입력, 사전 검사, 실행·중단, 결과 폴더 열기와 Excel 내보내기를 명령창 없이 완료할 수 있게 한다.
- [ ] `pyproject.toml`, `lablive/__init__.py`, `packaging/version_info.txt`, NSIS 버전, 앱 정보, README 및 설치 화면을 맞춘다. 기존 LED 전용 설명과 공개 예제의 개인 경로·실제 일련번호를 점검한다.
- [ ] **빌드 통과** — Windows에서 `packaging\\build_windows.bat`를 실행하고 생성된 설치 파일과 실제 설치된 EXE를 모두 확인한다. 설치 디렉터리의 일반 사용자 쓰기 권한에 의존하지 않는다. 최종본 이름은 `lablive_Setup_0.10.0.exe`로 한다.

## 10 · P0 · 설치 후보 현장 검증

- [ ] **깨끗한 PC** — Python이 없는 64비트 Windows에서 설치 → 일반 권한 실행 → 시뮬레이터 → 예제 측정 → 저장·재열기 → Excel 내보내기를 확인한다. 한글·공백 경로도 포함한다.
- [ ] **업데이트** — 기존 설치판과 비식별 데이터 사본으로 업데이트·제거·재설치를 시험한다. 워크플로우, 프로파일, 설정, 과거 회차와 결과 파일이 보존된다.
- [ ] **공용 PC** — 실제 사용 계정에서 같은 공용 데이터 폴더를 쓰는지 확인한다. 다른 계정·다른 실행 경로의 중복 점유, 예약 만료와 종료 후 회수를 확인한다.
- [ ] **실장비** — 설치판으로 대상 장비 식별과 정상 측정, 중단·통신 오류·비상 정지 후 출력 상태를 확인한다. 장비별 명령 재조회 결과와 독립적으로 관측한 실제 출력 상태를 구분한다. 실제 차단 시간은 별도 계측 근거가 있을 때만 기재한다.
- [ ] **사용성** — 개발자가 조작을 대신하지 않는 상태에서 다른 연구원이 저장된 실험 선택부터 결과 내보내기까지 완료한다. 막힌 단계와 개선 후 재시험 결과를 남긴다.

## 11 · P0 · 0.10.0 출시 판정

- [ ] 최종 후보에서 전체 회귀 테스트를 다시 실행한다. 실패·오류·건너뜀과 원인을 기록하고 안전 관련 미검증 항목이 없는지 확인한다.
- [ ] 07–08 중 실물 미검증 기능이 있다면 GUI뿐 아니라 CLI와 저장된 워크플로우에서도 해당 실장비 실행이 차단되는지 시험한다. 제한 사항을 사용자 설명서에 남긴다.
- [ ] 소스 커밋, 설치 파일명·SHA-256, 빌드 환경, 시험한 Windows 버전, 장비·모드별 검증 범위, 알려진 제한, 복구 절차를 릴리스 기록에 남긴다. 검증한 설치 파일이 바뀌면 영향받는 시험을 반복한다.
- [ ] `docs/SAFETY.md`, `docs/WORKFLOWS.md`, `docs/PLATFORM.md`, `docs/HANDOFF.md`와 README를 실제 동작에 맞춘다. 우선순위 목록은 중복 관리하지 않는다.

**판정 기준**

| 판정 | 조건 |
|---|---|
| 출시 가능 | P0 전부 통과, 06–08 적용 범위 검증 완료, 배포 대상 실장비 모드의 증거 확보 |
| 제한 출시 가능 | P0 전부 통과, 미검증 신규 기능은 실장비 경로에서 차단하고 제한 명시 |
| 보류 | P0 미완료·검증 누락, 안전 회귀, 데이터 손실, 미검증 기능의 실장비 실행 가능성 중 하나라도 존재 |

## 12 · P2 · 다음 버전으로 이관

범용 트리거 배선 그래프, 장비 간 지연·지터 보정, 공통 클럭, FPGA·MCU 타이밍 제어, 폴링 스케줄러 전면 개편, 다중 PC 제어, 추가 제조사 및 AI 실험 설계는 0.10.0 출시 조건에서 제외한다.

## CLI 작업 종료 시 남길 기록

작업 단위마다 아래 양식을 채운다. 모의 결과로 실장비 항목을 닫지 않는다.

```text
작업 번호 / 상태 / 기준 커밋
변경 파일과 동작 요약
재현 조건 → 수정 전 결과 → 수정 후 결과
실행 명령 / 수집·통과·실패·오류·건너뜀
모의 검증 / Windows 설치판 검증 / 실장비 검증
남은 문제 / 차단된 기능 / 다음 작업 번호
현재 출시 판정과 근거
```

### 2026-12-31 · 00-3 완료 · 기준 5880aa5

- 체크리스트·HANDOFF 갱신, `docs/upgrade-0.9.0b8/` 사본 4개와 `tests/test_upgrade_baseline.py` 추가. 제품 코드 변경 및 결함 재현 없음.
- 사본 준비 전 비교 자료 없음 → 준비 후 임시 폴더에서 `test_upgrade_copy` 및 별도 비교 명령 통과.
- `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 결과 291건 수집·통과, 실패·오류·건너뜀 0건 (93.915초, unittest OK). PowerShell 로그 수집 파이프라인은 정상 테스트의 stderr를 NativeCommandError로 표시하고 코드 1을 반환했다.
- 모의 검증만 완료. Windows 설치판과 실장비 미검증. 다음은 01이며 P0 01–05 및 09–11 미완료로 출시 보류.

### 2026-12-31 · 01 모의 검증 완료 · 기준 79aeb13

- `lablive/core/binding.py`에서 역할별 드라이버와 For 값을 미리 확정할 수 있으면 연결 전 검사한다. `recipe.py`의 공통 검사에서 `SafetyGate`를 사용하고 `flow_executor.py`는 매 호출 직전 실제 장비와 최종값으로 다시 검사한다. `safety.py`는 비유한 수치와 한도를 거부한다. `flow_record.py`에 노드·레시피·승인자·한도·요청값·파라미터를 기록한다. 하위 호출은 경고를 자동 승인하지 않는다.
- `tests/test_recipe_limits.py`의 `test_three_paths`에서 임시 한도 1 mA, 2 mA 한 점, 경고 승인 상태로 `SimBusTransport._handle`을 기록했다. 수정 전 `:SOUR:CURR:LEV 0.002` / `:OUTP ON` 건수는 instrument 0/0, source 2/1, 독립 0/0이었다. 수정 후 세 경로 모두 연결 전 차단, 0/0이다.
- For 1→2 mA는 사전 확정 시 전체 차단했다. 사전 장비 확정을 생략한 모의 시험에서는 1 mA만 실행하고 두 번째 설정과 ON은 모두 0건이었다. 동적 장비 바인딩과 수동 Hold 변경도 차단했다. 정상 완료와 실패·사용자 중단 시 상태 및 OFF 명령을 확인했다.
- 최초 전체 회귀 298건 중 C-f 선택 SMU 누락 오류 1건을 수정했다. `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 최종 301건 수집·통과(기존 290 + 00 사본 1 + 01 신규 10), 실패·오류·건너뜀 0건, 83.792초.
- 00 사본·기본 한도 보존. Windows 설치판 및 실장비 미검증. 다음은 02이며 P0 02–05 및 09–11 미완료로 출시 보류.

### 2026-12-31 · 01 검토 반영 완료 · 기준 79aeb13

- 추가 재현 6건은 수정 전 실패 2건·오류 4건이었다. `binding.py`는 전체 필수 역할 수집 후 선택 장비를 판정하고 `bench.py`의 매핑 직후 검사로 미확정 드라이버와 독립 실행의 경고를 장비 열기 전에 처리한다. `test_optional_smu_absent`, `test_missing_bias_before_open`, `test_deferred_warning_retry`, `test_standalone_warning_before_open` 통과.
- `flow_executor.py`는 시작 기록 전에 중단을 확인하고 런타임 안전 예외 타입을 유지한다. `test_loop_static_and_runtime`은 첫 반복 후 상한을 3→1 mA로 낮춰 두 번째 2 mA 설정과 추가 ON이 0건임을 확인했다. `test_changed_warning_is_not_approved`와 중단 메시지 검사도 통과했다. `flow_record.py`의 instrument/source 승인값과 감사 기록은 `test_instrument_warning_audit`, `test_deferred_warning_retry`에서 확인했다.
- `recipe.py`의 하위 승인 범위는 `test_loop_example_same_warning`, `test_child_different_warning_requires_approval`로 검증했다. 임시 홈에서 `lablive run loop_example --sim --ack-warnings -P cycles=1 -P points=2 -P i_stop=0.21 -P settle_s=0` CLI 진입점 실행 결과 dark/light 2단계 완료, 모의 SMU verified_off.
- `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 결과 308건 수집·통과(기존 290 + 00 사본 1 + 01 전용 17), 실패·오류·건너뜀 0건, 97.940초. 00 사본 보존. 모의 검증만 완료했고 설치판과 실장비는 미검증이다. 다음은 02이며 P0 02–05 및 09–11 미완료로 출시 보류.

### 2027-01-01 · 01 잔여 검토 반영 · 기준 79aeb13

- 수정 전 모의 재현은 21건 중 실패 4건(장비 노드 하위 사례 2건 포함)·오류 1건이었다. 빈 스캔 결과에서 필수 장비 미탐색 오류가 먼저 났고, 경고 거부 전 장비가 열렸으며, 지연 검사 배지가 갱신되지 않았다. 반복문 밖 장비 노드는 바뀐 상한과 경고를 놓쳤다.
- `recipe.py`와 `cf_sweep.py`는 단독 실행에 필요한 역할을 먼저 정한다. 드라이버가 유일하면 탐색 전 상한을 검사한다. DC 바이어스에 필요한 SMU만 사전 역할에 추가한다. 매핑 후 열기 전에 경고를 확인하고, 열린 장비에서 승인 범위를 다시 검사한다. `test_hard_limit_before_auto_discovery`, `test_prompt_before_open`, `test_changed_limit_after_prompt_is_blocked` 통과.
- `binding.py`와 `flow_executor.py`가 장비 모드 검사를 공유한다. `test_deferred_badge`는 상태 콜백에서 상한·값 오류를 확인했다. `test_instrument_rechecks_limits_after_mapping`에서 매핑 후 상한과 경고 기준을 각각 바꿔 설정·ON 0건을 확인했다.
- `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 결과 313건 수집·통과(기존 290 + 00 사본 1 + 01 전용 22), 실패·오류·건너뜀 0건, 93.151초. 00 사본 보존. 모의 검증만 수행했다. 설치판·실장비 미검증. 다음은 02이며 P0 02–05 및 09–11 미완료로 출시 보류.

### 2027-01-01 · 02 모의 검증 완료 · 기준 3f7959a

- `lablive/output_state.py`의 응답 전체 비교를 두 플랫폼 드라이버, `core/verify.py`, 기존 LED 2400과 상태 CLI에 적용했다. `core/driver.py`는 읽기 근거 없는 성공 반환을 미확인으로 처리한다. Studio·플랫폼 GUI·LED GUI·CLI와 IV 요약에 종료 결과를 반영했다. [판정 규칙](SAFETY.md) 참조.
- `tests/test_output_state.py`에서 `BAD_REPLY_10` 주입 시 수정 전 2400·81110A 모두 `verified_off`, 기존 LED는 True였다. 수정 후 두 드라이버는 `failed`, LED는 False다. 81110A 첫 채널 타임아웃에도 두 채널 OFF와 조회를 모두 시도했고 진단은 `UNVERIFIED UNKNOWN/OFF` 및 코드 1이었다. 손상 응답에서 `lablive run smu_iv --sim`은 코드 0에서 1로 바뀌고 DB에 `shutdown.smu=failed`를 남겼다.
- 임시 홈의 `lablive studio --sim` 진입점에서 Qt offscreen으로 툴바·속성창의 확인 OFF → 미확인 전환을 확인했다. `.\.venv\Scripts\python.exe -B -m lablive.cli.selftest` 전체 통과. 정상 종료, 고장과 사용자 중단은 `test_safe_off_status_distinguishes_verified_unverified_failed_passive`, `test_failure_and_user_abort` 등에서 확인했다.
- 최초 324건 중 모니터 테스트 한 건이 WinError 10053으로 중단됐다. 해당 모듈 단독 10/10 및 전체 재실행 324/324 통과. 모니터 코드는 변경하지 않았다.
- CLI 종료 코드 회귀 추가 후 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 최종 325건 수집·통과(01 종료 313 + 02 신규 12), 실패·오류·건너뜀 0건, 88.563초. 모의 검증만 수행했다. Windows 설치판·실장비 미검증. 다음은 03이며 P0 03–05 및 09–11 미완료로 출시 보류.

### 2027-01-01 · 02 검토 반영 · 기준 3f7959a

- `gui.py`와 `liveplot.py`는 정지·고장 후 매 갱신과 저장 시 같은 표시 규칙을 쓴다. 이전에는 확인 실패·결과 누락 시에도 OFF로 덮어썼다. `test_led_status_survives_refresh_and_save`에서 반복 갱신과 PNG 저장 후 배지를 검사했다. `led_session.py`는 재시도 전에 이전 확인을 지운다(`test_led_retry_clears_prior_confirmation`).
- 두 2400 경로의 마지막 시도 후 재연결을 제거했다. 플랫폼의 조회 미지원은 수정 전 10회에서 1회로 줄고 재연결은 0회다(`test_no_reopen_after_unsupported_or_last_attempt`). `cli/common.py`에서 두 속도 시험의 OFF 실패를 NPLC 복원 전에 알리고 원래 측정 예외를 보존한다(`test_speed_preserves_off_warning_on_restore_error`).
- `core/recipe.py`와 `core/flow_executor.py`에서 정리 후 결과를 보존한다. `core/gui_launcher.py`와 `core/studio.py`의 실패·중단 표시에서 빠지던 OFF 미확인과 장비 별칭을 확인했다(`test_exception_labels_after_shutdown`). `test_unknown_badge_is_red`와 임시 홈 `studio --sim`의 Qt offscreen 검사로 미확인 배지 색상 #555555 → #c62828 및 툴바·속성창 표시를 확인했다.
- `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 결과 331건 수집·통과(기존 325 + 검토 후 6), 실패·오류·건너뜀 0건, 106.012초. `.\.venv\Scripts\python.exe -B -m lablive.cli.selftest`는 최초 정상 펄스 4개로 기준 5개 미달, 변경 없이 단독 재실행 시 6개로 17/17 통과했다. 편차 원인은 미확정이다. 실장비·설치판 미검증. 다음은 03이며 P0 03–05 및 09–11 미완료로 출시 보류.

### 2027-01-02 · 03 ESTOP 모의 검증 완료 · 기준 5d0e29e

- `cli/platform.py`, `core/estop.py`, `bench.py`, `reservations.py`에서 장비 확인 범위와 점유 판정을 통일했다. 수정 전 `test_estop_report.py` 최초 9건은 실패 7·오류 2였다. 빈 검색의 성공 반환과 감사 DB 오류 시 정지 생략을 재현했다. 수정 후 대상 0건·검색 실패·활성 누락·부분 실패는 코드 1이고 확인된 출력 장비 2대만 있을 때 코드 0이다. 저장 실패 시에도 OFF 결과를 표시한다.
- 검토 재현 6건은 실패 5·오류 1이었다. 측정 전용 3대와 SMU가 출력 대상 4건으로 잡히던 사례는 1건으로 수정했다. 동일 PID·종료·재사용 PID를 제외하고 식별 불가 외부 PID는 유지한다. 온도 제어기 검색 결과에 OFF를 시도하며 사용자 드라이버 디렉터리 접근 실패 시 내장 드라이버로 계속한다. `test_temperature_controller_is_stopped`, `test_user_driver_directory_unreadable`
- `core/flow_executor.py`에서 Hold 복원 중 ESTOP이 걸리면 ON 호출과 실시간 변경을 차단한다. 기존 `bus.py`와 `recipe.py`의 대기 취소·종료 경합·지연 응답은 `test_bus_estop.py` 24건으로 검증했다. [모의 지연 시험](SAFETY.md)에서 요청 후 162.20 ms에 OFF를 확인했다. 정상·실패·사용자 중단은 `test_warning_scope_and_normal_run`, `test_failure_and_user_abort` 참조.
- `core/gui_launcher.py`와 `studio.py`가 같은 판정을 표시한다. 임시 홈의 `studio --sim`에서 Qt offscreen으로 기본 검색과 빈 검색을 실행했다. 경고창 각 1회, 2400 툴바·속성창 OFF → 미확인 전환을 검증했다. 별도 Python 프로세스의 `estop --sim`은 2400·81110A OFF, Hioki 미확인으로 대상 3건·코드 1이었다. 부모가 점유한 4대 중 2400만 외부 점유로 남았고 감사 로그에 `process_unconfirmed`가 기록됐다.
- `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 결과 351건 수집·통과(기존 331 + 신규 20), 실패·오류·건너뜀 0건, 114.274초. 실장비 연결·출력 변경 없이 모의 검증만 수행했다. 별도 CLI는 타 프로세스 실행 중단 및 재출력을 통제할 수 없다. 다음은 04다. P0 04–05 및 09–11 미완료, Windows 설치판·실장비 미검증으로 출시 보류.
