# P0 중단과 장비 식별

[개발 기록](../DEVELOPMENT_LOG.md) · [개발 체크리스트](../IMPROVEMENTS.md)

- [ ] 가짜 버스에서 긴 I/O 도중 ESTOP을 요청한다. 대기 중인 일반 명령이 재실행되지 않고 현재 I/O가 끝나거나 타임아웃된 직후 정지 절차가 시작되는지 확인한다. 요청부터 출력 차단 확인까지 걸린 시간을 기록한다.
- [ ] 종료와 명령 제출을 동시에 시도한다. 신규 요청을 차단하고 대기자 모두에게 취소 또는 종료 예외를 전달한다. 진행 중인 I/O 정리 후 연결과 워커가 남지 않아야 한다.
- [ ] 정상 종료·오류·사용자 중단 경로에서 장비별 안전 종료를 시험한다. 출력 OFF 명령 후 상태를 조회하고 응답이 없거나 조회를 지원하지 않으면 ‘미확인’으로 표시한다.
- [ ] 별칭·주소와 물리 장비 식별자를 구분한다. 같은 모델 두 대는 독립 제어하고 한 장비를 두 주소로 중복 점유하면 차단한다. 시리얼이 없거나 모호하면 사용자가 매핑을 확인한다.
- [ ] 같은 스텝에서 같은 물리 채널에 서로 다른 설정을 쓰는 노드 두 개를 배치한다. 명시적인 순서나 제어권 이전이 없으면 실행 전에 두 노드를 표시하고 출력을 막는다. 다른 채널은 장비가 독립 제어를 지원하는 경우에만 허용한다.
- [ ] ESTOP 이후 이전 실행의 대기 명령과 수동 토글로 출력이 다시 켜지지 않는지 확인한다. 종료 확인 실패를 UI·로그·알림 모두에서 ‘미확인’으로 유지한다.

## 모의 장비 회귀 검증 (2026-12-24)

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

실장비의 출력 차단 시간과 실제 장비 주소 매핑은 현장에서 별도로 확인한다.

## 실패한 회차 처리

- [ ] 모의 통신 오류를 주입해 마지막 저장 지점·부분 데이터·실패한 그룹 경로·오류 원인·장비별 종료 확인 결과를 보존한다. 프로그램을 다시 열어도 장비 명령이 자동 실행되지 않아야 한다.
- [ ] ntfy에는 회차 ID, 실패 단계, 중단 원인과 종료 확인 여부만 보낸다. 알림 주소와 인증 정보는 로컬에 둔다. 알림 전송 실패가 장비 정리나 로컬 기록을 막지 않는지 시험한다.
- [ ] 사용자가 현장에서 배선·시료 이력·장비 상태를 확인하고 재시작하면 새 회차 ID로 첫 단계부터 실행한다. 실패 회차와 결과를 합치거나 덮어쓰지 않는다.
