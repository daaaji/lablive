# P1 측정 워크플로우

[개발 기록](archive/DEVELOPMENT_LOG.md) · [개발 체크리스트](../IMPROVEMENTS.md) · [0.10.0 체크리스트](LABLIVE_0.10.0_CHECKLIST.md)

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

예제의 `depends_on`은 선행 Math 분석의 완료를 요구한다. 여러 노드를 참조하는 Math와 그 결과를 읽는 후속 Math도 지정할 수 있다. 분석이 실패하거나 이번 반복에서 입력이 없으면 다음 출력 배치를 시작하지 않는다. 기본 Sweep 구간은 고정이며 [동적 설정](#동적-장비-파라미터-사용법)을 추가하면 분석값을 따라간다. 실제 장비 식별과 물리적 중복 점유는 연결 단계에서 확인한다.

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

- [x] 타 제조사를 가정한 모의 SMU 플러그인으로 역할을 재연결했다. 그룹·와이어·For·If와 동적 설정을 보존하고 출력 누락, 물리량·단위·설정값과 측정값·스칼라와 배열의 불일치 및 필수 입력 결손을 장비 연결 전에 차단했다. `tests/test_role_rebinding.py`의 `test_studio_reconnect_preserves_design`, `test_rebound_loop_wire_branch_and_dynamic_parameter`, `test_unsupported_outputs_block_before_open`, `test_scope_requires_array_port` 참조. 실장비 미검증.
- [x] 워크플로우 형식 v1과 공개 스키마·노드 입출력 목록·예제 JSON을 추가했다. 외부 초안과 내장 프리셋의 왕복, 구버전 변환, 미지원 버전 거부 및 누락 포트 보존을 확인했다. `tests/test_workflow_format.py`의 `test_schema_catalog_and_builtin_roundtrips`, `test_legacy_upgrade_and_nested_version`, `test_studio_rejection_preserves_open_graph_and_warns_on_missing_port` 참조.
- [x] While 조건 충족과 반복 한도 소진을 구분한다. 안정화에 실패해 한도에 도달하면 `LIMIT_REACHED`를 상위 그룹에 전달하고 성공 경로로 넘어가지 않는다. `test_condition_met_on_last_iteration`, `test_limit_reached_propagates_without_success_path`, `test_wait_result_decides_final_while_check`

### 워크플로우 JSON 형식 v1

[공개 JSON Schema (Draft 2020-12)](../lablive/core/workflow.schema.json) · [내장 노드 입출력 목록](workflow/ports.v1.json) · [장비 없는 예제](workflow/example.v1.json)

저장소 루트에서 가상환경을 활성화하고 `python -m pip install -e ".[studio]"`로 검증기 의존성을 설치한다. `lablive studio --sim`에서 예제 파일을 열고 오프라인 검사 후 실행한다. 대기 노드의 0.01초가 Math를 거쳐 결과 버퍼에 `ms = 10.0`으로 남는다. 예제에는 장비 노드나 HTTP 호출이 없다.

| 항목 | 외부 도구 작성 규칙 |
| --- | --- |
| 문서 | UTF-8 JSON 객체에 정수 `format_version: 1`, 배열 `nodes`와 `edges`를 넣는다. `name`과 `groups`는 선택 사항이다. |
| 그룹 | `id`는 그룹 안에서 중복되지 않게 정한다. `parent_group_id`는 상위 그룹을 가리킨다. `loop_mode`는 `repeat`, `for`, `while`, `if`, `else` 중 하나이며 If와 While은 `while_expr`을 사용한다. |
| 노드 | 노드 전체에서 고유한 `id`와 `kind`가 필요하다. `group_id`와 `step_order`로 소속과 순서를 정한다. 설정은 `config`에 넣는다. 수식에서 참조할 ID는 Python 식별자 형태를 권장한다. |
| 포트 | `inputs`·`outputs`에는 이름을, `input_specs`·`output_specs`에는 이름별 규격을 넣는다. 장비·제어·레시피·Math에는 `record` 출력이 있고 Math·Plot·Sink의 입력 목록이 비어 있으면 `in`을 사용한다. |
| 연결 | `src_node`, `src_port`, `dst_node`, `dst_port`를 모두 명시한다. 이름이 바뀐 장비 출력은 [역할 재연결](#다른-제조사-장비로-역할-재연결)로 복구한다. |

입출력 목록의 `kinds`는 기본 포트, `operations`는 내장 장비·제어 모드의 역할, 설정 입력 및 출력 규격, `recipes`는 레시피별 장비 역할과 설정·출력 목록이다. `params.type`은 Python 설정 자료형이다. 플러그인은 포함하지 않는다. 내장 선언을 변경한 경우 `python -m lablive.core.workflow_catalog docs/workflow/ports.v1.json`으로 목록을 다시 생성한다.

형식 검사는 파일 구조를 확인한다. 실행 가능 여부는 연결·수식·장비 호환성·안전 한도 검사까지 거쳐야 한다. Python에서 장비를 열지 않고 파일을 확인할 수 있다.

```python
from lablive.core.flow import FlowGraph
from lablive.core.modes import ModeRegistry

graph = FlowGraph.load_json("docs/workflow/example.v1.json")
print(graph.describe_plan(ModeRegistry().load_all())["errors"])  # []
```

- 버전이 없는 기존 파일은 열 때만 변환한다. 과거에 생략할 수 있던 연결 포트는 `record`와 `in`으로 복원한다. 저장할 때 v1을 기록한다. 그룹 라이브러리의 바깥쪽 `format`과 내부 `graph.format_version`은 별개다.
- 미지원 버전, 중복 JSON 키·노드 ID·그룹 ID, 존재하지 않는 소속 그룹, v1 연결의 필드 누락은 파일 열기 단계에서 거부한다. Studio에 열려 있던 작업은 유지한다.
- 연결 필드가 모두 있지만 참조한 노드나 포트가 사라진 초안은 경고와 함께 연다. 그릴 수 없는 연결도 JSON에 남고 실행은 차단된다. 원본을 수정하거나 포트를 복구한 뒤 다시 검사한다.

### 다른 제조사 장비로 역할 재연결

1. **역할 노드**의 드라이버 목록에서 같은 역할과 기능 ID를 지원하는 장비를 선택한다. 제조사 변경 시 이전 주소는 지워진다. 주소와 설정 JSON을 확인한다. 모드 파라미터 이름이나 단위는 자동 변환하지 않는다.
2. **출력** 행의 왼쪽은 워크플로우가 사용하는 이름이고 오른쪽은 드라이버의 필드다. 예를 들어 `meas_V ← volts`, `meas_I_A ← amps`로 선택한다. 다른 이름을 자동으로 추측하지 않는다. 물리량 ID와 단위, 값 구분, 형태가 맞는지 확인한다. 같은 장비 출력을 여러 이름에 중복 연결할 수 없다.
3. **장비 연결 설정 적용**을 누른다. 출력 누락 상태로도 설계를 저장할 수 있다. **오프라인 검사**에서 누락 또는 불일치한 필드를 확인한 뒤 모든 선언 출력과 필수 입력을 복구해야 실행할 수 있다. Math·For·If·While과 연결선은 기존 이름을 계속 사용한다.
4. 이름이 달라진 출력은 노드의 `config.output_map`과 실행 기록 `params.bindings`에 `{"meas_V":"volts","meas_I_A":"amps"}`처럼 저장된다. 원본 장비 표본은 장비 필드명으로 보존한다. 그룹 형식 1의 이전 포트 목록도 열 수 있다. `test_mapping_preview_and_legacy_library`

드라이버 YAML의 `roles`와 모드의 기능 ID가 일치해야 후보에 표시된다. 모드 YAML의 출력 선언 예시는 다음과 같다.

```yaml
outputs: [volts, amps, target]
output_units: {volts: V, amps: A, target: V}
output_metadata:
  volts: {quantity: voltage, value_kind: measurement, shape: scalar}
  amps: {quantity: current, value_kind: measurement, shape: scalar}
  target: {quantity: voltage, value_kind: setpoint, shape: scalar}
```

Python 모드도 같은 속성을 사용한다. `shape`는 기본 `scalar`이며 파형은 `array`로 지정한다. 기존 역할에 물리량이나 값 구분이 없으면 Studio가 변경 전 모드에 선언된 정보를 가져온다. 양쪽 모두 생략한 속성은 검증할 수 없다. 요구 속성이 지정됐는데 새 장비가 누락한 경우에는 실행을 차단한다. 메타데이터는 실제 장비의 교정이나 정확도를 보증하지 않는다.

- YAML의 `output_metadata`를 생략하거나 비워 두면 기본 모드의 선언을 상속한다. 기본 모드가 없으면 빈 매핑을 사용한다. 명시적인 `{}`는 상속을 해제한다. `test_yaml_empty_metadata_inherits_but_empty_mapping_clears`
- 모드 레지스트리가 있으면 일반 장비 노드의 배열 출력도 스칼라 수식에서 사전 차단한다. 같은 장비 출력의 중복 매핑과 일반 노드의 `output_map`도 장비를 열기 전에 거부한다. `test_plain_scope_array_reference_before_open`, `test_duplicate_and_non_role_mapping_before_open`
- 출력 매핑을 사용하고 모드가 `ctx.emit()`으로만 표본을 제공한 경우, 정상 종료 시 남은 원본 표본을 `raw_<노드 ID>` 시계열에 저장한다. 이미 시계열로 저장된 표본은 중복 저장하지 않는다. `test_rebound_loop_wire_branch_and_dynamic_parameter`에서 반복 측정한 `volts`와 `amps`를 SQLite에서 확인했다.

### 안정화 대기와 While 종료

- [x] 같은 물리 버스에서 병렬 장비가 모두 끝나면 Wait Until이 실행 중이어도 센서 폴링을 재개한다. Studio `--sim`에서 GPIB0의 bias → [lcr, wait] → next 완료를 확인했다. `test_same_bus_wait_resumes_after_last_instrument`
- [x] 폴링을 지원하는 Hold만 센서로 선택할 수 있다. YAML 모드는 기반 모드의 폴링을 위임받는다. `test_pulse_hold_rejected_before_open`, `test_yaml_hold_delegates_poll_to_base`, `test_studio_sensor_and_field_selection`

Studio에서 선행 Hold 장비 뒤의 별도 스텝에 제어 모드 **Wait Until**을 추가한다. 센서 노드와 수치 출력 키를 선택하고 측정값과 같은 단위로 목표값과 절대 허용 오차를 지정한다. 예를 들어 `bias.meas_V`에 목표 1 V, 오차 0.05 V를 지정하면 0.95~1.05 V 양 끝값을 포함한다.

대기 시작 후 새로 읽은 표본만 사용한다. 값 누락·비정상 수치·범위 이탈·최대 표본 간격(`max_gap_s`) 초과 시 연속 시간을 다시 잰다. 최대 간격은 폴링 대기와 장비 응답 시간을 합친 정상 표본 간격보다 길게 잡는다. `stable_s` 이상 유지한 것을 새 표본으로 확인하면 `value`, `stable_s`, `waited_s`를 출력한다. 전체 제한 시간(`timeout_s`)은 유지 시간보다 길어야 하며 초기화되지 않는다. 시간 초과 시 실행이 실패하고 `summary.failure.code`에 `TIMEOUT`이 남는다.

While 식은 **계속 반복할 조건**이다. 마지막 허용 반복 후에도 다음 `iter_idx`로 식만 다시 평가한다. 거짓이면 `CONDITION_MET`, 참이면 `LIMIT_REACHED`다. 빈 식은 항상 참이므로 고정 횟수 실행에는 Repeat를 사용한다. 예를 들어 `iter_idx == 1 or value > 2`는 첫 반복을 실행하고 이후 Wait Until의 값이 2를 넘으면 반복한다. SQLite의 `summary.while_results`에 그룹 ID·실행 횟수·결과를 기록한다. 한도 소진 시 `summary.failure`에 코드와 그룹 경로가 남는다.

## 모의 온도 제어와 안정화

`lablive studio --sim`에서 **모의 온도 제어 → 안정화 대기 → 판독 (SIM)** 프리셋을 열고 실행한다. 온도 추이 그래프와 안정화 후 판독값 표가 표시된다. 목표 순서는 **목표 온도 (°C)** 그룹의 For 값(`30,27`)에서 바꾼다. 각 반복의 `target`이 온도 제어와 Wait Until 양쪽에 적용된다.

- `sim_temperature`는 25°C에서 시작한다. 목표가 바뀌면 직전 온도에서 새 목표로 지수적으로 접근한다. 기본 열 시정수는 0.25초다. 실제 시간으로 동작하며 실장비 모드에서는 장비 탐색 전에 거부한다.
- Wait Until은 `stage.temp_c`만 감시한다. 목표 ±0.1°C 안에서 새 표본이 0.4초 이상 연속 유지되면 판독한다. 표본 간격이 1초를 넘으면 유지 시간을 다시 잰다. 단계별 대기 한도는 6초다.
- 정상 종료 시 `raw_stage`, `raw_stable`, `raw_read`에서 온도 추이, 유지·대기 시간, 최종 판독값을 확인한다. 대기 중 시간 초과나 사용자 중단 시 해당 단계의 판독을 건너뛰고 부분 표본을 보존한다.
- 회차 장비 정보의 `hardware_trigger_supported`는 모의 온도 제어기에서 `false`다. 지원 여부가 명시되지 않은 장비는 `null`이다. 온도 표본의 `software_command_utc`는 버스 작업자가 설정 또는 판독 명령을 처리한 UTC 시각이다. 이 값으로 하드웨어 트리거 시차를 추정할 수 없다.

## 모의 광어드미턴스 복합 Sweep

Studio에서 **모의 광어드미턴스 복합 Sweep (SIM)** 프리셋을 연다. 각 목표 온도에서 Wait Until을 한 번 통과하면 조명과 바이어스 For 그룹이 순서대로 실행된다. 각 바이어스에서 주파수 전체를 로그 간격으로 훑고 반복한다. 기본값은 30°C와 27°C, 상대 조명 0과 1, 바이어스 0 V와 −1 V, 100 Hz~100 kHz의 5점, 2회 반복으로 총 80점이다.

온도 제어기에서 매 포인트마다 새로 읽은 온도를 사용한다. 조명·바이어스와 전기 응답은 병렬 RC 모의 모델로 생성한다. `G`는 온도와 조명에 따른 컨덕턴스, `B`는 주파수와 정전용량에 따른 서셉턴스다. `Y`는 두 성분으로 계산한 어드미턴스 크기이고 `raw_I_A`는 바이어스와 G의 곱이다. 범위를 벗어나도 모의 원시값을 그대로 저장한다. 모의 판정 기준은 실장비 출력 제한이나 보호 동작을 구현하지 않는다.

| 품질 플래그 | 저장된 판정 근거 | 기본 기준 |
| --- | --- | --- |
| `OVERLOAD` | `Y > range_S`이면 `overload=1` | 0.0005 S |
| `COMPLIANCE` | `abs(raw_I_A) >= limit_A`이면 `trip=1` | 15 µA |
| `TEMP_DEVIATION` | `temp_c`가 `setpoint_c ± tolerance_c` 양 끝을 포함한 범위 밖이면 `temp_deviation=1` | ±0.1°C |

`quality_flags`에는 해당 항목을 모두 세로줄로 연결해 저장한다. 해당 항목이 없으면 `OK`다. 플래그가 있어도 다음 포인트로 진행한다. Sweep 자체의 온도 허용 오차와 Wait Until의 진입 허용 오차는 따로 설정한다. 온도 Hold가 꺼져 있거나 판정값이 유한하지 않으면 실행에 실패한다.

### 포인트별 품질 조회

같은 데이터 폴더를 지정해서 Studio 실행 후 조회한다. 아래 예제에서는 첫 명령으로 Studio를 열고 프리셋을 실행한다.

```powershell
lablive --home .\sim-data studio --sim
lablive --home .\sim-data runs quality latest
lablive --home .\sim-data runs quality latest --flagged
```

`--home`을 생략하고 Studio를 `--sim`으로 실행했다면 조회 시 평소 데이터 폴더의 `sim` 하위 폴더를 지정한다. `latest` 대신 회차 ID를 사용할 수 있다. 결과의 `total`과 `flagged`는 전체 포인트 수와 플래그가 하나 이상인 포인트 수다. `--flagged`는 반환하는 행만 필터링한다. `series`와 1부터 시작하는 `row`로 원본을 찾는다. 중단 회차에는 완료된 시계열과 미완료 단계의 `partial_sweep` 표본이 함께 남는다. 조회 시 현재 설정으로 다시 판정하지 않는다.

### 대규모 조합 검증

모의 검증에서 목표 온도 `20->32:1`, 조명 `0,1`, 바이어스 `0,-0.5,-1,-2`, 100 Hz~100 kHz 81점, 3회 반복을 사용했다. 시간 단축을 위해 열 시정수 0.01초, 연속 유지 0.05초를 적용했다. 250번째 포인트 저장 직후 중단하고 새 회차로 처음부터 실행했다. 기존 회차는 250점을 유지했고 새 회차는 25,272점이었다. 새 회차에서만 `setpoint_c, light, bias_V, freq_Hz, repeat` 조합을 예상 집합과 대조했다. 주파수는 `100 × 1000^(i/80)` (i = 0~80)과 측정 주파수를 각각 소수점 아래 6자리로 반올림했다. 누락·추가·중복은 각각 0건이었다. 기본 회귀 테스트는 80점 조합 대조와 작은 중단·재시작 예제를 사용한다. `tests/test_admittance.py` 참조.

### 가상 시계와 장애 재현

`fault-replay --sim`은 모의 광어드미턴스 측정의 정상 기록을 만든 뒤 같은 기록을 다섯 번 재생하고, 마지막에 새 가상 장비로 처음부터 측정한다. 기본 실행은 80점이며 4번째 포인트에 장애를 주입한다. 전체 조합은 앞 절의 25,272점이다. 아래 명령은 정상 회차 ID를 재사용해 가상 실험을 반복한다.

```powershell
$run = lablive --home .\sim-data fault-replay --sim --full --at 251 | ConvertFrom-Json
$run.comparison
lablive --home .\sim-data runs virtual-trace $run.trials[1].run_id
lablive --home .\sim-data runs quality $run.trials[3].run_id --flagged
lablive --home .\sim-data fault-replay --sim --source $run.normal --at 251
```

- `--at`은 1부터 시작한다. `--source`에는 같은 데이터 폴더의 정상 가상 회차만 지정하며, 기록의 측정 계획을 사용한다. 일반 Studio 회차나 실장비 로그는 지원하지 않는다.
- 가상 시간은 0 µs에서 시작한다. 기존 온도 응답 모델과 연속 안정화 판정을 거치고 매 포인트에서 가상 시간 30초를 진행한다. 3개 요청을 동시에 예약해 같은 GPIB0의 SMU와 LCR은 순서대로, 별도 버스의 온도 센서는 독립적으로 처리한다. 정상 명령당 2 ms, 타임아웃은 1초다. 실제 시간 대기나 장비 탐색·전송은 없다.
- 가상 회차의 SQLite `commands` 시계열에 요청·응답 원문, 포인트, 버스, 주소, 타임아웃과 상대 시각을 저장한다. 재생 시 순번·포인트·버스·주소·요청·타임아웃을 대조하고 정상 기록에서 응답과 처리 시간을 가져온다. 요청이 다르면 기대한 요청과 기록을 보고하고 재생을 멈춘다. 종료 시 별도 `shutdown` 시계열에 모의 SMU와 온도 제어기의 OFF 및 확인 요청을 남긴다.
- `runs virtual-trace`는 해당 회차의 장애 지점 또는 첫 포인트를 표시한다. `--point N`으로 다른 지점을 지정한다. `runs quality`에서는 분석을 마친 포인트만 조회한다. 가상 회차의 시작·종료 일시는 실제 실행 시각이며 `virtual_us`는 가상 경과 시간이다.

| 장애 | 주입과 기대 결과 |
| --- | --- |
| `delay` | SMU 응답에 500 ms를 더해 같은 버스의 LCR이 502 ms 대기한다. 온도 센서는 정상 진행한다. |
| `missing` | LCR 무응답으로 `TIMEOUT` 실패. 응답 시각은 비워 둔다. |
| `corrupt` | LCR 응답을 숫자로 해석할 수 없어 `INVALID_RESPONSE`로 실패한다. |
| `drift` | 온도 표본 한 건에 +2°C를 주입한다. 해당 포인트에만 `TEMP_DEVIATION`이 남는다. |
| `analyzer_stop` | 원시 응답 수신 후 판정 전에 분석 중단을 모의한다. `ANALYZER_STOPPED`와 부분 결과를 보존한다. |

2026-12-31 검증에서 251번째 지점의 응답 누락·손상 및 분석 중단 회차는 각각 250점을 보존했다. 정상 측정과 재시작은 각각 가상 시간 758,274.696초 동안 25,272점을 생성했다. 온도·조명·바이어스·반복·주파수 키의 누락·추가와 양쪽 중복은 모두 0건이었다. 같은 정상 회차를 다시 재생해 장애 5건과 재시작의 명령·응답·가상 시각·포인트·종료 기록 일치를 확인했다. `tests/test_fault_replay.py`는 작은 조합으로 이 동작을 검증한다. 이 검증은 가상 장비와 동기식 재생 경로에 한정하며 실제 분석기 프로세스 종료나 OS 스레드 경합은 별도 검증 대상이다.

## 적응형 측정 개발 순서

1. [x] **공통 변수 참조 및 스코프 관리** — While과 Math에 적용했다. 모의 검증은 `tests/test_variables.py` 참조.
2. [x] **동적 장비 파라미터 바인딩** — 실행 직전에 확정된 값을 읽고 포트 단위·허용 범위·안전 한도를 검사한다. 검사를 통과한 실제 설정을 기록한다. 모의 검증은 `tests/test_dynamic_parameters.py` 참조.
3. [x] **If/Else 및 판정 기반 분기** — 모의 Sweep 차단과 SQLite 판정 기록을 확인했다. `test_branch_blocks_dynamic_sweep`, `test_branch_verdict_and_sqlite`
4. [x] **분광 응답도 프리셋으로 통합 검증** — Studio 모의 실행 21점 완료. 두 유효 파장에서 기존 레시피의 10개 열과 대조하고 0 W 분기를 검증했다. `test_spectral_preset_matches_recipe_and_skips_zero_power`
5. [x] **HTTP 외부 분석 연동** — 선택한 Math에서 로컬 분석기를 호출하고 결과를 공통 변수로 제공한다. [설정과 검증](#외부-분석-노드와-ipc)

### 분광 응답도 프리셋 모의 실행

1. `lablive studio --sim`에서 **광 파장/f 의존 응답도 (Chromex + 2400 + 1936-R)** 를 불러온다. **수동 유지**는 끈다. **파장별 측정 (nm)** 그룹의 For 값목록은 기본 `400->800:20`이며 `500,600,700`처럼 정수 nm 목록도 가능하다.
2. 2400의 DC Bias Hold 첫 표본을 암전류로 사용한다. **자동 차광이나 차광 해제 확인 기능은 없다.** 현장에서는 차광 상태로 시작하고 암전류 판독 후 기본 5초 대기 중 수동으로 차광을 해제하는 절차를 별도 검증해야 한다. 모의 실행은 대기 시간을 단축한다.
3. 파장마다 Chromex 이동과 안정화 후 실제 파장 값을 1936-R의 `lambda_nm`에 적용해 W 단위로 한 번 읽는다. 2400의 `read_bias`는 설정을 바꾸지 않고 판독하며 출력이 꺼져 있으면 실행을 실패 처리한다.
4. 광파워가 양수이고 암전류·현재 측정 모두 Trip이 없을 때만 암전류 보정, 응답도와 EQE를 계산해 그래프와 Origin 버퍼에 보낸다. 0 W에서는 레시피가 NaN을 남기고 프리셋은 FAIL을 기록해 해당 행을 생략한다. 이는 계산 분기이며 Hold 출력 차단 기능은 아니다.
5. 고정 모의 입력에서 암전류 1 mA, 측정 전류 3 mA를 적용했다. 500 nm·20 mW는 0.1 A/W 및 24.80%, 600 nm·10 mW는 0.2 A/W 및 41.33%다. 일반 모의 실행의 표본은 이 비교용 입력과 다를 수 있다.

Studio 모의 검증에서 파장별 측정 그룹과 두 그래프·Origin 버퍼가 함께 이동하고 21점 실행이 완료됐다. `test_spectral_trip_skips_only_affected_sample`은 500 nm에서 Trip이 발생해도 600 nm의 정상 결과가 남는지 확인한다.

2400 단독 판독 시 드라이버가 소스 모드를 모르면 매번 `:SOUR:FUNC?`로 확인한다. 전압 소스는 전류 보호, 전류 소스는 전압 보호 상태를 조회한다. 모드가 불명확하거나 출력이 꺼져 있으면 표본을 발행하지 않고 실패한다. `test_read_bias_external_source_and_output_off`에서 모의 응답으로 확인했다.

### 동적 장비 파라미터 사용법

1. Studio `--sim`에서 **오프라인 · 예비 I-V → 분석 → Sweep**을 열고 예비 I–V와 Sweep에 Keithley 2400을 연결한다.
2. 전압 Sweep 속성의 **동적 설정 (JSON)** 에 아래 예시를 입력한 뒤 **장비 연결 설정 적용**을 누른다. 기존 고정 설정은 그대로 둔다. 예제의 `analysis.abs_V`는 예비 측정의 마지막 전압 절댓값이다. 실제 시료의 V*를 찾는 판정 알고리즘은 별도로 구성해야 한다.

```json
{
  "segments": {
    "start": "analysis.abs_V - 0.1",
    "stop": "analysis.abs_V + 0.1",
    "points": 5,
    "min": -1,
    "max": 6
  }
}
```

3. 미리보기에서 선행 분석과 수식을 확인한 뒤 실행한다. 모의 기준값 5 V에서 4.90, 4.95, 5.00, 5.05, 5.10 V를 얻었다. 예시의 허용 범위는 모의 검증용이다. 실제 시료 허용 범위는 별도로 정한다.
4. 실행 후 SQLite의 `params.execution_plan.param_bindings`에서 수식과 단위를, `summary.applied_params`에서 회차별 입력값·장비·모드·설정과 모드 시작 및 완료 여부를 확인한다. 기록된 설정은 모드에 전달한 값이다. 실제 측정값은 원본 표본에서 확인한다.

워크플로우 JSON에서는 장비 노드의 `config.param_bindings`에 위 객체를 넣는다. 설정을 비우면 고정값을 다시 사용한다. 연결이 끊기거나 분석이 실패하면 고정값으로 대체하지 않는다.

- 수치 파라미터에는 `{"voltage_v": "analysis.abs_V"}` 또는 `{"voltage_v": {"expr": "analysis.abs_V", "min": 0, "max": 1}}`처럼 쓴다. 선택한 모드에 있는 수치 파라미터만 지원한다. 장비·주소·채널은 실행 전에 고정한다. 동일한 파라미터를 For 변수와 동적 설정으로 동시에 지정할 수 없다.
- 장비 수식에는 `node_id.field`와 같은 단위의 덧셈·뺄셈을 사용한다. 상수는 대상 파라미터 단위다. 복합 계산은 선행 Math에 두고 **출력 단위 (JSON)** 에 `{"abs_V": "V"}`처럼 선언한다. 단위 자동 변환은 없다.
- `voltage_segment_sweep`의 동적 `segments`는 오름차순 한 구간이다. `points` 대신 `"step": 0.05`를 사용할 수 있다. 양 끝점을 모두 포함하는 양수 간격 또는 2~100,000개의 정수 점 수가 필요하다. 시작·끝·간격·점 수 모두 앞 단계의 수치 출력을 참조할 수 있다. 선택 항목 `min`과 `max`는 양 끝점을 포함하는 시료 범위다.
- 실행 전에는 누락·순환·역순·단위 불일치를 검사한다. 각 배치 시작 전에는 모든 동적 값을 다시 계산한다. 미수집·비정상 수치·부적합한 설정·안전 한도 초과 시 배치 전체를 차단한다. 실행 중 계산한 값이 드라이버 또는 로컬 경고 기준을 넘으면 사전 경고 승인과 관계없이 `DYNAMIC_LIMIT`으로 중단한다. 동적 설정을 사용하는 Hold는 실행 중 수동 파라미터 변경을 받지 않는다.
- 사전 검사에서는 동적으로 대체할 출력값의 기본값을 제외하고 독립적인 고정 한도를 검사한다. 배치 시작 직전에는 확정된 값으로 전압·전류·전력 등 해당 모드의 모든 안전 검사를 다시 수행한다. 일반 장비 노드에서 다른 모드를 적용하면 이전 모드의 고정 설정과 동적 바인딩이 초기화된다.
- Hioki의 `freq_Hz`는 후속 `freq_hz`에, 펄스 발생기의 `high_v`는 후속 `voltage_v`에 직접 연결할 수 있다. Hioki Spot의 주파수 범위는 42 Hz~5 MHz, `count` 범위는 1~100,000이다. 주파수가 1 MHz를 넘으면 기존 주파수별 신호 상한을 적용한다.

### 변수 참조와 반복 범위

While 조건과 Math 수식에서 `node_id.field`로 선언된 수치 출력을 읽는다. 예를 들어 `A__smu.meas_I_A`와 `B__smu.meas_I_A`는 서로 다른 값이다. ID와 필드는 수식 식별자여야 한다. 제한된 AST에서 한 단계 참조만 허용하고 Python 객체의 속성·메서드·첨자 접근은 차단한다. 기존 While의 단독 필드명은 해당 그룹 안에서 생산자가 하나일 때, 없으면 앞 단계에서 생산자가 하나일 때만 해석한다.

- 실행마다 `RunVariables`를 새로 만든다. `resolve(node_id, field)`로 값을 읽고 `evaluate`와 `calculate`로 조건식과 Math 블록을 평가한다. 미리보기와 SQLite의 `params.execution_plan.math`에서 수식·입력 노드·계산 시점을 확인한다.
- 그룹 진입 시와 매 반복 본문 시작 시 해당 그룹과 하위 그룹의 결과 및 이동평균을 비운다. 상위 그룹의 기준값은 남긴다. 건너뛴 자식의 이전 값은 사용할 수 없다. While은 방금 끝난 본문의 값으로 다음 반복 여부를 먼저 판단한다. 본문 결과를 쓰는 조건은 `iter_idx == 1 or calc.y < 1`처럼 첫 검사에서 아직 없는 값을 읽지 않도록 작성한다.
- 단일 생산자와 와이어로 연결한 Math는 기본적으로 표본마다 계산한다. [후처리 그룹](#스텝-원본과-후처리-그룹)에 배치하면 그룹 진입 시 계산한다. 실시간 Hold 폴링은 화면과 스트림을 갱신하며 선행 스텝의 확정값을 바꾸지 않는다. 배치가 끝나면 **마지막 표본**의 값과 오류 상태를 함께 확정한다. 중간 오류는 화면에 알리되 마지막 계산이 정상이면 후속 단계에 정상값을 전달한다. 마지막 계산이 실패하거나 입력이 누락되면 앞선 정상값을 폐기한다.
- Wait Until의 `value`, `stable_s`, `waited_s`는 그래프에 출력 목록이 없어도 참조할 수 있다. While에서 `iter_idx == 1 or wait.value > 2`, Math에서 `y = wait.waited_s - wait.stable_s`처럼 사용한다.
- `node_id.field` 참조, 여러 생산자의 와이어, 스텝 Math의 후속 계산 또는 `evaluation="step"`은 스텝 완료 후 계산한다. 병렬 배치가 모두 끝난 뒤 각 생산자의 마지막 행으로 의존 순서대로 한 번씩 계산한다. 기본 순번 1은 입력 완료 시점을 따른다. 그룹을 지정하면 그 그룹의 반복에 맞추며 순번 2 이상을 지정하면 해당 순번 전에 입력이 완료돼야 한다.
- 미수집은 `MISSING`, 계산 실패는 `ANALYSIS_FAILED`, 비정상 수치는 `NAN`과 `INFINITE`, 중단은 `CANCELLED`, 시간 초과는 `TIMEOUT`으로 구분한다. 실행 실패는 `summary.failure`, 취소는 `summary.cancellation`에서 확인한다. 출력 노드의 `depends_on`에 필수 Math ID를 지정한다.

### 모의 검증

- [x] Hioki Spot의 잘못된 신호 레벨·주파수·측정 횟수를 장비 명령 전에 차단한다. `test_spot_invalid_dynamic_values_never_start_driver`, `test_spot_fixed_limits_still_checked_before_open`
- [x] 로컬 한도를 낮춰 Keithley·Hioki·Agilent의 동적 값이 한도 이내일 때 실행되고 초과 시 차단되는지 확인했다. `test_dynamic_defaults_do_not_trip_lower_local_limits`
- [x] 내장 모드 출력 단위를 이용한 직접 참조와 Studio 모드 변경 후 바인딩 초기화를 확인했다. `test_instrument_output_units_without_explicit_port_specs`, `test_studio_mode_change_clears_old_dynamic_settings`

- [x] 스트리밍 중간 오류와 최종 표본의 정상·오류·누락을 구별한다. `test_stream_error_replaced_before_step_gate_and_while`, `test_stream_commit_replaces_values_errors_and_missing_descendants`
- [x] While과 Math에서 Wait Until의 암묵 출력을 읽는다. `test_wait_implicit_fields_in_qualified_math_and_while`
- [x] 취소와 변수 오류가 겹치면 취소 경로만 남긴다. 폴링 중 이동평균 초기화와 결과 저장을 직렬화하고 화면 콜백은 잠금을 푼 뒤 호출한다. `test_cancel_during_while_variable_error_has_no_failure`, `test_live_fanout_serializes_invalidation_and_unlocks_callbacks`

- [x] 암전류 1 mA를 루프 전에 한 번 읽고 파장마다 Monochromator → Power Meter → SMU → Math 순으로 모의 표본을 공급한다. `R = (smu.meas_I_A - dark.meas_I_A) / pm.power_W`, `pct = 100 * resp.R * 1239.841984 / mono.wavelength_nm`을 사용했다. 광전류 측정값 3 mA에서 500 nm·20 mW는 0.1 A/W와 약 24.80%, 600 nm·10 mW는 0.2 A/W와 약 41.33%다. `test_dark_baseline_and_wavelength_joins`는 계산 검증용이며 장비 설정 변경과 프리셋 통합은 위의 분광 응답도 프리셋에서 검증했다.
- [x] 동일 필드명을 쓰는 인스턴스 두 개를 배치하고 하나만 버전 교체한 뒤 저장·재개방한다. 각 While과 Math가 자기 인스턴스의 결과를 읽는다. `test_instances_while_copy_replace_roundtrip`
- [x] 중첩 반복·새 실행·자식 생략 시 이전 값 재사용을 차단한다. `test_nested_missing_sample_blocks_next_and_new_run`, `test_while_feedback_never_falls_back_after_skipped_child`
- [x] 병렬 합산과 실시간 스트림을 구분하고 누락·계산 오류·비정상 값·취소·시간 초과 시 후속 출력을 차단한다. `test_parallel_join_stream_and_final_record`, `test_stream_last_row_missing_blocks_entire_next_batch`, `test_invalid_values_block_output`, `test_cancel_and_timeout_discard_pending_results`
- [x] 순환·역순·필드 누락과 허용되지 않은 AST를 장비 연결 전에 차단한다. `test_preflight_reference_errors_before_open`, `test_while_qualified_reference_and_restricted_ast`

## 적응형 측정과 재현성

- [x] 실행 상태와 측정 판정을 분리했다. `test_branch_missing_skips_both`, `test_branch_preflight`, `test_branch_blocks_dynamic_sweep`
  - Studio에서 예비 측정과 분석을 먼저 실행한다. 후속 Sweep을 별도 그룹으로 옮겨 **실행 모드**를 `if`로 지정하고 **While / If 조건**에 `analysis.found > 0`처럼 앞선 노드의 출력 필드를 입력한다. V* 탐색 여부를 나타내는 `found`는 분석에서 직접 정의한다. 저장 시 If 조건은 기존 `while_expr` 필드를 사용한다.
  - 참이면 PASS로 If만 실행한다. 거짓이면 FAIL로 If를 건너뛰고 선택 사항인 `else`를 실행한다. Else는 같은 부모 아래 If 바로 다음 실행 순서에 둔다. Else 내부의 장비·레시피는 사전 검사에서 차단한다.
  - 참조 표본이 없을 때만 PENDING으로 두 그룹을 건너뛴다. 계산 오류는 실행 실패로 처리하고 판정에 오류 코드(`ANALYSIS_FAILED`, `NAN`, `INFINITE` 등)를 기록한다. SQLite의 `summary.branch_results`와 `summary.skipped_groups`에서 판정과 생략 그룹을 확인한다. `test_branch_errors_are_not_pending`, `test_branch_in_loops`
  - 건너뛴 그룹의 종료 시점에 배정된 상위 Math 중 생략된 입력에 의존하는 계산은 제외하고 독립적인 계산은 실행한다. `test_branch_skipped_exit_runs_independent_parent_math`
  - 분기 밖의 후속 그룹은 계속 실행되며 기존 Hold도 유지된다. 판정에 따라 차단할 출력은 모두 If 안에 둔다.
- [x] V*와 폭 ΔV로 계산한 양 끝점, 간격, 포인트 수를 명령 전 검증했다. 단위 불일치·NaN·무한대·역전 범위·장비 또는 시료 한도 초과 시 후속 Sweep 및 같은 배치의 병렬 장비가 시작되지 않는다. `test_invalid_design_before_open`, `test_invalid_results_block_entire_output_batch`, `test_runtime_step_and_local_limits`, `test_adaptive_sweep_per_iteration_and_sqlite`
- [x] 회차별로 전체 그래프, 그룹·드라이버 버전, 장비 매핑, 원본 참조, 분석값과 적용 설정을 저장했다. 라이브러리 갱신 후 조회, 중간 실패와 플러그인 없는 복사를 검증했다. `tests/test_workflow_snapshot.py`, `test_process_parity_and_unavailable`
- [x] 원본 저장 후 후처리 그룹 실행, 분석 실패 뒤 원본 재조회, Hold 감시·통신 오류·사용자 중단·ESTOP과 후속 출력 대기를 모의 검증했다. `tests/test_http_analysis.py`의 `test_postprocess_*` 7건
- [x] 읽기 전용 타임라인에서 노드별 대기·실행·종료 시각, 버스 점유, 판정, 중단 원인을 확인했다. `tests/test_timeline.py`, `test_fresh_polls_and_group_remap`
- [x] 기존 동작을 `tests/test_flow_contract.py`로 고정한 뒤 그래프 정의·검증·실행·기록을 분리했다. 내장 그래프 8개의 JSON, 구조 해시, 포트 오류, 일반·하이브리드 미리보기 결과를 분리 전후에 대조했다.

### 워크플로우 코드 구성

기존 호출자는 `lablive.core.flow`에서 공개 이름을 그대로 가져온다. 구현을 수정할 때는 아래 담당 모듈에서 시작한다. 내부 모듈은 서로 필요한 정의를 직접 가져온다.

| 모듈 (`lablive/core/`) | 담당 범위 |
| --- | --- |
| `flow_graph.py` | 노드·그룹·포트·배선, 그래프 편집, 구조 해시와 JSON 입출력 |
| `flow_validation.py` | 포트·의존성 검사, 미리보기 이후 계획 변경 차단 |
| `flow_plan.py` | 그룹과 병렬 배치 순서, 실행 계획 스냅샷, 미리보기와 버스 경고 |
| `flow_presets.py` | 내장 그래프 생성과 사용자 프리셋 관리 |
| `flow_engine.py` | 표본 전달, Math·HTTP 결과 반영, Plot·Sink와 내보내기 |
| `flow_executor.py` | 장비 소유권, 반복·분기, 배치 실행, Hold 감시, 취소와 안전 종료 |
| `flow_record.py` | 회차 생성, 시도별 파라미터, 원본과 분석 기록, 실패 경로, 종료 후 타임라인 저장 |

`FlowGraph`의 검사와 계획 메서드는 검증·계획 모듈에 위임한다. 미리보기와 실행 모두 같은 `compile_plan`을 거친다. 장비 매핑과 안전 검사는 `binding.py`, 수식 실행 경계는 `references.py`에서 확인한다. 실행기는 장비 종료를 마친 뒤 `WorkflowRecord.finish`를 호출한다. 저장 오류가 원래 실패 원인을 덮지 않는지 `tests/test_partial_runs.py`와 `tests/test_workflow_snapshot.py`에서 검증한다.

### 읽기 전용 실행 타임라인

회차 종료 이벤트가 누락되면 남은 구간과 마지막 기록까지의 경과 시간을 표시하고 **회차 종료 기록 누락**을 알린다. 마지막 작업의 성공 여부로 회차 결과를 추정하지 않는다. JSON이나 필수 구간 정보가 손상된 경우 화면을 비우고 오류를 표시한다. `test_studio_missing_run_event_and_corrupt_json`

Studio에서 실행을 마친 뒤 **실행 로그 → 실행 타임라인**을 누르고 회차를 선택한다. 기본 **실행 개요**에서 측정·제어·레시피와 그룹, 스텝 분석, 판정, 종료 결과를 확인한다. **전체 구간**이나 **버스**, **Hold 감시**, **표본 수식**을 선택하면 개요에서 생략한 세부 작업이 표시된다. 노드 ID, 그룹 ID, 버스나 장비로 검색할 수 있다. 행을 선택하면 구간 길이와 조건식, 반복 변수, 중단 사유 등 해당 작업의 상세 정보가 나온다.

- 모든 시각은 회차 준비 시점을 기준으로 단조 시계로 측정한다. 구간 길이는 ms, 상세 시각은 µs로 표시한다. 노드의 노란 구간은 해당 배치의 선행 조건·동적 설정 검사 시작부터 작업 시작까지, 파란 구간은 노드 실행부터 저장과 반환까지다. 실패와 중단은 빨간색이다. 같은 노드의 반복은 회차 안의 순번으로 구분한다.
- 버스 행의 대기는 큐 등록부터 워커가 작업을 시작할 때까지다. 점유 구간은 버스 워커에서 작업 함수를 실행한 시간이다. 실제 케이블의 전송 시간과 장비 내부 처리 시간은 별도로 측정하지 않는다. 워커 실행 전 취소된 명령은 점유 구간이 없다. 장비 식별과 종료처럼 소속 노드가 없는 작업도 표시한다.
- 판정에서 If의 PASS·FAIL·PENDING, Else가 참조한 판정, While 반복 여부, Wait Until 결과를 확인한다. 분기 실행 여부는 그룹 행에서 확인한다. 회차 종료 행에 실패·취소 코드와 장비별 종료 확인 결과를 표시한다.
- 정상 종료·오류·중단 처리가 끝나면 SQLite의 `workflow_timeline`에 별도 저장한다. 버스 작업, Hold 폴링, 스트림 계산 중 성공한 상세 기록은 합쳐서 최근 20,000건을 유지한다. 초과 건수는 화면과 JSON의 `dropped`로 알린다. 강제 종료, 기록 저장 실패 또는 기능 도입 전 회차는 타임라인이 없을 수 있다. 이전 기록에서 시각을 추정하지 않는다.
- 같은 데이터 폴더에서 `lablive runs timeline <회차ID>`로 JSON을 조회한다. `origin`은 시간대가 포함된 기준 시각이며 `queued_us`, `start_us`, `end_us`는 기준 시각부터 경과한 마이크로초다. `owner`는 작업을 제출한 종류·노드 ID·순번이다.

### 버스별 시각과 폴링 부하 비교

버스 행의 `key`는 물리 버스다. 예를 들어 GPIB0의 서로 다른 장비 주소가 같은 워커를 공유한다. 각 행의 상세 정보에서 다음 시각을 확인한다.

| 필드 | 소프트웨어 측정 지점 |
| --- | --- |
| `scheduled_us` | 호출자가 버스 작업을 제출하기 시작한 시각 |
| `queued_us` | 차단 여부를 검사한 뒤 우선순위 큐에 넣기 직전 |
| `sent_us` | 워커가 전송 또는 판독 함수를 호출하기 직전 |
| `response_us` | 함수가 정상 반환한 직후. 예외가 발생하면 생략 |
| `processed_us` | 호출자가 워커의 완료 신호를 받아 결과 또는 오류를 확인할 수 있는 시각. 호출자가 먼저 타임아웃되면 생략 |

워커 안에서 직접 실행하는 중첩 호출은 바깥 작업에 포함한다. Hold 감시 행에서는 `scheduled_us`가 해당 감시 주기의 예정 시각이다. `sample_us`는 모드가 첫 표본을 전달한 시각이고 `end_us`는 저장과 전달을 포함해 폴링이 끝난 시각이다. 여러 버스 명령으로 한 표본을 만들 수 있다. 버스 행의 `owner`로 폴링 노드와 회차 내 순번을 대조한다.

```powershell
lablive --home .\sim-data poll-benchmark --sim --period-ms 100 --slots 1000
lablive --home .\sim-data runs polling -2
lablive --home .\sim-data runs polling latest
```

명령은 내장 모의 장비만 사용한다. GPIB0의 23번과 24번 SMU, 독립 온도 제어기 순으로 Hold를 등록하고 두 전압의 평균을 구한다. 후처리 결과를 받은 스레드가 첫 회차에는 대기하고 다음 회차에는 1,024개 값의 RMS를 반복 계산한다. 두 회차의 감시 시간과 표본 저장 방식은 같다. `--period-ms` 기본값은 50 ms, `--slots` 기본값은 120이다. 같은 폴더에 다른 회차가 추가되면 출력된 회차 ID로 조회한다.

- 센서별로 성공한 폴링의 첫 표본 시각 사이 간격을 구한다. 정렬한 간격 N개에서 작은 값부터 ⌈0.99 × N⌉번째가 P99다. 표본이 두 개 미만이면 P99와 최댓값은 `null`이다.
- 첫 예정 시각은 후처리 구간 시작 후 한 주기다. 예정 시각을 중심으로 앞뒤 반 주기(시작 포함, 끝 제외) 안에 표본이 없으면 `missed`에 1을 더한다. 한 구간의 여러 표본으로 다른 구간의 누락을 상쇄하지 않는다. 첫 구간과 마지막 구간도 포함한다. 이 지표에는 폴링 순회와 저장에 쓰인 시간도 영향을 준다.
- 버스별 `p99_ms`는 감시 명령의 제출 준비(`admission`), 큐 등록부터 호출까지(`queue`), 함수 실행(`call`), 반환부터 호출자 수신까지(`delivery`)에 걸린 시간을 각각 집계한다. 타임라인이 잘렸거나 비교 구간이 없으면 조회를 거부한다.

#### 2026-12-31 모의 비교 결과

Windows에서 위 명령으로 부하 끔·켬을 한 회차씩 실행했다. 회차마다 100 ms 주기 1,000구간을 비교했다. 두 회차 모두 모의 장비 3대가 `verified_off`였고 생략된 타임라인 이벤트는 0건이었다.

| 센서 | 부하 | 표본 수 | 간격 P99 (ms) | 최댓값 (ms) | 누락 구간 |
| --- | --- | ---: | ---: | ---: | ---: |
| GPIB0 · bias1 | 끔 | 553 | 200.105 | 209.344 | 447 |
| GPIB0 · bias1 | 켬 | 74 | 1,775.175 | 1,775.175 | 926 |
| GPIB0 · bias2 | 끔 | 553 | 201.255 | 205.892 | 447 |
| GPIB0 · bias2 | 켬 | 74 | 1,685.244 | 1,685.244 | 926 |
| SIM-TEMP · stage | 끔 | 553 | 200.459 | 204.948 | 447 |
| SIM-TEMP · stage | 켬 | 74 | 1,716.570 | 1,716.570 | 926 |

부하를 켰을 때 센서마다 간격이 73개여서 P99가 최댓값과 같다. 큐 등록부터 작업 호출까지의 P99는 GPIB0에서 0.257 → 41.592 ms, SIM-TEMP에서 0.331 → 39.604 ms로 늘었다. 표본 수신 후 폴링 종료까지(`end_us - sample_us`)의 센서별 평균은 7.9~42.0 ms에서 321.7~342.7 ms로 늘었다. 이 구간에는 SQLite 저장과 표본 전달이 포함된다.

후처리 감시 스레드는 세 센서를 차례로 읽고 마지막 폴링을 마친 뒤 다시 한 주기를 기다린다. 따라서 설정한 주기와 실제 표본 간격이 다르다. 누락 수치는 예정 구간 중 표본이 비어 있는 횟수다. 이 결과만으로 통신 손실이나 개별 저장 작업의 기여도를 확정할 수 없다. 실제 하드웨어 응답과 실험용 분석 부하는 별도 검증이 필요하다.

### 스텝 원본과 후처리 그룹

1. Studio에서 측정 그룹 다음 순번에 새 그룹을 만들고, 측정 노드에서 Math 입력 포트로 연결한다. 입력이 있는 Math가 속한 그룹에 장비·제어·레시피 노드와 활성 하위 그룹이 없으면 미리보기에 **후처리 그룹**으로 표시된다. Plot과 Sink는 함께 둘 수 있다. 별도 모드 선택은 필요 없다.
2. 미리보기에서 측정 → 후처리 → 후속 출력 순서를 확인한다. 후처리 그룹은 단일 와이어도 매 반복 진입 시 한 번 계산한다. 기존 파일에도 적용된다. 표본마다 계산하려면 Math를 생산자와 같은 측정 그룹에 두고 단일 와이어를 사용한다. 로컬 수식은 마지막 확정 표본을 사용하고 HTTP는 이번 측정의 지정 열 전체를 보낸다. 분석값이 필수인 후속 노드에 `depends_on`을 지정한다.
3. 측정 배치의 모든 작업이 끝나야 후처리를 시작한다. 장비가 행을 반환하면 기존 결과 표를 사용한다. 표본만 내보낸 장비·제어 노드는 SQLite에 원본 표 `raw_<노드ID>`를 확정하고 반복 시 `_2`, `_3`을 붙인다. 원본 저장 실패 시 후처리와 후속 출력을 차단한다. 분석 실패·중단 후에도 `summary.node_runs[].series_id`로 같은 회차의 표를 찾을 수 있다. 레시피는 기존 표·파형과 표본 체크포인트를 사용한다.
4. 스텝 계산 중 폴링을 지원하는 활성 Hold를 기존 감시 스레드에서 읽는다. 후처리 감시의 첫 판독은 계산 진입 후 한 주기(기본 0.2초)가 지나면 시작한다. 직전 배치의 버스 해제 신호가 이 판독을 앞당기지 않는다. 후처리 입력인 Hold의 실시간 표본은 `live:<노드ID>` 스트림으로 분리한다. 진행 중인 폴링이 끝난 뒤 후속 배치를 시작한다. `test_postprocess_bus_release_does_not_trigger_early_hold_read`, `test_postprocess_hold_poll_and_estop`
5. 중단 요청은 로컬 수식 문장 사이와 결과 반영 전에 확인한다. HTTP 대기 중에는 응답을 기다리지 않고 요청을 취소하며 늦은 결과를 폐기한다. Hold 폴링 오류가 먼저 발생하면 해당 장비 노드의 실패로 남긴다. 실장비의 폴링 간격, 통신 단절과 실제 출력 종료는 현장 검증 대상이다.

### 실행 스냅샷 조회

`lablive runs show <회차ID>`는 해당 데이터 폴더의 SQLite만 읽는다. 현재 사용자 드라이버, 레시피, 그룹 라이브러리를 불러오지 않는다. 모의 실행은 같은 `--home`을 지정한다. 기본 모의 폴더를 사용했다면 그 폴더를 직접 지정한다.

- `params.workflow_snapshot.graph`는 실행 시작 시 복사한 전체 워크플로우다. 그룹의 라이브러리 이름과 버전, 수식, 창 크기, HTTP 설정, 분기, 배선과 배치를 포함한다. `params.execution_plan`에서 실행 순서와 참조를 확인한다.
- `params.bindings`와 `params.device_roles`는 노드와 장비를 연결한다. `instruments`에는 실제 주소, 물리 식별자, 해당 드라이버의 한도와 레지스트리 로드 시점의 YAML·Python 훅 SHA-256을 남긴다. 선언된 버전이 없는 내장 드라이버는 LabLive 버전을 사용한다. 사용자 드라이버의 미지정 버전은 빈 문자열이다.
- `summary.node_runs`에서 노드 ID와 1부터 시작하는 시도 번호로 기본값·반복·동적 설정을 반영해 모드나 레시피에 전달한 파라미터와 성공 여부를 찾는다. 장비의 실제 출력 확인은 별도 검증 대상이다. 동적 입력은 `applied_params`, 성공한 실시간 변경은 `live_updates`에 남는다.
- `analysis_results`는 실행 중 확정한 단계별 Math·HTTP 결과와 스트림 수식의 표본별 계산값이다. 화면 갱신용 백그라운드 폴링 계산은 제외한다. `inputs`의 `attempt`·`sample`은 해당 노드 실행과 입력 표본 순서이고 `analysis_seq`는 선행 계산 번호다. HTTP 전체 표본 수와 응답은 `summary.http_analysis`에 남는다. 분석값은 128건씩 기록하고 종료 시 나머지를 저장하므로 프로세스 강제 종료 시 미저장분이 있을 수 있다.
- 분석값 중간 저장이 실패하면 경고를 남기고 측정과 원본 기록을 계속한다. 메모리 사용량을 제한하기 위해 가장 최근에 실패한 128건 한 묶음만 종료 시 한 번 재시도한다. 재시도 결과와 관계없이 마지막 128건 미만의 분석값도 별도로 저장한다. 원본 저장 자체의 오류는 기존처럼 측정 실패로 처리한다.
- `summary.analysis_count`는 계산 건수다. 종료 시 SQLite에 남은 건수와 다르면 `summary.analysis_saved`가 거짓이다. 측정이 완료돼도 분석 결과에 누락이 있을 수 있으므로 이 값도 확인한다. `test_midrun_analysis_failure_preserves_acquisition_and_tail`에서 일시적 오류와 재시도 실패를 검증했다.
- `summary.raw_data`는 같은 회차의 표·파형 ID와 미완료 스트림을 가리킨다. 노드의 `series_id` 또는 레시피의 `data_refs`로 대응시킨다. 표로 반환하지 않은 측정값은 정상 종료 시 `raw_<stream>`, 실패·중단 시 `partial_<stream>`으로 조회한다. 장비의 `first_sample`과 `last_sample`은 저장 스트림 안의 1부터 시작하는 표본 번호다.

`--workflow-out copy.json`을 붙이면 당시 그래프만 새 파일에 복사한다. 기존 파일은 덮어쓰지 않는다. 스냅샷 도입 전 회차도 조회할 수 있으나 누락된 그래프는 복원하지 않는다. 복사본에는 플러그인 코드나 원본 측정 데이터가 포함되지 않는다. 재실행 전 현재 장비와 한도를 다시 검사한다.

## 외부 분석 노드와 IPC

- [x] 같은 모의 예비 I–V 표본으로 내부 Math, Python 함수, 별도 프로세스의 HTTP 분석기를 비교했다. 전압 절댓값, 두 판정 경로, 실제 적용한 Sweep 설정이 일치했다. `test_process_parity_and_unavailable`
- [x] 선택한 Math만 루프백 HTTP로 호출한다. 포트 변경, 불완전한 표본, 응답 규격 위반, 시료 한도 초과를 차단했다. `test_contract_preflight`, `test_http_preview_change_before_open`, `test_missing_earlier_field_does_not_send_partial_series`, `test_invalid_response_replay_and_limits`
- [x] 서버 미실행, 요청 도중 프로세스 강제 종료, 시간 초과, 이전 응답 재사용, ESTOP 뒤 늦은 응답에서 후속 Sweep 호출은 0건이었다. 응답을 보류한 상태에서 ESTOP과 실행 중단이 완료됐다. `test_killed_during_request`, `test_replay_within_run_and_fresh_samples`, `test_timeout_and_estop_discard_late_result`

### Studio 모의 실행

저장된 `http_analysis` 설정의 형식이나 범위가 잘못되면 속성 패널에 오류가 표시된다. **HTTP 기본값으로 다시 설정** 또는 **내부 수식 사용**을 선택하고 **수식 적용**을 눌러야 원본이 변경된다. 복구 전에는 실행 검사가 잘못된 설정을 차단한다. `test_studio_invalid_http_requires_explicit_repair`

1. 저장소 루트의 별도 터미널에서 `.\.venv\Scripts\python.exe -B extras\iv_analyzer.py`를 실행한다. 기본 포트는 8765이고 종료는 Ctrl+C다. 신뢰하는 로컬 분석기만 사용한다. 루프백은 서버 신원을 인증하지 않는다.
2. `lablive studio --sim`에서 **오프라인 · 예비 I-V → 분석 → Sweep**을 열고 두 장비 역할에 Keithley 2400을 지정한다. 예비 측정과 분석은 기존 그룹에 둔다.
3. 분석 Math의 수식을 아래 두 줄로 바꾸고 출력 단위에 `{"abs_V":"V"}`를 입력한다. **로컬 HTTP 분석 사용**을 체크하고 **수식 적용**을 누른다. 체크하면 수식에서 입력 열과 출력 이름을 추출하며 실제 계산은 외부 프로그램이 수행한다. 실패 시 내부 수식으로 재시도하지 않는다.

```python
abs_V = abs(meas_V)
found = abs(iv.meas_I_A) >= 0.0005
```

4. 전압 Sweep을 실행 순서 2의 별도 If 그룹에 넣고 조건을 `analysis.found == 1`로 설정한다. 선행 분석 지정만으로는 거짓 판정에서 Sweep을 차단하지 않는다. 동적 설정 예시는 `{"segments":{"start":"analysis.abs_V - 0.1","stop":"analysis.abs_V + 0.1","points":5,"min":-1,"max":1}}`이다.
5. 예제의 V* 후보는 마지막 전압 절댓값이고 판정은 마지막 전류 절댓값이 0.5 mA 이상인지 확인한다. 실제 시료의 V* 탐색 방법은 실험자가 정의해야 한다. Studio 모의 기본 입력은 FAIL로 Sweep을 생략했다. 고정 모의 표본 4개(0.5 V, 1 mA)는 PASS로 0.4~0.6 V 5점 Sweep을 완료했다.

### HTTP v1 계약

- Math 설정은 `"http_analysis":{"port":8765,"timeout_s":3}`이다. 이 키가 없으면 기존 내부 계산을 사용한다. 포트는 1~65535, 응답 제한은 0.05~60초다. 주소는 `POST http://127.0.0.1:<port>/v1/analyze`로 고정하며 프록시·리디렉션을 사용하지 않는다.
- 장비 한 대의 현재 회차에서 명시한 수치 열만 순서대로 전송한다. 개별 포트 연결과 `node_id.field` 참조를 사용한다. 전체 record, 실시간 Hold 폴링, 이전 회차, 장비 주소와 명령은 포함하지 않는다. 이동평균은 1이다. 요청 상한은 100,000개 표본과 8 MiB다.
- 요청은 JSON 객체이며 `api_version`(정수 1), `run_id`, `request_id`, `inputs`, `outputs`, `samples`를 담는다. 입출력은 필드명별 `{"dtype":"number","unit":"V","required":true}` 형식이다. 모든 필드는 필수이고 무단위는 빈 문자열이다. 출력은 명시한 bool도 허용한다. 표본은 입력 열을 키로 한 객체의 배열이다.
- 서버는 HTTP 200과 `application/json`으로 64 KiB 이내의 응답을 보낸다. 요청의 버전·실행 ID·요청 ID·출력 규격을 그대로 돌려주고 `values`에 출력값만 넣는다. 예제는 `{"abs_V":0.5,"found":1.0}`을 사용한다. 중복 키, 비유한 값, 자료형·단위·필드 불일치를 거부한다. [예제 서버](../extras/iv_analyzer.py)를 참조한다.
- SQLite의 `params.execution_plan.math`에서 계약을, `summary.http_analysis`에서 요청별 표본 수·결과·오류를 확인한다. 중단 시 로컬 대기를 끝내고 늦은 응답을 폐기한다. 외부 프로세스 자체의 계산 종료는 보장하지 않는다.
