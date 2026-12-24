# 설계 결정과 구조

[개발 기록](DEVELOPMENT_LOG.md) · [개발 체크리스트](../../IMPROVEMENTS.md)

> 2026-12-22 개발 기록에서 분리한 내용입니다. 현재 작업 상태는 개발 체크리스트에서 확인하세요.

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
