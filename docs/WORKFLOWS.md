# P1 측정 워크플로우

[개발 기록](archive/DEVELOPMENT_LOG.md) · [개발 체크리스트](../IMPROVEMENTS.md)

## 포트와 실행 계약

- [x] 장비 연결 전에 포트 방향·자료형·단위·필수 연결·순환을 검사한다. 저장 후 재개방, 기본 프리셋 7종, 장비 해석 전 차단을 검증했다. `tests/test_port_contracts.py`의 `TestPortContracts` 참조.
- [x] 간선과 포트 선언에 같은 방향 규칙을 적용한다. math·plot·sink만 입력을 받고 source·instrument·control·math만 출력한다. `test_specs_respect_node_direction_without_edges`
- [x] Mute는 그룹 실행을 건너뛰지만 다른 그룹에서 들어오는 데이터 전달은 차단하지 않는다. 따라서 그래프 전체를 검사하며 Mute 그룹의 필수 입력 미연결도 실행을 차단한다. `test_muted_group_still_requires_valid_wiring`
- [x] Studio 미리보기에서 오류가 있으면 실행 버튼을 비활성화하고, 미리보기를 건너뛰어도 버퍼 초기화 전에 차단한다. `test_studio_preview_and_skip_preview_block_invalid_ports`
- [x] 중첩 그룹, Mute, 자유 상시·1회 노드의 실행 순서를 한 계획에서 계산하고 미리보기·실행·회차 기록을 대조한다. `test_preview_execution_and_stored_nested_plan`, `test_nested_for_while_groups_and_hybrid_live_and_plan_preview`

`FlowNode.inputs`와 `outputs`에 포트 이름을 두고 `input_specs`와 `output_specs`에 이름별로 `PortSpec`을 선언한다. 예를 들어 `default_iv_flow()`의 `src_iv.meas_V`는 `PortSpec("number", "V", description="측정 전압")`이다. 수신 노드의 `input_specs["in"] = PortSpec("number", "V", required=True)`는 전압으로 선언한 개별 출력만 받는다.

기존 입력은 기본적으로 선택 사항이며 자료형과 단위를 제한하지 않는다. 입력이 특정 자료형이나 단위를 요구하면 출처가 미선언인 연결도 거부한다. 단위는 문자열을 그대로 비교한다. `record`는 행 전체이며 내부 필드와 실제 측정값은 검사하지 않는다. 여러 개별 출력을 `in`으로 보내면 기존처럼 원래 키를 유지한다.

## 그룹 라이브러리와 인스턴스

1. Studio의 **모드 / 노드** 탭에서 노드를 선택하고 **선택 노드로 그룹 만들기**를 누른다. 그룹 속성의 **라이브러리에 새 버전 저장**에서 이름과 장비 역할을 지정한다. 펼쳐진 내부 노드의 포트가 모두 공개되며 방향과 키는 노드에서 가져온다. 의미·자료형·단위·입력 필수 여부는 저장 창에서 편집한다.
2. **라이브러리 그룹 배치**에서 버전을 고른다. 하위 그룹과 내부 연결을 복사하고 외부 와이어는 복사하지 않는다. 외부 필수 입력은 배치 후 연결해야 실행할 수 있다. 그룹 속성에서 역할별 장비 주소를 확인하고 **그룹 설정 적용**을 누른다. 기존 장비 노드는 빈 주소로 자동 선택할 수 있다. 새 역할 노드는 실장비 주소를 명시한다.
3. 같은 이름으로 저장하면 `<home>/groups/<이름>.vN.json`에 다음 버전을 만들고 편집한 그룹만 새 버전으로 표시한다. 파일에는 장비 주소와 파라미터가 포함된다. 배치된 인스턴스는 워크플로우 JSON에 포함되어 라이브러리 파일 없이도 열린다.
4. **버전 교체**는 선택한 그룹의 내부 구성과 파라미터를 저장본으로 교체한다. 위치·제목·상위 그룹·순서·Mute와 같은 역할·드라이버의 기존 주소는 유지한다. 내부 노드 ID·방향·포트 키·자료형·단위가 일치하는 외부 연결만 복구한다. 끊어질 연결을 확인하고 취소할 수 있다.

- [x] 공개 포트와 내부 와이어 보존, 외부 필수 입력 검사. `test_independent_instances_roundtrip`, `test_required_boundary_and_cycle`
- [x] 캔버스와 공개 포트에 같은 방향 규칙을 적용한다. 허용된 암묵 포트 `in`·`record`의 연결은 기존 형식의 그룹을 교체할 때도 유지한다. `test_implicit_ports_survive_same_version_and_legacy_files`
- [x] 역할을 생략하면 가장 가까운 인스턴스의 로컬 노드 ID를 사용한다. 부모 그룹을 저장한 뒤에도 하위 인스턴스 교체 시 주소를 유지한다. `test_parent_dialog_respects_nested_role_and_socket_directions`
- [x] 그룹 이름은 대소문자를 구분하지 않고 최초 표기를 유지한다. 중복 역할은 저장할 수 없지만 저장본으로 되돌릴 수 있다. 이때 Studio는 중복 역할의 주소를 저장본에서 가져온다고 확인 창에 표시한다. `test_duplicate_role_recovery_and_case_insensitive_versions`
- [x] 그룹 박스만 삭제해도 남은 노드·하위 그룹이 쓰는 인스턴스 ID를 신규 배치에 재사용하지 않는다. `test_studio_save_place_and_cancel_replace`
- [x] A의 파라미터와 장비 주소를 바꿔도 B와 원본 v1은 유지된다. 중첩 인스턴스마다 같은 역할 이름을 쓸 수 있다. `test_independent_instances_roundtrip`, `test_nested_instances_scope_identical_roles`
- [x] A만 v2로 교체하고 B는 v1에 유지한다. 교체 전 연결 손실을 확인하고 취소하면 원본을 유지한다. `test_replace_preview_keeps_compatible_wires_and_local_binding`, `test_studio_save_place_and_cancel_replace`
- [x] 중첩 순환 참조를 거부하고 내부 노드 실패·취소 시 상위 실행을 중단한다. 로그와 회차 요약의 `failure` 또는 `cancellation`에서 그룹 경로와 노드를 확인한다. `test_required_boundary_and_cycle`, `test_group_instance_failure_and_cancellation_paths`
- [x] 배치 사이 또는 반복 간 대기 중 중단하면 `cancellation.group_path`와 중단 로그에 그룹 경로를 남긴다. 실행 중인 노드가 없으므로 `node_id`는 생략한다. `test_group_cancellation_between_batches_and_during_settle`

## 오프라인 구성과 실행 전 검사

1. Studio에서 **오프라인 · 예비 I-V → 분석 → Sweep** 프리셋을 연다. 새로 구성하려면 **모드 / 노드 → + 역할 노드**에서 역할과 기능 ID, 필요한 수치 출력과 단위를 입력한다. **오프라인 검사**는 장비 검색 없이 포트와 단위, 선행 분석의 입력과 순서를 검사한다. 미연결 노드는 설계와 저장이 가능하다.
2. 노드 속성에서 드라이버·주소·스텝·선행 분석을 지정하고 **장비 연결 설정 적용**을 누른다. 채널을 지원하는 모드는 설정 JSON에 `"channel": 1`처럼 정수로 지정한다. 예제에서는 두 역할 노드에 모두 Keithley 2400을 선택한다. 모의 모드는 주소를 비워 둘 수 있다.
3. **실행**을 누르면 미리보기와 실행기가 같은 연결 검사를 수행한다. 역할은 드라이버 YAML의 `roles`, 기능은 해당 드라이버에 등록된 모드 ID로 대조한다. 역할 노드의 개별 출력은 모드의 `outputs`, `output_units`, `output_types`에 맞아야 한다. 단위를 선언한 출력은 자료형을 생략하면 수치로 해석한다. 실제 연결 뒤의 주소와 채널은 회차의 `params.bindings`에 기록한다.

예제의 `depends_on`은 앞 스텝의 한 측정 노드가 직접 공급한 Math 분석을 요구한다. 분석이 실패하거나 이번 반복에서 입력이 없으면 다음 출력을 차단한다. 분석값에 따른 Sweep 범위 자동 변경은 아직 적용하지 않는다. 실제 장비 식별과 물리적 중복 점유는 연결 단계에서 확인한다.

- [x] 드라이버 없는 그래프 저장·재개방과 오프라인 검증. `test_offline_roundtrip_and_dependency_order`, `test_studio_unbound_design_and_binding`, `test_skipped_child_cannot_reuse_prior_iteration`
- [x] 실행 전 역할·기능·채널·For 전체 설정 범위와 점유 충돌을 노드별로 표시한다. 모의 검증은 `test_unbound_role_mode_and_range_fail_before_open`, `test_channel_range_and_conflict`, `test_preflight_driver_cannot_be_replaced_by_bench_alias` 참조. 실제 장비 연결 검증은 대기 중이다.
- [x] 공통 실행기의 제조사별 역할·실시간 변경·출력 복원 분기를 드라이버 선언과 모드 훅으로 옮겼다. YAML 명령과 Python 훅을 사용한다. `test_plugin_role_and_operation_without_manufacturer_table`, `test_k2400_power_limit_and_live_output_toggle`
- [x] Hold 이후 동일 장비에 다른 노드가 쓰면 차단한다. `read_only=True`인 모드와 드라이버가 독립 제어를 선언한 서로 다른 채널은 허용한다. `test_hold_conflict_read_only_and_loop_reentry`, `test_parallel_channels_require_driver_capability`, `test_gpib_shared_bus_serialized`, `test_dedicated_buses_parallel`
- [x] 그룹 작업 중 열린 장비 주소의 `bus_key()`가 같은 장비만 자유 폴링을 멈춘다. 미리보기는 지정된 GPIB 보드를 비교한다. 주소가 없을 때만 드라이버 선언으로 공유 가능성을 표시하며, 주소와 선언이 모두 없으면 보드를 추정하지 않는다. `test_preview_and_runtime_pause_only_same_gpib_board`
- [x] Hold 점유 검사와 실행기가 반복 모드의 대소문자와 While 반복 한도 기본값을 동일하게 처리한다. `test_loop_defaults_match_executor_for_hold_claims`
- [x] Studio에서 미연결 역할의 null 값을 빈 설정으로 표시한다. 레시피의 필수 장비 및 다른 노드가 제공하는 선택 장비의 점유 충돌을 미리보기·건너뛰기·실행 경로에서 검사한다. `test_studio_unbound_design_and_binding`, `test_optional_recipe_claim_matches_executor_regardless_of_order`
- [x] Wait Until에서 허용 범위를 벗어나거나 표본 간격이 길어지면 연속 유지 시간을 초기화한다. 센서 무응답은 타임아웃으로 종료한다. `test_window_resets_on_excursion_missing_and_gap`, `test_silent_sensor_timeout_does_not_reuse_initial_hold_value`, `test_wait_cancel`

## 실행 순서와 이식성

- [x] 루트를 깊이 0으로 두고 12까지 허용한다. 13부터 장비 연결 전에 차단한다. `test_group_depth_limit_before_device_resolution`
- [x] Studio에서 그룹·노드 순서를 바꾸면 미리보기 텍스트와 계획이 즉시 갱신된다. `test_preview_refreshes_after_group_and_node_order_changes`

- [x] 부모 1번 → 자식 2번 → 부모 3번 순서를 미리보기·실제 노드 시작·SQLite 기록에서 대조했다. While 조건이 거짓인 그룹은 예정에만 남는다. `test_preview_execution_and_stored_nested_plan`
- [x] 병렬 배치의 표시·기록 순서는 노드 ID순이다. 같은 순번이면 직속 노드 병렬 배치를 먼저 실행하고 자식 그룹은 ID 순으로 실행한다. 미리보기 이후 반복 횟수 변경과 그룹 순환 참조를 장비 연결 전에 차단한다. `test_parallel_batch_precedes_equal_order_children_and_repeats`

`FlowGraph.compile_plan()`은 Mute 그룹과 그 하위 그룹을 제외한다. Studio(`hybrid_live=True`)는 자유 노드를 스텝 순으로 먼저 시작하고 상시 노드를 폴링하면서 그룹을 실행한다. 일반 실행(`False`)은 그룹 후 자유 노드를 실행한다. 미리보기에도 같은 옵션을 전달한다. Studio에서 미리보기와 실행 직전 계획이 다르면 다시 확인해야 한다.

`LabStore.get_run(id)`의 `params.execution_plan.blocks`는 반복을 펼치기 전 그룹과 배치 목록이다. `group`이 null이면 자유 노드다. `summary.started_batches`는 실제 시작한 배치별 노드 ID를 반복 순서대로 담는다. 한 배치 안의 ID 순서는 병렬 작업의 완료 순서를 뜻하지 않는다. 백그라운드 폴링은 별도 배치로 세지 않는다.

- [ ] 다른 제조사의 장비로 역할을 다시 연결해도 그룹·조건식·반복 구조를 보존한다. 포트의 물리량·단위·설정값과 측정값·스칼라와 배열을 비교하고 사라진 포트는 표시한다. 필수 연결을 복구하기 전에는 실행을 막는다.
- [ ] 워크플로우에 형식 버전을 저장한다. 공개 스키마·노드 입출력 목록·예제 JSON으로 외부 도구가 만든 초안을 열고, 미지원 버전이나 누락된 포트를 조용히 삭제하지 않는지 검사한다.
- [x] While 조건 충족과 반복 한도 소진을 구분한다. 안정화에 실패해 한도에 도달하면 `LIMIT_REACHED`를 상위 그룹에 전달하고 성공 경로로 넘어가지 않는다. `test_condition_met_on_last_iteration`, `test_limit_reached_propagates_without_success_path`, `test_wait_result_decides_final_while_check`

### 안정화 대기와 While 종료

- [x] 같은 물리 버스에서 병렬 장비가 모두 끝나면 Wait Until이 실행 중이어도 센서 폴링을 재개한다. Studio `--sim`에서 GPIB0의 bias → [lcr, wait] → next 완료를 확인했다. `test_same_bus_wait_resumes_after_last_instrument`
- [x] 폴링을 지원하는 Hold만 센서로 선택할 수 있다. YAML 모드는 기반 모드의 폴링을 위임받는다. `test_pulse_hold_rejected_before_open`, `test_yaml_hold_delegates_poll_to_base`, `test_studio_sensor_and_field_selection`

Studio에서 선행 Hold 장비 뒤의 별도 스텝에 제어 모드 **Wait Until**을 추가한다. 센서 노드와 수치 출력 키를 선택하고 측정값과 같은 단위로 목표값과 절대 허용 오차를 지정한다. 예를 들어 `bias.meas_V`에 목표 1 V, 오차 0.05 V를 지정하면 0.95~1.05 V 양 끝값을 포함한다.

대기 시작 후 새로 읽은 표본만 사용한다. 값 누락·비정상 수치·범위 이탈·최대 표본 간격(`max_gap_s`) 초과 시 연속 시간을 다시 잰다. 최대 간격은 폴링 대기와 장비 응답 시간을 합친 정상 표본 간격보다 길게 잡는다. `stable_s` 이상 유지한 것을 새 표본으로 확인하면 `value`, `stable_s`, `waited_s`를 출력한다. 전체 제한 시간(`timeout_s`)은 유지 시간보다 길어야 하며 초기화되지 않는다. 시간 초과 시 실행이 실패하고 `summary.failure.code`에 `TIMEOUT`이 남는다.

While 식은 **계속 반복할 조건**이다. 마지막 허용 반복 후에도 다음 `iter_idx`로 식만 다시 평가한다. 거짓이면 `CONDITION_MET`, 참이면 `LIMIT_REACHED`다. 빈 식은 항상 참이므로 고정 횟수 실행에는 Repeat를 사용한다. 예를 들어 `iter_idx == 1 or value > 2`는 첫 반복을 실행하고 이후 Wait Until의 값이 2를 넘으면 반복한다. SQLite의 `summary.while_results`에 그룹 ID·실행 횟수·결과를 기록한다. 한도 소진 시 `summary.failure`에 코드와 그룹 경로가 남는다.

## 적응형 측정과 재현성

- [ ] 실행 상태와 측정 판정을 분리한다. 접촉 검사에서 실행 성공과 판정 실패가 동시에 가능해야 한다. 데이터 부족은 판정 보류로 구분한다. 분석이 정상 종료해도 V*를 찾지 못하면 판정 실패를 기록하고 후속 Sweep을 건너뛴다.
- [ ] V*와 폭 ΔV로 계산한 양 끝점, 간격, 포인트 수를 명령 전 검증한다. 단위 불일치·NaN·무한대·역전 범위·장비 또는 시료 한도 초과 시 해당 후속 Sweep의 출력 명령이 0건인지 모의 장비로 확인한다.
- [ ] 워크플로우 전체와 그룹·드라이버 버전, 장비 매핑, 원본 데이터 참조, 분석값, 실제 적용한 파라미터를 실행별로 저장한다. 라이브러리 변경 후에도 과거 실행 조건을 조회할 수 있어야 한다.
- [ ] 두 인스턴스가 같은 이름의 값을 내보내도 조건식은 지정한 인스턴스의 이번 반복 결과만 읽는다. 값이 누락되면 직전 반복의 값으로 다음 출력을 결정하지 않는다.
- [ ] 스텝 원본을 저장한 뒤 후처리 그룹을 실행한다. 분석 중에도 필요한 Hold 감시와 중단 요청이 동작하고 분석 실패 후 원본을 다시 읽을 수 있어야 한다.
- [ ] 읽기 전용 타임라인에서 노드별 대기·실행·종료 시각, 버스 점유, 판정, 중단 원인을 확인한다.
- [ ] 기존 동작을 테스트로 고정한 뒤 `lablive/core/flow.py`의 그래프 정의·검증·실행·기록 책임을 단계별로 분리한다.

## 외부 분석 노드와 IPC

- [ ] 입력·출력 포트의 자료형, 단위, 필수 여부와 API 버전을 정의한다. 동일한 예비 I–V 데이터를 내부 함수와 별도 프로세스의 로컬 HTTP 분석기에 보내 동등한 판정과 V*를 얻는지 비교한다.
- [ ] HTTP는 선택한 외부 분석 노드에만 적용한다. 첫 구현은 루프백 HTTP + JSON으로 제한한다. 장비 세션과 출력 권한은 기존 제어 계층에 두고, 외부 결과는 내부 범위 검사를 통과해야 한다.
- [ ] 분석기 미실행·강제 종료·시간 초과·잘못된 응답·취소 후 늦게 온 응답을 모사한다. 후속 출력은 0건이어야 하며, ESTOP은 분석 응답을 기다리지 않아야 한다. 실행 및 요청 ID로 이전 결과의 재사용을 차단한다.
