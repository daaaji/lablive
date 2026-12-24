# Changelog

## 0.9.0b8 — 2026-12-22
- **동일 드라이버 복수 장비 지원 (예: Keithley 2400 2대 @ `GPIB0::23` / `GPIB0::24`)**:
  - `lablive/cli/platform.py`: `bench scan --save`에서 같은 역할이 여러 대 감지되면 `smu`, `smu2`, ... 로 모두 저장 (및 `impedance_analyzer` → `lcr` 추가)
  - `lablive/core/flow.py`: `node_device_key()`(`driver@address` / `driver`) 도입, `FlowGraph.structure_hash()`/`describe_plan()` 및 `WorkflowExecutor`의 바인딩·토글·일시정지·알림을 주소별 `dev_key` 단위로 분리 (같은 종류 2대를 독립 장비로 동시 제어)
  - `lablive/core/studio.py`: 장비 노드 인스펙터에 `장치 주소` 드롭다운 + `[스캔]` 버튼 추가, 노드 카드/상단 토글에 축약 주소(`[GPIB0::23]`, `[GPIB0::24]`) 표시 및 주소별 독립 출력 토글 버튼 생성
  - `tests/test_studio_and_lcr.py`: `test_dual_keithley2400_independent_addresses_and_toggles` 추가 (총 33개 테스트 통과)
- **Studio 플롯 독립 갱신 및 누적 데이터 보존**:
  - `lablive/core/studio.py`: `PlotDisplayWidget`이 수신 원본 레코드(`_records`)를 보관하고 `apply_config()` 시 새 축/스케일로 즉시 재투영하도록 개선; `_rebuild_plot_widgets()`가 동일 `node.id`+`mode` 위젯을 재사용(모드 변경 시에도 레코드 승계)해 `플롯 적용`·노드 편집 시 다른 플롯 데이터가 초기화되지 않도록 수정 (`load_graph()`에서는 `_clear_all_plot_widgets()`로 초기화)
  - `tests/test_studio_and_lcr.py`: `test_studio_plot_apply_independent_and_preserves_history` 추가 (총 32개 테스트 통과)
- **Keithley 2400 토글 OFF→ON 레벨 복원 버그 수정 & Studio 세션 로그 파일 자동 저장**:
  - `lablive/core/flow.py`: `set_device_output()` 전환 중 해당 장비 폴링 일시정지(`_paused_drivers`)로 `:READ?` 경합 제거; `keithley2400` 토글 ON 시 `safe_off()`로 0이 된 `set_I_A`/`set_V`를 먼저 복원한 뒤 `:OUTP ON` 수행
  - `lablive/core/studio.py`: `<home>/logs/studio_YYYYMMDD_HHMMSS.log` 자동 기록 추가 (`_append_log()`)
  - `tests/test_studio_and_lcr.py`: `cc_hold`/`dc_bias_hold` 토글 OFF→ON 설정값 복원 및 `studio_*.log` 생성 검증 강화 (총 31개 테스트 통과)
- **Studio 하이브리드 상시/시퀀스 실행 · 3단 시간축 · 중첩 조건문 그룹 · 실행 계획 미리보기**:
  - `lablive/core/flow.py`:
    - `eval_math_expr()` 안전 비교(`<`, `<=`, `>`, `>=`, `==`, `!=`) 및 논리(`and`, `or`, `not`) 연산 지원
    - 3단 시간축 불변식: `elapsed_s`(전체 시작 0s 고정), `joined_at_s`(노드 합류 시각), `node_elapsed_s`(`elapsed_s - joined_at_s`), `step_elapsed_s` 자동 주입 및 전달
    - `FlowGroup` 확장: 중첩 그룹(`parent_group_id`), 루프 모드 3종(`repeat`, `while`+`max_iters`, `for`+`for_var`/`for_values`), `child_groups()`, `group_descendants()`
    - `FlowGraph.structure_hash()`(배치 좌표 제외 토폴로지 해시) & `describe_plan()`(계층 계획 + 동일 장비/공유 GPIB 버스 충돌 경고)
    - `WorkflowExecutor`: `hybrid_live=True`(자유 상시 노드 백그라운드 유지 + 중첩 그룹 유한 시퀀스 + 동일 장비/공유 `GPIB0` 스윕 중 자유 폴링 자동 일시정지 방어선) 및 `update_node_params()`(실행 중 `SafetyGate` 재검증 후 파라미터 즉시 반영)
  - `lablive/core/studio.py`: `PlanPreviewDialog`(계층 계획·충돌 경고·순서 즉시 조정·"노드 구성 변경 전까지 다시 보지 않기"), 중첩 그룹/루프 모드 인스펙터, 실행 중 노드 파라미터 실시간 적용 연동
  - `tests/test_studio_and_lcr.py`: 3단 시간축, 중첩 `For`/`Repeat`·`While`, `structure_hash`/`describe_plan`, `hybrid_live` + 실시간 파라미터 변경, `PlanPreviewDialog` 스모크 테스트 추가 (총 31개 테스트 통과)
- **Newport 1936-R 전체 설정(광파워 `W`/파장/레인지/필터 · 접이식 고급 설정) & 전 장비 수동 유지(Hold) 폴링 일반화**:
  - `lablive/drivers/newport1936.py` & `core/bus.py`: `UNIT_CODES`(`A`/`V`/`W`/`W/cm2`/`J`/`J/cm2`/`dBm`), `configure()`(`FILTer`→`ANALOGFILTER`→`DIGITALFILTER` 안전 순서 준수), `read_value()` 추가 및 시뮬레이터 단위별 `PM:P?` 응답 지원
  - `lablive/core/modes.py`: `ModeParam.advanced`, `InstrumentMode.poll_once()` 도입; `Newport1936` `continuous_read` 확장(기본: `units`/`lambda_nm`, 고급: `meas_mode`/`range_mode`/`range_idx`/`filter_mode`/`analog_filter`/`digital_filter`/`restore_state`) 및 `live_monitor`(Hold), `Hioki3532` `spot_monitor_hold`(Hold), `DSO6104A` `scope_monitor_hold`(Hold) 추가
  - `lablive/core/flow.py`: `WorkflowExecutor`의 `keep_alive_poll_s` 루프를 특정 장비 하드코딩에서 `mode.poll_once()` 범용 호출로 전환
  - `lablive/core/studio.py`: 인스펙터 스크롤 영역 적용 및 `▶ 고급 설정 (N개)` 접기/펼치기 섹션 추가
  - `tests/test_studio_and_lcr.py`: 1936-R 광파워(`W`)/전류(`A`)/파장/고급 필터, 1936-R·3532-50 범용 `keep_alive_poll_s`, 접이식 고급 설정 UI 테스트 추가 (총 30개 테스트 통과)
- **Studio 장비 출력 ON/OFF 토글 스위치 · 수동 유지 폴링 · 2400 전력 기본 상한 상향**:
  - `lablive/drivers/keithley2400.yaml`: `power_W` 기본 상한을 `warn: 1.5 / hard: 5.0` → `warn: 21.0 / hard: 22.0`으로 상향 (실장비 정격 기준, 기존 `limits.json`은 `lablive limits set`으로 별도 갱신)
  - `lablive/core/flow.py`: `OUTPUT_CAPABLE_DRIVERS`, `WorkflowExecutor.set_device_output()`, `output_callback`, `keep_alive_poll_s` 추가 (Hold 노드 실행 후 중단 전까지 실시간 모니터링 및 수동 출력 ON/OFF 토글 지원)
  - `lablive/core/studio.py`: 상단 툴바·인스펙터 동기화 출력 토글 스위치(`keithley2400`, `agilent81110a`), `수동 유지` 체크박스, 경고 기준 초과 시 숙지 확인 팝업(`QMessageBox`) 및 우클릭/중간 버튼 드래그 패닝 추가
  - `tests/test_studio_and_lcr.py`: `power_W` 기본 상한, `keep_alive_poll_s` + 실시간 ON/OFF 토글, 토글 UI·패닝 스모크 테스트 추가 (총 28개 테스트 통과)
- **Studio 경과 시간(`elapsed_s`, `step_elapsed_s`) 자동 주입 및 연결 포트 기준 축 필터링**:
  - `lablive/core/flow.py`: `FlowGraph.incoming()`, `available_input_keys()` 추가(스칼라 포트는 연결된 포트만, `record`는 상류 출력·Math 출력 포함 + `elapsed_s`/`step_elapsed_s`), `FlowEngine.start_run_clock()`/`mark_node_start()` 및 목적지별 그룹 팬아웃(스칼라 포트 연결 시 해당 키 + 경과 시간만 전달, 다중 스칼라 연결은 단일 레코드로 병합), `WorkflowExecutor` 연동
  - `lablive/core/studio.py`: 플롯 노드 인스펙터 `X축`/`Y축` 드롭다운을 실제 연결된 입력 키(+ `elapsed_s`, `step_elapsed_s`)로 필터링, 스칼라 포트 연결 시 `x_key=elapsed_s`/`y_key=<연결포트>` 자동 지정, 연결 해제 시 인스펙터 즉시 갱신
  - `tests/test_studio_and_lcr.py`: 경과 시간 리셋, 스칼라/다중/Math 포트 필터링, `StudioWindow.connect_ports` 축 자동 지정·필터링 테스트 추가 (총 27개 테스트 통과)
- **Hioki 3532-50 C-f 스윕 옵션 확장 (`step_hz`, `freq_segments`, `level_mode`, `dc_bias_v`)**:
  - `lablive/core/modes.py`: `_SEG_STEP_RE` 과학적 표기법(`1e3->5e3:2e3` 등) 지원, `build_freq_sweep()`(구간별 step → 선형 `step_hz` → `points`/`log_scale` 우선순위 + 42 Hz~5 MHz 검증), `validate_3532_level()`(9518-01 매뉴얼 p.70–72 기준 `V`/`CV`/`CC` 대역별 상한 검증) 추가 및 `Hioki3532CfSweepMode` 반영
  - `lablive/recipes/cf_sweep.py`: `step_hz`, `freq_segments`, `level_mode`(`V`/`CV`/`CC`), `level_i` 추가 및 선택적 고정 DC 바이어스(`optional_roles={"smu": "source_meter"}`, `dc_bias_v`, `dc_ilim_a`, `dc_settle_s`, 완료/오류 시 `smu.safe_off()`, 결과/스트림 `dc_bias_V` 포함)
  - `lablive/core/flow.py`: `default_cf_flow()`, `preset_bias_cf_flow()` 기본 파라미터에 신규 옵션 노출
  - `tests/test_studio_and_lcr.py`: `build_freq_sweep`, >1 MHz `CV`/`CC` 상한 거부, `cf_sweep` `step_hz`+`CV`+`dc_bias_v`, `freq_segments`+`CC` 시뮬레이터 테스트 추가 (총 25개 테스트 통과)
- **Studio 개편: ComfyUI 스타일 장비 중심 노드 · 접이식 라이브러리 · 그룹 순서/Hold 모드**:
  - `lablive/config.py`: `modes_dir()`, `presets_dir()` 추가
  - `lablive/core/modes.py`: 장비별 동작 모드 레지스트리(`keithley2400` `dc_bias_hold`/`cc_hold`/`voltage_segment_sweep`/`iv_sweep`/`status_check`, `hioki3532` `cf_sweep`/`spot_measure`/`lcr_check`, `newport1936`, `agilent81110a`, `agilent_dso6104a`, `control` `wait_delay`), `parse_voltage_segments()`, `<home>/modes/*.yaml`·`*.py` 커스텀 모드 확장
  - `lablive/core/flow.py`: `FlowGroup`(순서·반복·대기·Mute), `FlowNode.step_order`/`group_id`, `FlowGraph.execution_plan()`, `PresetLibrary`(내장 4종 + 사용자 `<home>/presets/*.json`), `WorkflowExecutor`(Hold 출력 유지 + 같은 `step_order` 병렬 + 일괄 `safe_off()`)
  - `lablive/core/studio.py`: 흰 배경·검정 테두리 인라인 노드 카드(모드·핵심 파라미터·실시간 상태 배지), `GroupItem` 드래그 이동, 왼쪽 접이식 라이브러리 패널(`[프리셋]` / `[모드·노드]` 탭 + 커스텀 모드 추가 다이얼로그 + 구조화 인스펙터)
  - `tests/test_studio_and_lcr.py`: 세그먼트 파싱, 커스텀 YAML 모드, 프리셋 저장/로드, `2400 DC Bias (Hold) → Wait → 3532-50 C-f` 그룹 실행, `Voltage Segment Sweep`, 접이식 라이브러리 스모크 테스트 추가 (총 22개 테스트 통과)
- **범용 계측 플랫폼 3단계 프로토타입(Hioki 3532-50 GPIB + 노드형 `lablive studio`) 추가**:
  - `pyproject.toml`: 선택 의존성 그룹 `studio = ["PySide6-Essentials>=6.7", "pyqtgraph>=0.13"]` 추가
  - `lablive/core/driver.py` & `lablive/core/recipe.py`: `impedance_analyzer` 역할, `DriverSpec.outputs`, `Recipe.output_ports`, `ctx.emit()` / `emit_callback` 추가 (`smu_iv`, `tdr` 연동)
  - `lablive/drivers/hioki3532.yaml` & `hioki3532.py`: 9518-01 GP-IB 매뉴얼 기준 Hioki 3532-50 드라이버 구현 (`MR0`/`MR1` 비트맵, 오버플로우→`NaN`, `*ESR?`, `*WAI`, `:DISP:MONI?`, `safe_off`)
  - `lablive/core/bus.py` & `lablive/core/bench.py`: `SimBusTransport._h3532` (`R_s + (R_p || C_p)` 모델) 및 `SIM_DEVICES` `GPIB0::1::INSTR` 추가
  - `lablive/recipes/lcr_check.py` & `cf_sweep.py`: 읽기 전용 연결 점검 및 C-f 주파수 스윕(42 Hz ~ 5 MHz, 1 MHz 초과 1.0 V 제한)
  - `lablive/core/flow.py`: 순수 Python 데이터플로우 엔진(`FlowGraph`, `FlowEngine`, 안전 AST 수식 `eval_math_expr`/`eval_math_block`, Origin CSV/XLSX Sink, `default_cf_flow`/`default_iv_flow` 프리셋)
  - `lablive/core/studio.py` & `lablive/cli/platform.py`: `lablive studio [--sim]` PySide6 + pyqtgraph 노드 에디터 + 30 ms 쓰로틀링 실시간 플롯 + 비상 OFF(`ESTOP`)
  - `tests/test_studio_and_lcr.py`: 3532-50, `lcr_check`, `cf_sweep`, `FlowGraph`/`eval_math_expr`, `StudioWindow` 스모크 테스트 추가 (총 20개 테스트 통과)
- **범용 계측 플랫폼 2단계(워크플로우 루프 · 벤치 레시피 · GUI 런처) 추가**:
  - `lablive/core/store.py`: 기존 `runs` 테이블 자동 마이그레이션(`parent_run_id`, `step_index`, `conditions_json`), `list_child_runs()`, `resolve_run_id("latest"|"-1"|...)` 추가
  - `lablive/core/export.py`: 부모 회차 내보내기 시 자식 회차 자동 포함(`include_children`), 조건 태그 기반 짧은 시트명(`dark_300K_iv` 등, 31자 제한 준수)
  - `lablive/core/driver.py` & 내장 드라이버 4종: 커스텀 SDK 전송 훅(`transports: [sdk]` + `create_transport(...)`) 지원 및 `safe_off(reason=...)` 시그니처 통일
  - `lablive/core/recipe.py`: `RunAbortedError`, `ctx.check_abort()`, `ctx.wait()`, `ctx.wait_until()`, `ctx.prompt_user()`, `ctx.call_recipe()`(장비 재사용 + 자식 회차 기록) 추가
  - `lablive/core/bus.py` & `agilent81110a.py` / `agilent_dso6104a.py`: 시뮬레이터 `BusManager` 단위 신호 상태 공유(`_sim_shared`), 81110A/DSO6104A 재사용 헬퍼(`configure_base`, `set_timing`, `readback_levels`, `acquire_raw_byte`, `acquire_dual_channel`, `measure_scalar`) 추가
  - `lablive/recipes/`: `ito_link`, `pulse_scope`, `precise_timing`, `loop_example` 레시피 4종 추가 (기존 `extras/bench/*` 유지)
  - `lablive/core/gui_launcher.py` & `lablive/cli/platform.py`: `lablive gui [--sim]` (벤치 / 레시피 실행 / 데이터 탐색 / 상한·감사 로그 4개 탭 + 비상 OFF), `lablive runs show <run_id|latest>`, `lablive export --no-children`
  - `lablive/gui.py`: GPIB NPLC 0.1 실측(59.4 Hz) 반영해 `k_rate` 입력 상한을 `20` → `60 Hz`로 상향
  - `packaging/lablive.spec`: `lablive.core.gui_launcher` hidden import 추가
  - `tests/test_platform.py`: 2단계 통합·마이그레이션·SDK 훅·루프·벤치 레시피·GUI 스모크 테스트 추가 (총 13개 테스트 통과)
- **범용 계측 플랫폼 1단계(MVP) 코어 추가** (기존 `led-*` 명령과 공존):
  - `lablive/core/bus.py`: 물리 버스별 전용 워커 + 우선순위 큐(`EMERGENCY > CONTROL > BULK > POLL`). 공유 버스(`GPIB0`) 직렬화, 독립 채널(`COMx`, `USB0::...`) 병렬 실행, 대용량 전송 중 동일 장비 `POLL` 일시정지, 비상 명령 시 `POLL` 취소
  - `lablive/core/driver.py` + `lablive/drivers/`: 역할(`source_meter`, `optical_detector`, `pulse_generator`, `oscilloscope`) + YAML 명령 매핑 + Python 안전 훅 혼합 드라이버 4종(`keithley2400`, `newport1936`, `agilent81110a`, `agilent_dso6104a`), `<home>/drivers/` 동적 로드
  - `lablive/core/bench.py`: `bench.yaml` + 자동(`*IDN?`)/수동 장비 바인딩
  - `lablive/core/safety.py`: 2단계 안전(경고 시 숙지 확인 체크 / 절대 상한 차단) + PBKDF2 해시 관리자 PIN 잠금 `limits.json` + 변경 감사 로그
  - `lablive/core/store.py` + `lablive/core/export.py`: SQLite(`lablive.db`) 통합 저장(회차·시계열·압축 파형·감사 로그) + 선택 항목 다중 시트 `.xlsx` / CSV 폴더 / CSV ZIP 내보내기
  - `lablive/core/recipe.py` + `lablive/recipes/`: Python 레시피 엔진(`<home>/recipes/` 동적 로드, 종료/오류 시 자동 `safe_off()`), 내장 레시피 3종(`bus_check`, `tdr`, `smu_iv`)
  - `lablive/cli/platform.py`: 통합 CLI `lablive` (`bench`, `drivers`, `recipes`, `run`, `limits`, `runs`, `export`, `estop`)
  - `tests/test_platform.py`: 버스 스케줄러, 동적 플러그인, 2단계 안전/관리자 PIN 감사 로그, SQLite 저장/다중 시트 Export 단위·통합 테스트
- Keithley 2400 GPIB 모드(NI-VISA / `pyvisa` 선택 의존성) 추가 — RS-232와 듀얼 모드 공존:
  - `lablive/gpibdev.py`: `GpibDevice`, 리소스 정규화(`GPIB0::24::INSTR`, `gpib:24`, `GPIB`), 자동 탐색·스캔
  - `Keithley2400(port, transport="auto"|"rs232"|"gpib")`: 지난번 연결 방식 우선 자동 탐색, IEEE-488 SDC + `*CLS`, `*OPC?` 완료 확인, VISA I/O 예외 포함 `safe_off()`, 읽기 전용 `status_summary()`
  - CLI 공통 `--k-bus {auto,rs232,gpib}` 및 `--k-port GPIB0::24::INSTR` 지원; `led-check --scan` COM+GPIB 통합 탐색, `led-check --speed` 2400 단독 및 GPIB 속도 측정
  - GUI `장비` 창에 GPIB 자동/리소스 선택 및 COM+GPIB 통합 `[포트 찾기]` 추가, `meta.json`에 `k_transport` 기록
  - `led-k2400` CLI 및 `extras/bench/gpib_2400.py` 단독 2400 GPIB 명령 모드(`status`, `scan`, `off`, `cmd`, `repl`, `source-i`, `source-v`, `speed`) 추가 (`lablive/__init__.py` 지연 import로 `pyvisa`만 있는 환경에서도 단독 실행)
  - 시뮬레이터(`sim.py`)에 가상 GPIB 2400(`GPIB0::24::INSTR`) 추가 및 `lablive-selftest` GPIB 항목 추가
- `extras/bench/`에 81110A·DSO6104A·GPIB·TDR·ITO 벤치 스크립트 9종 및 역할별 `README.md` 병합

## 0.9.0b7 — 2026-11-25
11/25 셔터 캘리브레이션 회차(청색 100 mA, 1936-R 50 Hz, 100–1000 ms × 8회)에서 나온 문제와 요청 반영.
- 판독이 약 19 s마다 2–5 s 멈추던 문제 수정 (pd.csv·k.csv 동시 공백, 펄스 64개 중 13개 손실/훼손)
  - 원인: 안정도 피팅(Nelder–Mead, 작은 numpy 호출 수만 번)이 GIL을 거의 놓지 않음. pty 가짜 장비로 재현
    (50 Hz 폴링이 5 Hz, 공백 최대 0.9 s) → 수정 후 47 Hz, 최대 40 ms
  - 피팅 목적함수 25번마다 GIL 양보, 시리얼 응답을 와 있는 만큼 한 번에 읽기(1바이트씩 → 바이트마다 GIL 대기),
    측정 중 스레드 전환 간격 1 ms
  - 측정 중 판독 공백 이벤트/개수 표시, meta.json `pd_timing`(실제 간격 중앙·평균·p95·최대, 100 ms 넘는 공백 수)
- auto 디지털 필터를 실제 판독 간격으로: 시작 때 `PM:P?` 왕복을 재서 max(1/설정 Hz, 왕복)에 맞춤. 설정 Hz를 못 내면 알림
- 1936-R 판독 시각을 명령 직전(포트 잠금 안)에 잼 — 응답 뒤 시각은 다른 스레드 때문에 흔들림
- 펄스 모드 (`led-live --pulse`, 측정 창 LED 설정 '측정 모드'): 피팅 없이 펄스 폭(50% 통과 시각, 필터 경사 보정)·도달률
  (다 열림 수준의 시간 변화 보정)·그룹 표. 과범위 시 r7로 갔다가 열림 수준에 맞춰 내려옴, 끝난 range는 프로파일에 기억.
  결과 pulses.csv / pulses_groups.csv / pulses.png. 펄스 회차는 history 비교에서 제외 (b6 이하 셔터 회차도 자동 판별)
- 1936-R data store 고속 캡처 (측정 창 `고속 캡처`, `led-live --capture S --capture-ms 1`): 0.1 ms 단위 간격, 최대 250 000점,
  덤프 진행 표시, ds_시각.csv + 펄스 분석. 시뮬레이터에 셔터(`LABLIVE_SIM_SHUTTER`)와 data store 흉내 추가
- `led-pulses`: 기록된 pd.csv / ds_*.csv를 다시 분석 (b6 이하 회차 포함)
- selftest: 펄스 모드 + 고속 캡처 + led-pulses 항목, 측정 창 점검에 고속 캡처 창
- 설치 파일: b6와 같은 방식(repyz.py)으로 만들되, 새 모듈(pulses, cli.pulses)을 PYZ에 추가하고 진입 스크립트(app_cli)도 교체하도록 확장

## 0.9.0b6 — 2026-11-25
- 1936-R 디지털 필터 설정 (LED 설정 '1936-R 디지털 필터', `--pd-filter`). 기본 auto = 판독 간격에 맞춤 (10000 ÷ Hz점)
  — 이전에는 500점(50 ms) 고정이라 판독 Hz를 바꾸면 필터와 간격이 어긋났음. 실제 설정값을 읽어 meta.json에 기록
- `led-check --speed`: 1936-R / 2400 통신·판독 속도 측정 (2400은 0 A, 전압 상한 2 V로 잠깐 출력 ON)
- 측정 창: 1936-R 읽기 ≤ 50 Hz, 2400 읽기 ≤ 10 Hz 입력 제한, 정보 막대에 판독 Hz/필터 ms
- README: 장비 명령 목록, 판독 간격·필터·속도 한계, 트러블슈팅 기록
- 설치 파일 b6: 빌드용 wine이 동작하지 않아, b5 실행 파일의 PYZ 안 lablive 모듈만 새 소스로 교체해 만듦
  (`packaging/repyz.py`; 새 모듈이 생기거나 의존 패키지가 바뀌면 이 방법은 안 되고 정식 빌드 필요). 파일 속성 버전 표시는 0.9.0.5로 남음
  - 첫 b6 설치 파일은 실행 시 "Failed to load Python DLL ...\\lablive\\python312.dll": 실행 파일 안 목록에서
    'pyi-contents-directory _internal' 옵션 항목이 빠져 부트로더가 _internal 대신 exe 옆에서 DLL을 찾음
    (PyInstaller CArchiveReader가 옵션 항목을 목록에서 빼고 읽는데 그걸로 다시 씀). repyz.py가 원본 목록을 그대로 읽고
    새 exe의 목록이 원본과 같은지 검사하도록 고침 → lablive_Setup_0.9.0b6-r2.exe

## 0.9.0b5 — 2026-11-12
- 2400 "-101 Invalid character" 수정: 포트 자동 탐색이 1936-R을 찾으며 2400 포트에 38400 baud로 *IDN?을 보내면
  2400 입력 버퍼에 깨진 문자열이 남아 다음 명령이 오염됨 (2400이 1936-R보다 앞 COM 번호일 때)
  - 탐색 순서: 지난번 찾은 포트 먼저, 다른 장비가 있던 포트는 맨 뒤 (~/.lablive.json last_ports)
  - 2400 열 때/설정 전 CR + *CLS로 버퍼·오류 큐 정리 (clear), 탐색 시에도 CR로 먼저 정리
- 측정 창 '장비' 버튼: 포트 표시/선택 (기본 자동), [포트 찾기]로 각 COM 포트의 어댑터·*IDN? 표. 고정 포트는 IDN 확인
- led-check --scan
- 시뮬레이터: 2400을 앞 번호로, 다른 baud 문자열 → -101 재현

## 0.9.0b4 — 2026-11-12
- Windows 설치 파일 lablive_Setup_0.9.0b4.exe (PyInstaller onedir: lablive.exe 창 + lablive-cli.exe 명령, NSIS 설치/제거,
  시작 메뉴: 측정 창·명령 창·시뮬레이터·자가 진단·비상 OFF). packaging/ (spec, installer.nsi, build_windows.bat, 아이콘)
- 처음 실행 시 C:\code\control\profiles가 있으면 그 폴더를 데이터 폴더로 (config.first_run)
- 창 모드 exe의 stdout/stderr → %LOCALAPPDATA%\lablive\lablive_gui.log
- 번들 numpy 2.1.3 (빌드 환경 사정, 기능 차이 없음)

## 0.9.0b3 — 2026-11-12
- 측정 창 led-gui (tkinter + matplotlib): LED 설정 창, 경로 창, 실시간 전류 조정(▲▼), 그래프 색 설정, 데이터 표 창(스크롤,
  실시간, CSV 열기), 요약 창. led-live 그래프 창도 같은 창 사용 (tkinter 없으면 이전 matplotlib 창)
- LedSession: set_current_live (구간별 안정도 판정 재시작, segments 기록), set_compliance_live, set_vf_guard, set_tol, set_note
- runfit: 전류를 바꾼 회차는 첫 구간만 (회차 비교/기준 모델)
- 사용자 설정 파일 ~/.lablive.json (home, runs, colors, last). home 우선순위: --home > 설정 파일 > LABLIVE_HOME > 기본
  install.bat은 setx 대신 설정 파일에 기록, lablive_gui.bat 생성
- 프로파일 회차 경로: home 밖(다른 드라이브)이면 절대경로
- 한글 글꼴 fallback 수정: 일반 이름('sans-serif')으로는 fallback이 안 돼서 실제 글꼴 이름 목록으로, 상태 패널(고정폭)도
- selftest: 측정 창 시험 추가

## 0.9.0b2 — 2026-11-12
- 실시간 그림 상태 패널의 한글 깨짐 수정: 프로파일 모델 상태 문구 영어화 + 그림 글꼴 fallback (DejaVu Sans → 맑은 고딕 등, plotstyle.py)
- led-iv --unknown: 정보 없는 LED 탐색 (UnknownGuard: 전력 예측, dwell 중 V 급강하, 효율 < 75%, roll-over에서 정지),
  n/Rs 피팅, 제안 i_max/compliance, --save-profile
- led-iv: dark 잡음 수준 신호는 '불안정' 판정에서 제외, iv.csv 열 합집합
- 시뮬레이터: LABLIVE_SIM_LED=bare (단일 접합 InGaN 모델, SRH 상승 + droop)
- selftest: 글꼴, 미상 LED 탐색 추가
- matplotlib ≥ 3.6

## 0.9.0b1 — 2026-11-12
- 설치형 패키지 (pyproject, install.bat, lablive_shell.bat). 명령: led-live, led-iv, led-profile, led-check, lablive-selftest
- 데이터 폴더 고정: LABLIVE_HOME (기본 ~/lablive_data), 모든 명령 --home
- 새 LED 대응
  - 프로파일 필수 (또는 --no-profile --i-max). led-profile new는 --lambda, --i-max 필수. led-profile set 추가
  - LedSession: i_max 필수 인자, vf_guard 기본 None, λ 기본 None (단위 A면 무관)
  - 극성 점검 일반화: 하한 0.5 V(단락), 상한 = compliance trip. 프로파일에 점검 전압 기록, ±0.3 V 넘게 다르면 중단
- Keithley2400: 소스 range 자동 선택 (range↑는 range→level, range↓는 level→range 순서), 정전압 소스, 모드별 trip 질의
- Newport1936: configure_current(digital_filter=0) = 필터 없음, read_stats(소프트웨어 auto-range + 평균/표준편차)
- ivsweep / led-iv: 정전류(기본)·정전압 스윕, dark 보정, 점별 광출력 표준편차로 발진 구간 검출, 경고 전압 제안, iv.png 4패널
- sim: 시뮬레이터 (--sim). 정전압 모드, 필터 유무에 따른 발진 진폭, 열 기억
- 오류 기록 <home>/logs, 회차별 console.log
- 회차 폴더 이름에 프로파일 이름 포함

## v3 — 2026-11-06 (스크립트 묶음)
- profiles, runfit, history, led_profile.py. 시작 전압으로 냉간/데워진 시작 판별, 모양 RMS 검사
- SETTLED 여유 0.5×tol 기본
