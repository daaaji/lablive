# 복합 실험과 확장 후보

[개발 기록](archive/DEVELOPMENT_LOG.md) · [개발 체크리스트](../IMPROVEMENTS.md) · [0.10.0 체크리스트](LABLIVE_0.10.0_CHECKLIST.md)

## P2 · 복합 실험 검증

- [x] 온도 제어와 안정화 대기를 연결하고, 하드웨어 트리거 지원 여부와 소프트웨어 명령 시각을 구분해 기록한다. [모의 온도 제어와 안정화](WORKFLOWS.md#모의-온도-제어와-안정화) · `tests/test_temperature.py`의 `test_stabilize_heating_and_cooling`
- [x] 과부하·컴플라이언스·온도 이탈을 포인트별 품질 플래그로 저장한다. 원시값과 판정 근거를 함께 조회한다. [포인트별 품질 조회](WORKFLOWS.md#포인트별-품질-조회) · `test_default_combinations_and_flagged_cli`, `test_fresh_temperature_and_multiple_flags`
- [x] 버스별로 예약·큐 등록·전송·응답·처리 완료 시각을 기록한다. 후처리 부하를 켜고 끈 두 조건에서 폴링 간격의 P99와 최댓값, 누락 횟수를 비교한다. [모의 비교 결과](WORKFLOWS.md#버스별-시각과-폴링-부하-비교) · `test_benchmark_roundtrip_and_bus_stages`, `test_nearest_rank_p99_and_max`
- [x] 모의 광어드미턴스 실험에서 온도 13개 × 조명 2개 × 바이어스 4개 × 주파수 81개 × 반복 3회 = 25,272점을 검증한다. 중단 회차는 부분 데이터로 남기고 처음부터 다시 실행한 새 회차에서만 전체 조합의 누락·중복을 검사한다. [대규모 조합 검증](WORKFLOWS.md#대규모-조합-검증) · `test_partial_then_new_run`
- [x] 모의 장비와 기록 재생으로 공유 버스 지연, 응답 누락·손상, 온도 이탈, 분석기 중단을 재현한다. 실제 시간 대기 없이 가상 시계로 장시간 시나리오를 반복하고 정상 실행과 처음부터 다시 시작한 새 회차의 포인트 키 집합 및 중복 건수를 비교한다. [가상 시계와 장애 재현](WORKFLOWS.md#가상-시계와-장애-재현) · `test_faults_and_fresh_restart`, `test_repeated_source_and_boundary_injection`, `test_changed_command_stops_and_preserves_failure`

### P2 성능 검토 후보

대용량 파형의 복사 비용과 처리 지연을 측정한 뒤 바이너리 전송이나 공유 메모리 도입을 판단한다. 제조사 SDK 충돌이 확인되면 해당 드라이버의 프로세스 격리를 검토한다. 두 항목 모두 복합 실험 검증의 선행 조건에서 제외한다.

## P3 · 확장 후보

- [x] 원격 읽기 전용 모니터링에서 제어 명령이 전달되지 않는지 확인한다. [원격 읽기 전용 모니터](PLATFORM.md#원격-읽기-전용-모니터) · `test_control_requests_never_reach_devices_or_store`, `test_database_read_only_even_without_query_only`, `test_remote_requires_tls`
- [x] 다중 사용자 예약 시 동일 장비의 중복 점유를 차단한다. [다중 사용자 장비 예약](PLATFORM.md#다중-사용자-장비-예약) · 같은 PC와 데이터 폴더에서 모의 검증 · `test_concurrent_booking_atomic`, `test_cross_process_exclusion_and_dead_process`, `test_release_waits_for_worker_exit`, `test_estop_bypasses_active_lease`
- [ ] AI가 제안한 실험도 동일한 사전 검사를 거치고 사용자가 실행을 선택하기 전까지 초안으로 유지한다.

0.10.0 출시 작업 순서와 이후 버전 이관 범위(AI 실험 설계 포함)는 [0.10.0 개발·배포 체크리스트](LABLIVE_0.10.0_CHECKLIST.md)에서 관리한다.
