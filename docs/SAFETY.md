# P0 중단과 장비 식별

[개발 기록](archive/DEVELOPMENT_LOG.md) · [개발 체크리스트](../IMPROVEMENTS.md) · [0.10.0 체크리스트](LABLIVE_0.10.0_CHECKLIST.md)

- [x] 모의 Keithley 2400 두 대에서 초기 표본 전송 후 Hold 등록 전에 수동 OFF를 완료한다. 23번은 잘못된 ON 통지 없이 `out_on=0` 표본을 보내고 24번은 계속 측정한다. 23번을 명시적으로 다시 켜면 2 V 설정을 복원한다. `test_dual_keithley2400_independent_addresses_and_toggles`에서 작업 스레드를 해당 시점에 멈춰 수정 전 실패와 수정 후 10회 연속 통과를 확인했다.
- [x] 모의 Keithley 2400의 전압·전류 Hold 설정 중 수동 OFF가 먼저 완료되면 뒤늦은 출력 ON 명령을 차단하고 실행을 실패로 종료한다. `test_k2400_manual_off_during_setup_blocks_late_hold_on` 참조. 모의 OFF 표본은 실장비의 전기적 출력 차단을 입증하지 않는다.
- [x] 모의 2400의 진행 중 I/O를 ESTOP 요청 후 약 100 ms 더 유지했다. 대기 ON은 취소됐고 수동 ON은 거부됐다. 단일 측정에서 요청 후 162.20 ms, I/O 대기 해제 후 49.17 ms에 모의 OFF가 확인됐다. 실장비 시간 보장값은 아니다. `test_estop_waits_for_in_flight_io_after_caller_timeout_and_transport_timeout`, `test_active_workflow_executor_estop_cancels_queued_and_blocks_manual_toggle`
- [ ] 종료와 명령 제출을 동시에 시도한다. 신규 요청을 차단하고 대기자 모두에게 취소 또는 종료 예외를 전달한다. 진행 중인 I/O 정리 후 연결과 워커가 남지 않아야 한다.
- [ ] 정상 종료·오류·사용자 중단 경로에서 장비별 안전 종료를 시험한다. 출력 OFF 명령 후 상태를 조회하고 응답이 없거나 조회를 지원하지 않으면 ‘미확인’으로 표시한다.
- [ ] 별칭·주소와 물리 장비 식별자를 구분한다. 같은 모델 두 대는 독립 제어하고 한 장비를 두 주소로 중복 점유하면 차단한다. 시리얼이 없거나 모호하면 사용자가 매핑을 확인한다.
- [ ] 같은 스텝에서 같은 물리 채널에 서로 다른 설정을 쓰는 노드 두 개를 배치한다. 명시적인 순서나 제어권 이전이 없으면 실행 전에 두 노드를 표시하고 출력을 막는다. 다른 채널은 장비가 독립 제어를 지원하는 경우에만 허용한다.
- [x] 동일 실행에서 ESTOP 이후 대기 명령과 수동 ON을 차단하고 Hold 복원 중 정지 시 ON 호출 0건을 확인했다. Studio 모의 로그·경고창·툴바와 감사 기록에서 실패·미확인을 구분했다. `test_estop_during_restore_never_calls_output`, `test_partial_failure`, 03 종료 기록

## ESTOP 판정 (2027-01-02 모의 검증)

장비 OFF 확인과 실행 종료를 구분한다. [명령과 결과](PLATFORM.md#estop-결과-읽기) 참조. 별도 프로세스의 명령 큐나 재출력은 CLI에서 차단할 수 없다. 점유 조회는 읽기 전용이며 현재 PID와 종료·재사용이 확인된 PID를 제외한다. 외부 PID 확인이 불가능하면 점유를 유지한다. 측정 전용으로 확인되지 않은 미탐색 외부 점유 주소는 보수적으로 미확인 처리한다. `test_external_passive_devices_excluded`, `test_local_not_yet_open_is_not_external`, `test_stale_claim`, `test_reused_pid`, `test_active_process_not_confirmed_by_readback`

## 출력 OFF 판정 (2027-01-01 모의 검증)

2400과 81110A의 출력 조회는 [공통 판정기](../lablive/output_state.py)에서 응답 전체를 비교한다. 양끝의 공백·탭·개행과 영문 대소문자를 정규화한 뒤 `0`, `+0`, `OFF`만 OFF로, `1`, `+1`, `ON`만 ON으로 판정한다. 빈 응답, `BAD_REPLY_10`, 조회 실패는 OFF 근거가 되지 않는다. 81110A는 두 채널 모두 OFF 전송을 시도한 다음 두 응답을 각각 조회한다.

회차의 측정 상태와 종료 확인은 별도다. DB의 `summary.shutdown`에서 장비별로 `verified_off`(확인), `failed`(실패), `unverified`(미확인), `passive`(출력 없음)를 확인한다. `lablive run`은 종료 실패나 전환 가능한 출력의 미확인 시 코드 1을 반환한다. Hioki 최소 신호 복귀와 오실로스코프 RUN 복귀는 OFF로 확인할 수 없어 `unverified`로 표시하며 이 사유만으로 측정 명령의 종료 코드를 바꾸지 않는다.

LED 정지·고장 시 상태바와 그래프, `final.png`는 이번 종료의 `k_off_ok`가 True일 때만 OFF를 확정한다. 실패하거나 결과가 없으면 빨간색으로 ‘LED OFF 미확인’을 유지한다. 2400은 조회 미지원 시 즉시 확인 실패로 종료하고, 일시적 통신 오류가 발생하면 다음 시도가 남은 경우에만 재연결한다.

RunTab과 Studio는 실행 실패·중단 후에도 최종 종료 결과를 표시한다. 미확인 장비가 있으면 실행 상태 뒤에 ‘OFF 미확인’과 장비 별칭이 붙는다. [출력 상태 회귀 테스트](../tests/test_output_state.py) 및 [02 종료 기록](LABLIVE_0.10.0_CHECKLIST.md) 참조. 실장비 응답은 이번 작업에서 검증하지 않았다.

## 모의 장비 회귀 검증 (2026-12-24)

- [x] [연구실 검증 도구](PLATFORM.md#연구실-검증-도구)의 기본 조회, 대상 제한, 모델 불일치 차단, 두 채널 OFF와 재조회, 비정상 응답 처리를 모의 장비와 가짜 VISA로 확인했다. `tests/test_verify.py`
- [x] 펌웨어에 쉼표가 있어도 일련번호 지문을 유지하며 벤치와 자동 검색에서 주소 표기만 다른 후보를 하나로 묶는다. `test_firmware_commas_preserve_serial_fingerprint`, `test_role_candidates_merge_equivalent_bench_and_scan_addresses`
- [x] 같은 모델의 두 장비는 독립 제어하고 중복 주소·일련번호·수동 ID는 차단한다. `test_dual_keithley2400_independent_addresses_and_toggles`, `test_duplicate_address_rejected_before_open`, `test_duplicate_serial_cannot_be_overridden_and_both_connections_close`, `test_manual_mapping_is_by_address_and_survives_alias_change`
- [x] 일련번호를 확인할 수 없으면 실물 매핑을 요구하고, 식별 조회 중 ESTOP이 발생하면 열린 연결을 종료한다. `test_serial_fingerprint_and_missing_serial`, `test_estop_during_idn_keeps_driver_in_shutdown_path`
- [x] Studio의 같은 스텝에서 충돌한 두 노드를 표시하고 드라이버가 지원하는 독립 채널과 순차 실행만 허용한다. `test_parallel_writers_mark_both_nodes_before_open`, `test_duplicate_physical_mapping_marks_both_nodes`, `test_parallel_channels_require_driver_capability`
- [x] 모의 VISA에서 활성 GPIB 보드의 추가 장비 검색과 OFF는 활성 종료 후에 시작한다. 독립 보드의 OFF는 그동안 진행한다. `test_shared_bus_probes_and_off_follow_active_shutdown`
- [x] 연결 중인 장비의 등록을 최대 5초 기다린다. 시간 초과 시 해당 버스는 추가 검색을 건너뛰고 미확인으로 기록한다. `test_open_timeout_keeps_shared_bus_unprobed`
- [x] 외부 중단 이벤트 없이 새 러너와 워크플로우에 직접 요청한 ESTOP이 첫 실행의 장비 연결을 차단한다. `test_pre_start_estop_prevents_smu_iv_output_on_and_workflow_start`
- [x] CLI에서도 Keithley의 OFF 확인과 Hioki의 미확인을 구분한다. `test_cli_recipes_store_and_multisheet_export`
- [x] 다른 버스의 종료가 지연돼도 이미 OFF된 장비의 수동 ON과 진행 중이던 ON 제출을 차단한다. `test_final_shutdown_blocks_new_and_in_progress_toggles`
- [x] 활성 버스 종료를 기다리지 않고 별도 버스의 출력 장비를 정지한다. 연결 중인 주소는 중복 제어하지 않고 결과가 없으면 미확인으로 남긴다. `test_discovery_stops_unowned_bus_while_active_shutdown_waits`
- [x] Studio에서 실행 종료 후 툴바와 검사창을 다시 만들어도 미확인 표시를 유지한다. `test_studio_rebuild_preserves_unverified_output`
- [x] 종료 후 도착한 ESTOP이 같은 러너의 다음 실행을 중단하지 않는다. `test_rerun_succeeds_after_estop_cleanup`

## 현장 실장비 검증 (2026-12-24)

일련번호 원문과 로컬 경로는 제외하고 결과만 기록한다. 모든 실행에서 잔여 워커 없음(`remaining_workers: []`)을 확인했다.

### 읽기 전용 확인 (`lablive verify --live`)

- [x] `smu` (Keithley 2400 #1, `GPIB0::23`, `physical_id` 지정): `PASS OFF`
- [x] `smu2` (Keithley 2400 #2, `GPIB0::24`): `PASS OFF`
- [x] `pulser` (HP/Agilent 81110A, `GPIB0::10`): `PASS OFF/OFF`
- [x] `scope` (Agilent DSO6104A, USB): `PASS N/A` (`--off` 비지원 — 측정 전용, 출력 없음)
- [x] `detector` (Newport 1936-R, `COM7`, `physical_id` 지정): 전원 투입 직후 `ECHO 1` 에코 결함 발견 → 커밋 `c614af1`에서 `Driver.idn()` 자동 복구 및 회귀 테스트(`test_newport1936_idn_recovers_from_echo_on`) 반영 후 `PASS N/A` (`--off` 비지원)
- [x] `lcr` (Hioki 3532-50, `GPIB0::1`, `physical_id` 지정): `physical_id` 미지정 시 `MappingError` 차단 확인, 지정 후 `UNVERIFIED UNKNOWN` 정상 기준선 확인 (`--off` 비지원 — 출력 차단 릴레이 및 조회 명령 없음)

### 출력 OFF 시험 (`lablive verify --live --device <alias> --off`)

본체 AC 전원은 ON으로 유지한 상태에서 출력 ON → OFF 전환을 한 대씩 확인했다.

- [x] `smu`: `ON -> OFF`, `PASS OFF`, `off_query_ms = 7.30 ms` (`:OUTP OFF` 1.46 ms, `:OUTP?` 5.82 ms), 전면 패널 출력 OFF 확인
- [x] `smu2`: `OFF -> OFF`, `PASS OFF`, `off_query_ms = 6.54 ms` (`:OUTP OFF` 1.54 ms, `:OUTP?` 4.98 ms)
- [x] `pulser`: `ON/OFF -> OFF/OFF`, `PASS OFF/OFF`, `off_query_ms = 136.86 ms` (`:OUTP1 OFF` 1.45 ms, `:OUTP2 OFF` 1.47 ms, `:OUTP1?` 126.94 ms, `:OUTP2?` 6.97 ms)

### 안전한 연결 실패 기준선

- [x] 빈 GPIB 주소(`lcr_empty`, `GPIB0::29`): `FAIL UNKNOWN VisaIOError: VI_ERROR_NLISTENERS (-1073807265)`, `remaining_workers: []`
- [x] 장비 전원 OFF 상태(`smu`/`smu2`/`pulser`): `open` 약 5.37 s 후 `FAIL UNKNOWN VisaIOError: VI_ERROR_NLISTENERS (-1073807265)`, `remaining_workers: []`

### 미검증 잔여 범위

- `off_query_ms`는 소프트웨어 명령·재조회 시간이며 실제 전기적 출력 차단 시간이 아니다. 출력 장비(`smu`/`smu2`/`pulser`)의 실제 전기적 차단 파형 계측은 미검증이다.
- `smu2`의 `ON -> OFF` 전환, 워크플로우 실행 중 실장비 ESTOP, 현장 재시작 절차는 미검증이다.

## 실패한 회차 처리

- [x] 종료 DB 기록이 실패해도 Studio의 미확인 표시와 원래의 통신 오류·사용자 중단 예외를 유지한다. `test_finish_failure_preserves_workflow_error_and_unknown_output`, `test_parent_and_child_finish_failures_preserve_abort`, `test_partial_open_create_failure_preserves_transport_error`
- [x] 연결 단계에서 등록한 장비가 없으면 빈 회차를 만들지 않는다. 측정값·표·파형을 동시에 쓸 때 각각 즉시 쓰기 트랜잭션을 시작하고 세 항목을 모두 보존한다. `test_resolution_without_opened_devices_leaves_no_run`, `test_concurrent_sample_series_and_waveform_writes`

- [x] 모의 통신 오류를 주입해 마지막 저장 지점·부분 데이터·실패한 그룹 경로·오류 원인·장비별 종료 확인 결과를 보존한다. 저장소를 다시 열어도 장비 명령을 자동 실행하지 않는다. `test_nested_workflow_timeout_preserves_path_and_samples`, `test_recipe_timeout_reopen_and_manual_restart`, `test_series_buffer_and_unverified_shutdown`
- [x] 모의 반복 실험에서 앞선 완료 표와 실패한 반복의 행을 구분한다. 자식 회차의 부분 표를 CSV로 내보내고, Hold 폴링 오류와 사용자 중단을 구분한다. `test_repeat_preserves_completed_and_partial_iterations`, `test_child_failure_preserves_summary_and_partial_export`, `test_live_poll_failure_stops_workflow_and_saves_samples`, `test_abort_keeps_last_committed_record_before_ui_callback`
- [ ] ntfy에는 회차 ID, 실패 단계, 중단 원인과 종료 확인 여부만 보낸다. 알림 주소와 인증 정보는 로컬에 둔다. 알림 전송 실패가 장비 정리나 로컬 기록을 막지 않는지 시험한다.
  - 현재는 `LabStore(on_failure=...)` 확장 지점만 제공한다. 상위 회차의 실패·중단 결과를 커밋한 뒤 `FailureNotice`를 동기 호출로 전달하므로 향후 처리기는 큐에 넣고 즉시 반환한다. 외부 전송이나 인증 설정은 없다. `test_notice_hook_after_commit_and_isolated`
- [ ] 사용자가 현장에서 배선·시료 이력·장비 상태를 확인하고 재시작하면 새 회차 ID로 첫 단계부터 실행한다. 실패 회차와 결과를 합치거나 덮어쓰지 않는다.

2026-12-24 모의 검증에서 4점 I-V 스윕의 세 번째 읽기에 타임아웃을 주면 수정 전에는 저장된 행이 없었다. 수정 후 레시피와 Studio 모두 앞선 2행을 보존했다. 새 회차의 4행과 기존 실패 회차의 2행은 별도로 조회됐다. 장비 연결 중 오류는 `test_failure_during_open_saves_cleanup_results`에서 확인했다. 실제 장비의 측정 간격에 미치는 저장 지연과 현장 재시작 절차는 미검증이다.
