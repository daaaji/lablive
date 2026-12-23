# 단계별 구현 및 검증 이력

[개발 기록](../DEVELOPMENT_LOG.md) · [개발 체크리스트](../IMPROVEMENTS.md)

> 2026-12-22 개발 기록에서 분리한 내용입니다. 현재 작업 상태는 개발 체크리스트에서 확인하세요.

## 사전 통합 (`f2f7ee8`, `f00e83b`) — 완료
- [x] `D:\code` 벤치 스크립트 9종을 `extras/bench/`로 병합 및 역할별 `README.md` 작성
- [x] `Keithley2400` RS-232 / GPIB 듀얼 모드 및 단독 명령 모드(`led-k2400`) 추가
- [x] `0.9.0b8` Windows 설치 파일 빌드 (`pyvisa` 1.16.2 포함, NSIS 3.13 + PyInstaller 6.22.3)

## 1단계: 플랫폼 MVP 코어 (`fa9436b`, `843f6b9`) — 완료 및 실장비 5단계 검증 통과
- [x] `bus.py`, `driver.py`, `bench.py`, `safety.py`, `store.py`, `export.py`, `recipe.py`, `cli/platform.py`
- [x] 내장 드라이버 4종(`keithley2400`, `newport1936`, `agilent81110a`, `agilent_dso6104a`) 및 레시피 3종(`bus_check`, `tdr`, `smu_iv`)
- [x] 실장비 검증 결과:
  - `lablive bench scan`으로 4대 동시 감지: `GPIB0::10::INSTR`(81110A), `GPIB0::24::INSTR`(2400), `USB0::0x0957::0x1754::<SERIAL>::INSTR`(DSO6104A, 일련번호 생략), `COM7`(1936-R)
  - `led-k2400 speed -n 30` (GPIB): `*OPC?` 3.7 ms (271.9 Hz), 설정 8.4 ms (119.4 Hz), `:READ?` NPLC 1 61.8 ms (16.2 Hz), `:READ?` NPLC 0.1 16.8 ms (59.4 Hz)
  - `GPIB0` 데이지체인 무결성 점검(`gpib_integrity.py`): 오류 없음
  - 실물 TDR 회차(`20261221_150224_148_tdr`): `10.539 ns / 51.76 Ω`, `10.542 ns / 51.79 Ω` (평균 `10.541 ns / 51.78 Ω`)
  - Excel 단일 / 다중 / 선택 시트 Export 실물 파일 확인

## 2단계: 워크플로우 루프 · 벤치 레시피 · GUI 런처 (`3287347`) — 구현 및 시뮬 검증 완료 (실장비 점검 대기)
- [x] SQLite `runs` 테이블 자동 마이그레이션(`parent_run_id`, `step_index`, `conditions_json`), `list_child_runs()`, `resolve_run_id("latest"|"-1"|...)`
- [x] 계층형 내보내기(`include_children`), 조건 태그 기반 31자 이내 Excel 시트명
- [x] `RunAbortedError`, `ctx.check_abort()`, `ctx.wait()`, `ctx.wait_until()`, `ctx.prompt_user()`, `ctx.call_recipe()`
- [x] `create_transport(...)` 커스텀 SDK 전송 훅 및 내장 드라이버 `safe_off(reason=...)` 통일
- [x] 81110A / DSO6104A 재사용 헬퍼 및 `BusManager._sim_shared` 시뮬레이터 동기화
- [x] 벤치 이식 레시피 3종(`ito_link`, `pulse_scope`, `precise_timing`) + 루프 템플릿(`loop_example`)
- [x] 플랫폼 GUI 런처 `lablive gui [--sim]` (벤치 / 레시피 실행 / 데이터 탐색 / 상한·감사 로그 4개 탭 + ESTOP)
- [x] `led-gui` `k_rate` 입력 상한 `20 → 60 Hz` 상향 (GPIB NPLC 0.1 실측 반영)
- [x] 단위·통합·GUI 스모크 테스트 **13 / 13 통과** + 기존 `led-*` 회귀 확인 완료
- [ ] 사용자 실장비 점검 (아래 5절 또는 안내 목록 참고)

## 3단계 프로토타입: Hioki 3532-50 · 노드형 `lablive studio` — 구현 및 시뮬 검증 완료 (실장비 점검 대기)
- [x] **실시간 시각화 UI 프레임워크 확정**: **PySide6(`PySide6-Essentials`) + `pyqtgraph`** (웹 UI 대비 직렬화 오버헤드 없음, 실시간 감시 전용 + 최종 후처리는 Origin)
- [x] **노드 포트 전략 확정**: 역할 기반 공통 포트 + 장비별 확장 포트 동적 추가 + `record`(Cluster 묶음) 포트와 개별 포트 병행
- [x] `lablive/drivers/hioki3532.yaml` & `hioki3532.py` (9518-01 GP-IB 매뉴얼 기준): `MR0`/`MR1` 비트맵, `:MEAS?` 비순차 명령 `*WAI` 동기화, `EXT` 모드 `*TRG;:MEAS?`, 오버플로우 센티넬→`NaN`, `*ESR?` 오류 판독, 1 MHz 초과 1.0 V 상한
- [x] `lablive/recipes/lcr_check.py` (읽기 전용 연결 점검), `cf_sweep.py` (42 Hz ~ 5 MHz 주파수 스윕 + `ctx.emit`)
- [x] `lablive/core/flow.py` (`FlowGraph`, `FlowEngine`, 안전 AST 수식/이동평균 연산기, Origin CSV/XLSX Sink, `default_cf_flow`/`default_iv_flow`)
- [x] `lablive/core/studio.py` & `lablive studio [--sim]` (노드 드래그/와이어 연결, 축 드롭다운·Log 스케일, 30 ms 쓰로틀링 `pyqtgraph` 플롯, `ESTOP`)
- [x] **Studio 장비 중심 개편 (ComfyUI 스타일)**:
  - 레시피 노드 → **장비 노드 + 동작 모드 드롭다운**(`DC Bias (Hold)`, `Voltage Segment Sweep`, `C-f Sweep` 등) + 인라인 상태/파라미터 표시
  - **자유 그룹 박스**(`FlowGroup`: 그룹 간 순서/반복/대기/Mute, 그룹 내 `step_order` 병렬 실행) 및 `Hold` 출력 유지 + 종료 시 일괄 `safe_off()`
  - 왼쪽 **접이식 라이브러리 패널**(`[프리셋]` / `[모드·노드]` 탭) + 커스텀 모드(`<home>/modes/*.yaml`·`*.py`) + 전체 프리셋 라이브러리(`<home>/presets/*.json`)
  - 흰 배경 + 검정 테두리 통일 테마, `QGraphicsSimpleTextItem` 참조 유지로 노드/포트 텍스트 미표시 해결
- [x] 단위·통합·LCR·Studio 스모크 테스트 **22 / 22 통과** + 기존 `led-*` 회귀 확인 완료
- [ ] 사용자 실장비 점검 (Hioki 3532-50 GPIB 연결, 9268+2400+3532-50 프리셋, `Voltage Segment Sweep`)

## 향후 과제
- [ ] **VersaSTAT 3** SDK/DLL 전송 훅 드라이버 및 `C-f` / EIS 레시피
- [ ] **Keithley 4200A-SCS** LAN(KXCI TCP 소켓 1225) 드라이버 및 `I-V` / `C-f`(CVU) 레시피
- [ ] 온도 컨트롤러 / 광원 셔터 드라이버 연동 및 실측용 `IV → C-f → 광 IV → 광 C-f` 루프 레시피
- [ ] 최신 코드 기준 Windows 설치 파일(`lablive_Setup_*.exe`) 재빌드
