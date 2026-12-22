# lablive 개발 기록 (논의 사항 · 설계 방향성 · 시행착오 · 진행도)

> 마지막 업데이트: 2026-12-22 (`3287347` 기준)  
> 대상 저장소: `https://github.com/daaaji/lablive` (`D:\lablive`, 브랜치 `main`)

이 문서는 `lablive`를 LED 전용 측정 도구에서 **범용 계측 플랫폼**으로 확장하는 과정에서 논의·확정된 사항, 설계 방향성, 시행착오 및 해결 과정, 단계별 진행도를 정리한 기록입니다.

---

## 1. 논의 사항 및 핵심 결정

`/grill-me` 설계 정렬 및 후속 실장비 검증 논의에서 아래 항목을 확정했습니다.

| 영역 | 확정 결정 | 비고 / 근거 |
|---|---|---|
| **추상화 계층** | **혼합형**: 역할(Capability) + YAML 명령 스펙 + Python 안전/절차 훅 + `raw` SCPI 탈출구 | 단순 명령은 `<name>.yaml`에 선언, `*OPC?` 동기화·range 전환 순서·`safe_off()`는 `<name>.py` 훅에서 처리 |
| **레시피 & 플러그인** | Python 클래스 + 선언적 `Param` 메타데이터 + 역할 딕셔너리 | `<home>/drivers/`, `<home>/recipes/`에서 동적 자동 로드(`.exe` 재빌드 불필요) |
| **장비 바인딩** | **자동(`*IDN?` 스캔) + 수동(`bench.yaml` / `--bind`) 병행** | 기본 자동 탐색, 고정 구성이 필요하거나 `*IDN?` 예외 장비가 있을 때 수동 지정 |
| **버스 스케줄링** | 물리 버스별 전용 데몬 워커 + 4단계 우선순위 큐 (`EMERGENCY > CONTROL > BULK > POLL`) | 공유 버스(`GPIB0`)는 직렬화, 독립 채널(`COMx`, `USB0::...`, `TCPIP`/`LAN`)은 병렬 실행 |
| **안전 정책** | **2단계 안전**: 경고 기준 초과는 "숙지했습니다" 확인 체크, 절대 상한 초과는 무조건 차단 | `limits.json`은 PBKDF2 해시 관리자 PIN으로 잠금, 변경/확인/ESTOP 모두 `audit_logs` 기록. 종료·오류·Ctrl+C 시 항상 `safe_off()` |
| **저장 & 내보내기** | 통합 SQLite(`lablive.db`, WAL) + zlib 압축 파형 BLOB + 선택 항목 Export | `.xlsx` 다중 시트 / CSV 폴더 / CSV ZIP 지원 |
| **구현 언어** | **Python 유지** (Rust 미채택) | 장비 통신이 I/O 바운드(GPIB/RS-232 ms 단위 지연)이며, 동적 플러그인 로드·`pyvisa`/`matplotlib` 생태계 활용에 Python이 유리 |
| **복합 루프 확장** | `IV → C-f → 광 IV → 광 C-f` + 안정화 대기 + 온도 사이클 조건문 루프 대비 | 향후 **Hioki 3532-50**(GPIB/RS-232), **VersaSTAT 3**(벤더 SDK/DLL), **Keithley 4200A-SCS**(LAN/KXCI) 통합을 고려해 계층형 회차와 `create_transport(...)` 훅을 2단계에 선반영 |
| **로컬 폴더 운영** | `D:\lablive`(git 저장소)와 `D:\code`(원본 벤치 스크립트·로컬 측정 데이터, `.gitignore`) 분리 | 기존 `led-*` CLI 및 `extras/bench/*` 100% 하위 호환 유지 |

---

## 2. 설계 방향성

```mermaid
flowchart TD
    UI["CLI (lablive) / GUI (lablive gui) / 기존 led-*"] --> RR["RecipeRunner & RunContext"]
    RR --> SG["SafetyGate (경고 체크 / 절대 상한 차단)"]
    RR --> REC["Recipes (내장 + user recipes/)"]
    REC -->|"역할(role) 기반 호출"| DRV["Drivers (YAML + Python 안전 훅 + raw SCPI)"]
    DRV --> BM["BusManager (물리 버스별 우선순위 워커)"]
    BM --> GPIB["GPIB0 (직렬화)"]
    BM --> SER["COMx (독립 병렬)"]
    BM --> USB["USB0::... (독립 병렬)"]
    BM --> SDK["SDK / TCP Socket (create_transport 훅)"]
    RR --> DB["LabStore (SQLite lablive.db)"]
    DB --> EXP["Exporter (.xlsx / CSV / CSV-ZIP)"]
```

1. **하위 호환 우선**: 기존 `led-live`, `led-iv`, `led-profile`, `led-check`, `led-gui`, `led-pulses`, `led-k2400` 및 `extras/bench/*`를 깨뜨리지 않고 범용 플랫폼 계층을 병행 제공합니다.
2. **코어–드라이버–레시피 3계층 분리**: 코어는 물리 버스·안전·저장·내보내기만 담당하고, 장비 특성은 `drivers/`, 측정 절차와 조건문 루프는 `recipes/`에 둡니다.
3. **공유 버스 직렬화 & 독립 버스 병렬화**: `bus_key(address)`로 같은 `GPIB0` 보드 장비끼리 경합을 막고, `COMx`, `USB0::...`, 향후 `TCPIP`/`LAN` 장비는 병렬 실행합니다.
4. **계층형 회차 및 조건 기반 내보내기**: `runs` 테이블의 `parent_run_id`, `step_index`, `conditions_json`으로 온도·광조건 사이클을 부모–자식 구조로 저장하고, Excel 31자 제한을 고려한 조건 태그 시트명(예: `dark_300K_iv`, `light_310K_iv`) 또는 `HHMMSS_<item>` 축약 명명을 사용합니다.
5. **커스텀 전송 훅(`create_transport`)**: 드라이버 YAML에 `transports: [sdk]`(또는 `custom`)를 선언하고 훅 클래스에 `create_transport(cls, spec, address, worker, device_id=None, sim=False)`를 구현하면, VISA/시리얼 외의 **벤더 SDK/DLL**(VersaSTAT 3)이나 **순수 TCP 소켓**(4200A-SCS KXCI)도 코어 수정 없이 연결할 수 있습니다.
6. **실장비 데이터 보호**: 자동 테스트와 `--sim` 실행은 항상 임시 폴더 또는 `<home>/sim`을 사용하며 `%USERPROFILE%\.lablive.json`과 실제 `lablive.db`를 오염시키지 않습니다.

---

## 3. 시행착오 및 해결 기록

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

## 4. 단계별 진행도

### 사전 통합 (`f2f7ee8`, `f00e83b`) — 완료
- [x] `D:\code` 벤치 스크립트 9종을 `extras/bench/`로 병합 및 역할별 `README.md` 작성
- [x] `Keithley2400` RS-232 / GPIB 듀얼 모드 및 단독 명령 모드(`led-k2400`) 추가
- [x] `0.9.0b8` Windows 설치 파일 빌드 (`pyvisa` 1.16.2 포함, NSIS 3.13 + PyInstaller 6.22.3)

### 1단계: 플랫폼 MVP 코어 (`fa9436b`, `843f6b9`) — 완료 및 실장비 5단계 검증 통과
- [x] `bus.py`, `driver.py`, `bench.py`, `safety.py`, `store.py`, `export.py`, `recipe.py`, `cli/platform.py`
- [x] 내장 드라이버 4종(`keithley2400`, `newport1936`, `agilent81110a`, `agilent_dso6104a`) 및 레시피 3종(`bus_check`, `tdr`, `smu_iv`)
- [x] 실장비 검증 결과:
  - `lablive bench scan`으로 4대 동시 감지: `GPIB0::10::INSTR`(81110A), `GPIB0::24::INSTR`(2400), `USB0::0x0957::0x1754::MY44001915::INSTR`(DSO6104A), `COM7`(1936-R)
  - `led-k2400 speed -n 30` (GPIB): `*OPC?` 3.7 ms (271.9 Hz), 설정 8.4 ms (119.4 Hz), `:READ?` NPLC 1 61.8 ms (16.2 Hz), `:READ?` NPLC 0.1 16.8 ms (59.4 Hz)
  - `GPIB0` 데이지체인 무결성 점검(`gpib_integrity.py`): 오류 없음
  - 실물 TDR 회차(`20261221_150224_148_tdr`): `10.539 ns / 51.76 Ω`, `10.542 ns / 51.79 Ω` (평균 `10.541 ns / 51.78 Ω`)
  - Excel 단일 / 다중 / 선택 시트 Export 실물 파일 확인

### 2단계: 워크플로우 루프 · 벤치 레시피 · GUI 런처 (`3287347`) — 구현 및 시뮬 검증 완료 (실장비 점검 대기)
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

### 3단계 프로토타입: Hioki 3532-50 · 노드형 `lablive studio` — 구현 및 시뮬 검증 완료 (실장비 점검 대기)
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

### 향후 과제
- [ ] **VersaSTAT 3** SDK/DLL 전송 훅 드라이버 및 `C-f` / EIS 레시피
- [ ] **Keithley 4200A-SCS** LAN(KXCI TCP 소켓 1225) 드라이버 및 `I-V` / `C-f`(CVU) 레시피
- [ ] 온도 컨트롤러 / 광원 셔터 드라이버 연동 및 실측용 `IV → C-f → 광 IV → 광 C-f` 루프 레시피
- [ ] 최신 코드 기준 Windows 설치 파일(`lablive_Setup_*.exe`) 재빌드
