# 범용 계측 플랫폼 (`lablive` CLI & GUI)

기존 `led-*` 명령을 그대로 유지하면서, 장비 계층(`YAML` 명령 스펙 + Python 안전 훅)과 측정 레시피 계층을 분리한 범용 플랫폼입니다.

논의 사항, 설계 방향성, 시행착오, 단계별 진행도는 [DEVELOPMENT_LOG.md](archive/DEVELOPMENT_LOG.md)에서 확인할 수 있습니다.

## 1단계 (MVP 코어)
- **물리 버스 스케줄러 (`lablive/core/bus.py`)**: `GPIB0` 공유 버스는 단일 워커가 직렬화하고, `COMx`/`USB0::...`는 병렬 실행합니다. 우선순위(`EMERGENCY > CONTROL > BULK > POLL`)로 비상 OFF가 대기 중인 폴링보다 먼저 처리됩니다. 이미 진행 중인 I/O는 완료 또는 타임아웃까지 기다릴 수 있습니다.
- **확장 폴더 (재빌드 불필요)**: `<home>/drivers/` (`*.yaml` + 선택적 `*.py` 훅), `<home>/recipes/` (`*.py`)에 파일을 넣으면 자동으로 인식합니다.
- **2단계 안전 & 관리자 PIN 잠금 (`limits.json`)**: 경고 기준 초과는 숙지 확인 후 실행(감사 기록 저장), 절대 상한은 차단됩니다. 상한 수정은 관리자 PIN 설정 후 변경자·사유와 함께 기록됩니다.
- **통합 저장 & 다중 시트 내보내기 (`lablive.db`)**: 회차·시계열·압축 파형·감사 로그를 SQLite에 저장하고 체크한 항목만 `.xlsx` 다중 시트 / CSV 폴더 / CSV ZIP으로 내보낼 수 있습니다.

## 2단계 (워크플로우 루프 · 벤치 레시피 · GUI 런처)
- **계층형 회차 & 조건문 루프 (`store.py`, `recipe.py`)**: 기존 `runs` 테이블을 자동 마이그레이션(`parent_run_id`, `step_index`, `conditions_json`)하며, `ctx.wait()`, `ctx.wait_until()`, `ctx.prompt_user()`, `ctx.call_recipe()`, `abort_event` 기반 즉시 중단을 지원합니다.
- **커스텀 SDK 전송 훅 (`driver.py`)**: 드라이버 YAML에 `transports: [sdk]`(또는 `custom`)와 훅 클래스의 `create_transport(...)`를 구현하면 VersaSTAT 3 등 벤더 SDK/DLL 기반 장비도 동일 인터페이스로 연결할 수 있습니다.
- **내보내기 개선 (`export.py`)**: `latest` / `-1` 단축 회차 참조, 부모 회차 내보내기 시 자식 회차 자동 포함(`--no-children`으로 해제), Excel 31자 제한을 고려한 조건 태그 시트명(`dark_300K_iv` 등)을 지원합니다.
- **벤치 이식 레시피 & 루프 템플릿 (`lablive/recipes/`)**: `ito_link`, `pulse_scope`, `precise_timing`, `loop_example` 추가 (기존 `extras/bench/*` 원본 유지).
- **플랫폼 GUI 런처 (`lablive gui [--sim]`)**: 벤치 / 레시피 실행(파라미터 폼 자동 생성, 2단계 안전 배너·확인 체크, 실행/중단, 실시간 로그) / 데이터 탐색(부모→자식 회차 체크박스 트리, 미리보기, 선택 내보내기) / 상한·감사 로그(관리자 PIN·수정 모달) 4개 탭 + 상단 비상 OFF(`ESTOP`) 버튼.
- **실장비 반영**: GPIB NPLC 0.1 실측(59.4 Hz) 결과를 반영해 `led-gui`의 `k_rate` 입력 상한을 `20` → `60 Hz`로 상향했습니다.

## 3단계 프로토타입 (Hioki 3532-50 · 노드형 실시간 감시 `lablive studio`)
- **Hioki 3532-50 LCR HiTESTER 드라이버 & 레시피 (`drivers/hioki3532.*`, `recipes/lcr_check.py`, `recipes/cf_sweep.py`)**: 첨부된 **9518-01 GP-IB 매뉴얼** 기준 구현 (`MR0`/`MR1` 비트맵, `*WAI` 동기화, `*TRG;:MEAS?` vs `:MEAS?`, 오버플로우→`NaN`, `*ESR?` 오류 확인, 1 MHz 초과 시 최대 1.0 V / 20 mA 제한). `cf_sweep`은 선형 `step_hz`, 구간별 `freq_segments`(예: `50->100:10, 100->1000:100, 1e3->1e5:5e3`), AC 신호 모드 `level_mode`(`V`/`CV`/`CC`, `level_i`), 선택적 고정 DC 바이어스(`dc_bias_v`, `dc_ilim_a`, `dc_settle_s` — 9268+2400용, 완료 시 자동 `safe_off()`)를 지원합니다.
- **실시간 스트림 & 동적 출력 포트 (`core/driver.py`, `core/recipe.py`)**: `DriverSpec.outputs`, `Recipe.output_ports`, `ctx.emit(topic, row_or_frame)` 추가 (`smu_iv`, `tdr`, `lcr_check`, `cf_sweep` 연동).
- **데이터플로우 노드 엔진 (`core/flow.py`, `core/modes.py`)**:
  - **장비 중심 노드 & 동작 모드**: 노드 = 장비(`Keithley 2400`, `Hioki 3532-50`, `Newport 1936-R`, `Agilent 81110A`, `DSO6104A`, `제어/대기`), 각 장비별 모드 드롭다운(`DC Bias (Hold)`, `Voltage Segment Sweep`, `I-V Sweep`, `C-f Sweep`, `Spot Measure` 등) + `<home>/modes/*.yaml` · `*.py` 커스텀 모드 추가.
  - **하이브리드 실행 & 중첩 조건문 그룹**: 그룹 밖 자유 상시 노드(`Hold` 모드)는 중단 전까지 백그라운드에서 계속 실행·폴링되고, 그룹 안 노드는 중첩 가능한 `repeat` / `while`(안전 수식 + `max_iters`) / `for`(파라미터 스윕) 시퀀스로 동작합니다. 동일 장비 또는 공유 `GPIB0` 버스 스윕 중에는 충돌 방지를 위해 해당 자유 폴링이 자동 일시정지되며, 기준 `elapsed_s` + 노드별 `joined_at_s`/`node_elapsed_s` + `step_elapsed_s`가 자동 기록됩니다.
  - **실행 계획 미리보기**: `▶ 실행` 시 계층 순서·충돌 경고를 보여주고 순서를 즉시 조정할 수 있으며, "노드 구성 변경 전까지 다시 보지 않기" 체크박스를 제공합니다.
  - **실시간 파라미터 & 출력 토글**: 실행 중 라이브 노드의 파라미터(`V`, `I`, 파장, 주파수 등)를 `SafetyGate` 재검증 후 즉시 반영하고, 상단/인스펙터 토글 스위치로 출력을 ON/OFF할 수 있습니다.
  - **자유 그룹 & 실행 순서**: 그룹 박스 간 `order`·`repeat`·`settle_s`·`muted`, 그룹 내 `step_order`(같은 번호 병렬). `Hold` 모드는 다음 단계 동안 출력 유지 후 전체 종료/오류/중단/ESTOP 시 일괄 `safe_off()`.
  - **프리셋 라이브러리**: 내장 4종(`3532-50 C-f Sweep`, `2400 DC Bias (9268) + 3532-50 C-f`, `2400 Voltage Segment Sweep`, `SMU I-V + 전력 연산`) + `<home>/presets/*.json` 사용자 저장/불러오기.
- **PySide6 + pyqtgraph 워크벤치 (`lablive studio [--sim]`)**: 선택 의존성(`pip install PySide6-Essentials pyqtgraph`). 흰 배경·검정 테두리 노드 카드 안에 모드/핵심 설정/실시간 상태 표시, 왼쪽 **접이식 라이브러리 패널**(`[프리셋]` / `[모드·노드]` 탭 + 속성 인스펙터), 30 ms 쓰로틀링 실시간 플롯, Origin용 CSV/XLSX 내보내기, 상단 `ESTOP`.

```powershell
lablive studio --sim                                # PySide6/pyqtgraph 노드형 실시간 감시 스튜디오
lablive run lcr_check --sim                         # Hioki 3532-50 읽기 전용 연결·상태 점검
lablive run cf_sweep --sim -P points=25             # Hioki 3532-50 C-f 스윕 (42 Hz ~ 5 MHz)
lablive run cf_sweep --sim -P f_start=100 -P f_stop=500 -P step_hz=100 -P level_mode=CV -P level_v=0.5 -P dc_bias_v=2.0  # step·CV·고정 DC 바이어스
lablive gui --sim                                   # 범용 플랫폼 GUI 런처 실행
lablive bench scan --sim --save                     # 전체 버스(GPIB/USB/RS-232) 스캔 및 bench.yaml 저장
lablive drivers                                     # 로드된 드라이버 목록 (내장 + 사용자)
lablive recipes                                     # 로드된 레시피 목록 (내장 + 사용자)
lablive run bus_check --sim                         # 읽기 전용 버스 점검
lablive run tdr --sim -P cable=nA1 -P reps=1        # TDR 측정 (81110A + DSO6104A)
lablive run smu_iv --sim -P points=5 -P i_stop=0.02 # 2400 I-V (검출기 연결 시 I-V-L)
lablive run ito_link --sim -P mode=cal              # ITO 2단자 보정 (ito_cal.json)
lablive run ito_link --sim -P mode=meas             # ITO 2단자 지연·저항 측정
lablive run pulse_scope --sim                       # 81110A 펄스 사양 검증 (DSO6104A 스칼라 측정)
lablive run precise_timing --sim                    # 81110A 주기·폭 정밀 검증 (RAW 파형)
lablive run loop_example --sim -P cycles=2          # 조건문 루프·하위 레시피 조합 템플릿
lablive limits show                                 # 경고/절대 상한 확인
lablive limits init-pin                             # 관리자 PIN 최초 설정/변경
lablive limits set keithley2400 current_A --warn 0.15 --hard 0.5 --operator kim --reason "DUT 정격"
lablive limits log                                  # 상한 변경·경고 확인 감사 로그
lablive runs list                                   # SQLite 회차 목록
lablive runs show latest                            # 최신 회차 상세 및 하위 단계 조회
lablive runs timeline latest                        # 최신 회차의 Studio 실행 타임라인 JSON
lablive runs show latest --workflow-out copy.json   # Studio 실행 당시 그래프를 새 파일에 복사
lablive export latest -o out.xlsx --format xlsx     # 최신 회차(자식 포함) 다중 시트 내보내기
lablive estop --sim                                 # 모의 Hioki의 종료 상태가 미확인이므로 종료 코드 1
```

Studio 회차의 파라미터와 분석값, 원본 표·파형 연결은 [실행 스냅샷 조회](WORKFLOWS.md#실행-스냅샷-조회)를 참고한다. 노드 시각과 버스 점유, 중단 사유는 [읽기 전용 실행 타임라인](WORKFLOWS.md#읽기-전용-실행-타임라인)에서 확인한다.

`lablive runs quality <회차ID> [--flagged]`로 모의 복합 Sweep의 원시값과 품질 판정 근거를 조회한다. [포인트별 품질 조회](WORKFLOWS.md#포인트별-품질-조회)에서 모의 데이터 폴더 지정과 중단 회차 조회 방법을 확인한다.

모의 폴링 비교는 `lablive --home .\sim-data poll-benchmark --sim`으로 실행한다. `lablive --home .\sim-data runs polling <회차ID>`로 저장된 통계를 다시 계산한다. [버스별 시각과 폴링 부하 비교](WORKFLOWS.md#버스별-시각과-폴링-부하-비교)에서 P99와 누락 횟수 계산 기준을 확인한다.

가상 장애 실험은 `lablive --home .\sim-data fault-replay --sim`으로 실행한다. `runs virtual-trace <회차ID> [--point N]`은 포인트별 가상 명령과 응답, 종료 순서를 표시한다. [가상 시계와 장애 재현](WORKFLOWS.md#가상-시계와-장애-재현)에서 전체 조합과 기존 기록 재생 명령을 확인한다.

## 원격 읽기 전용 모니터

측정 PC의 별도 터미널에서 모니터를 실행한다. 측정 프로그램과 모니터가 같은 `lablive.db`를 사용해야 한다. 모니터는 DB를 생성하지 않으므로 먼저 Studio를 한 번 실행한다.

```powershell
# 첫 번째 터미널
lablive --home .\sim-data studio --sim

# 두 번째 터미널
lablive --home .\sim-data monitor --sim
```

기본 접속 주소는 `http://127.0.0.1:8766/`이다. 브라우저에서 이 주소를 열고 터미널에 표시된 토큰을 입력한다. `--home`을 지정하면 그 폴더를 그대로 사용한다. 생략하면 평소 데이터 폴더를 사용하며, `--sim`을 함께 쓰면 그 아래의 `sim` 폴더를 사용한다. 설치판의 명령 형식은 `lablive-cli.exe platform monitor --sim`이다.

### 다른 PC에서 접속

기본 수신 주소는 측정 PC 내부에서만 접속할 수 있다. 다른 PC에서 직접 접속하려면 측정 PC의 IPv4 주소와 인증서 체인 및 개인 키를 지정한다. 아래 예시 주소와 파일 경로는 실제 환경에 맞춰 바꾼다.

```powershell
lablive --home .\sim-data monitor --bind 192.0.2.10 --port 8766 --cert .\cert.pem --key .\key.pem
```

클라이언트가 신뢰하는 인증서에 포함된 호스트 이름이나 IP로 HTTPS 주소를 연다. 기관 내부의 허용된 망에서만 운영한다. 외부 주소에 인증서와 키를 함께 지정하지 않으면 모니터가 시작되지 않는다. 이미 SSH 터널을 사용한다면 모니터의 기본 로컬 주소를 터널로 전달할 수도 있다.

- 시작할 때마다 무작위 토큰을 생성해 터미널에 한 번 표시한다. 운영자가 환경 변수 `LABLIVE_MONITOR_TOKEN`에 공백 없는 ASCII 32자 이상의 무작위 토큰을 지정하면 터미널에 출력하지 않는다. 접속 권한은 토큰 소지자에게 동일하다. 토큰은 URL에 넣지 않는다.
- **연결 해제**는 현재 화면과 브라우저 메모리의 토큰을 지운다. 다른 접속자에게는 영향을 주지 않는다. 전체 접속을 종료하려면 모니터 터미널에서 Ctrl+C를 누른다. 토큰 교체 시 환경 변수도 갱신하거나 해제한 뒤 재시작한다. 측정 프로그램은 계속 실행된다.
- 브라우저는 2초마다 상태를 조회하며 서버는 동일 결과를 최대 0.5초 재사용한다. 조회 실패 시 이전 결과라는 경고를 표시한다. 실행 중 회차를 우선해 최근 12건을 제공한다. 각 회차에는 마지막으로 저장한 표본 또는 시계열의 수치 중 온도·전압·전류·주파수·광 출력·품질 등 지정 필드만 표시한다. 표본 순번은 해당 스트림 또는 시계열 안의 번호다. 큰 표본(65,536자 초과)과 시계열(524,288자 초과)은 수치를 생략한다.
- **실행 중**은 DB에 저장된 상태다. 측정 프로그램이 강제 종료되면 그대로 남을 수 있다. 표본의 출력 상태는 측정 당시 값이며, 종료 확인은 저장된 종료 결과를 요약한다. 장비의 현재 상태는 현장에서 확인한다.
- 데이터 API는 토큰을 `Authorization: Bearer <token>` 헤더에 담은 `GET /api/status`만 지원한다. HTML·CSS·JS는 토큰 없이 열리며 측정 데이터가 들어 있지 않다. 모니터는 장비 플러그인을 로드하지 않고 SQLite를 `mode=ro`와 `query_only`로 연다. 명령 원문, 장비 주소, 작업자, 설정, 오류 원문, 감사 로그를 응답에 포함하지 않는다. 회차 ID와 레시피·스트림 이름에는 민감한 정보를 넣지 않는다. 실행·출력 제어·비상 정지 기능은 제공하지 않는다.

## 연구실 검증 도구

`lablive verify`는 전체 버스를 검색하지 않는다. `--sim`은 내장 모의 장비를, `--live`는 현재 데이터 폴더의 `bench.yaml`에서 지정한 별칭만 사용한다. 사용자 드라이버를 로드하지 않는다. 기본 검사는 식별 응답과 지원하는 출력 상태만 조회한다.

```powershell
lablive verify --sim
lablive verify --sim --device pulser --off
lablive bench show
lablive verify --live --device smu --device pulser
```

현장에서는 다른 실행과 장비 점유가 겹치지 않는지, 별칭·주소·실물 매핑이 맞는지 먼저 확인한다. Hioki 3532-50과 Newport 1936-R 등 일련번호를 판독하지 못하는 장비는 아래의 수동 ID 등록이 필요하다.

**출력 변경 시험**은 현장에서 출력 차단이 허용된 장비 한 대에 한해 `lablive verify --live --device smu --off`처럼 별도로 실행한다. Keithley 2400은 출력 하나, 81110A는 두 채널 모두에 OFF를 보내고 다시 조회한다. ON이나 설정값 변경은 수행하지 않는다. 이 시험은 활성 워크플로우 ESTOP이나 드라이버의 전체 안전 종료 절차를 실행하지 않는다.

- `PASS`는 지원하는 검사 통과다. 전력계·오실로스코프는 출력 판정이 적용되지 않아 `N/A`로 표시한다. 3532-50의 출력 차단은 확인할 수 없어 `UNVERIFIED`로 남긴다.
- 기본 조회에서 출력 ON을 발견하면 `FAIL`로 보고하며 자동으로 끄지 않는다. 전송 오류나 모델 불일치도 실패다. 종료 코드는 전체 통과 0, 실패·미확인·잔여 워커 1, 잘못된 대상 지정 2다.
- 데이터 폴더의 `verification` 또는 `--out`으로 지정한 경로 아래에 실행별로 `report.json`과 `summary.csv`를 만든다. JSON에는 주소·일련번호를 포함할 수 있는 응답 원문, 명령별 상대 시각과 소요 시간, 타임아웃 설정, 남은 워커가 들어간다. 외부 공유 전 민감한 값을 가린다.
- `off_query_ms`는 OFF 요청부터 상태 응답까지의 소프트웨어 경과 시간이다. 실제 전기적 차단 시각은 별도 계측이 필요하다. 워커 종료만으로 운영체제나 VISA 세션 해제를 입증할 수 없다.

## 실패하거나 중단된 회차 조회

장비 연결 단계에서 실패하면 안전 종료 대상에 등록된 장비가 한 대 이상일 때만 회차를 남긴다. 종료 DB 기록에 실패하면 회차 ID와 오류를 경고 로그에 남긴다. 이때 이미 저장한 측정값은 조회할 수 있지만 DB 상태가 `running`으로 남을 수 있다. Studio는 DB 기록 전에 장비별 종료 상태를 표시한다.

실패(`failed`)와 중단(`aborted`) 로그에서 회차 ID를 확인한다. GUI의 데이터 탐색 탭에서 회차를 선택하면 요약을 볼 수 있다. 완료한 표와 파형은 기존 이름으로, 확정 전 측정값은 `partial_`로 시작하는 표로 표시한다. 하위 레시피 오류는 상위 회차의 `failed_child`에서 해당 회차를 찾는다.

```powershell
lablive runs list
lablive runs show <회차ID>
lablive export <회차ID> -o partial.xlsx --format xlsx
```

요약의 `last_saved`는 마지막으로 저장된 항목의 종류·이름·행 수(파형은 점 수)·시각을 나타낸다. Studio의 `failure`는 실패한 그룹 경로와 해당하는 경우 노드 ID, 스텝, 노드 실행 횟수, 반복 변수와 원인을 담는다. `shutdown`은 장비를 소유한 상위 회차에서 별칭별로 기록한다. `verified_off`만 OFF 확인이며 `unverified`와 `failed`는 미확인, `passive`는 출력 없음이다.

DB 조회는 장비를 열지 않는다. 사용자가 배선·시료 이력·장비 상태를 확인한 뒤 다시 실행하면 새 ID로 처음부터 시작한다. 강제 종료로 최종 기록이 없는 회차는 `running`으로 남을 수 있다. 이 상태만으로 실제 출력 상태를 판단할 수 없다.

사용자 레시피에서는 측정 직후 `ctx.emit(topic, record)`을 호출하면 화면 전달 전에 SQLite에 저장된다. 표시 없이 저장하려면 `ctx.checkpoint(name, record)` 또는 `ctx.series_buffer(name, columns)`의 `append(row)`와 `save()`를 사용한다. 최종 표를 `ctx.add_series`로 저장할 때 같은 이름의 임시 행을 대체한다. 표시 주제와 표 이름이 다르면 `emit`에 `stream=표이름`을 지정한다. 정상 완료 시 임시 행은 정리되므로 최종 결과는 별도로 저장한다. 레시피 내부 변수에만 남은 값은 복구되지 않는다.

## 다중 사용자 장비 예약

같은 PC의 모든 사용자가 같은 로컬 데이터 폴더를 `--home`으로 지정하고 그 안의 `bench.yaml`과 `reservations.db`를 공유한다. 폴더에 읽기·쓰기 권한이 필요하다. 모의 장비와 실장비는 예약이 분리된다. 다른 폴더, 다른 PC, LabLive를 거치지 않는 프로그램의 접근은 감지하지 못한다.

PowerShell에서 모의 온도 제어기를 예약한 후 같은 창에서 Studio를 실행한다. 온도 안정화 프리셋 사용을 마치고 Studio를 닫은 뒤 예약을 취소한다.

```powershell
$booking = lablive --home .\sim-data reserve create --sim --operator alice --device sim_temperature --minutes 30 | ConvertFrom-Json
$env:LABLIVE_RESERVATION_TOKEN = $booking.token
lablive --home .\sim-data reserve list --sim
lablive --home .\sim-data studio --sim
lablive --home .\sim-data reserve cancel $booking.id --sim
$env:LABLIVE_RESERVATION_TOKEN = $null
```

- `--device smu --device lcr`처럼 벤치 별칭을 반복하면 한 예약으로 묶는다. 하나라도 시간이 겹치면 전체 요청이 거부된다. 실장비는 공유 벤치 폴더에서 `--sim`을 생략한다.
- 시작은 기본 현재 시각이고 기간은 기본 60분이다. `--start 2027-01-02T09:00:00+09:00`처럼 지정할 수 있다. 시간대를 생략하면 PC의 현지 시각으로 해석하고 결과는 UTC로 표시한다. 앞 예약의 종료 시각부터 다음 예약을 시작할 수 있다.
- `--operator`는 표시 이름이다. 실행과 취소 권한은 생성할 때만 출력되는 토큰으로 확인한다. DB에는 토큰의 해시를 저장한다. 토큰을 공유하지 말고 CLI·GUI·Studio를 시작하기 전에 환경 변수로 전달한다. 한 실행에서 필요한 장비는 함께 예약한다. 이 기능은 데이터 폴더를 신뢰하는 사용자 간 조율용이다.
- 목록에는 향후 예약(`scheduled`), 현재 예약(`reserved`), 실행 점유(`in_use`)가 별도로 표시된다. 현재 예약과 실행 점유가 없으면 예약 없이도 실행할 수 있다. 예약 시작 시 자동 실행하거나 기존 측정을 강제 종료하지 않는다.
- 실행 중에는 같은 토큰으로도 중복 연결할 수 없다. 예약 만료·취소 후에도 연결과 통신 워커가 종료될 때까지 점유가 유지된다. 다음 사용자는 점유가 해제된 후 다시 실행한다.
- 비정상 종료된 로컬 프로세스의 점유는 다음 조회나 점유 검사에서 정리한다. Windows에서는 PID와 프로세스 생성 시각을 함께 비교해 재부팅 등으로 PID가 재사용된 경우도 구분한다. 기존 DB는 자동으로 갱신한다. 생성 시각이 없는 이전 점유 기록이나 접근 권한 제한으로 확인할 수 없는 프로세스는 종료를 확인할 때까지 점유를 유지한다. 장비 재사용 전 실제 출력 상태를 직접 확인한다.
- 일반 탐색은 점유 중인 주소를 건너뛰며 `verify`도 점유 검사를 받는다. **비상 정지(`estop`)는 예약과 무관하게 동작한다.**

### ESTOP 결과 읽기

실행 중인 Studio나 GUI의 ESTOP은 해당 실행에 중단을 요청하고 대기 명령과 수동 ON을 차단한다. 이미 진행 중인 통신은 완료 또는 시간 초과까지 기다릴 수 있다. **별도 CLI는 다른 프로세스의 실행 중단이나 재출력 방지를 보장하지 않는다.** 실행한 화면에서 중단 상태와 장비 전면 패널을 확인한다.

`lablive estop`의 종료 코드 0은 감지한 출력 대상이 한 대 이상이고 모두 OFF가 확인됐으며 검색·점유 확인·기록 오류 및 알려진 외부 출력 점유가 없다는 뜻이다. 대상 0건, 일부 실패, 활성 대상 누락, 외부 실행 중단 미확인 등은 코드 1과 사유를 표시한다. 측정 전용으로 식별된 장비와 향후 예약은 출력 대상에서 제외한다. 점유 정보는 같은 데이터 폴더의 동일 모의·실장비 구분 안에서 조회하므로 다른 폴더나 다른 PC의 실행까지 확인할 수 없다.

감사 로그의 `estop` 항목은 `scope=device_off`, 대상 수, 장비별 주소·상태와 미확인 사유를 기록한다. 감사 저장소에 문제가 있어도 OFF를 먼저 시도하고 결과와 기록 실패를 화면에 표시한다.

### 비정상 종료 후 Windows 점유 확인

1. 비정상 종료 시 `safe_off()`가 실행되지 않았을 수 있다. 점유가 사라져도 출력 종료를 보장하지 않는다. 현장 안전 절차에 따라 장비 전면 패널에서 실제 출력 상태를 확인하고 안전한 상태로 전환한 뒤 측정을 재개한다.
2. 기존 실행과 같은 데이터 폴더에서 `lablive --home C:\LabLiveData reserve list`를 실행한다. 경로는 실제 공유 폴더로 바꾸고 모의 실행에는 끝에 `--sim`을 붙인다. 목록을 조회하면 종료가 확인되거나 생성 시각이 달라진 프로세스의 점유가 자동으로 정리된다.
3. 남은 `in_use` 항목의 주소, 예약자 또는 실행자, `pid`, `process_check`를 확인한다. 실행자와 해당 PC의 운영자가 함께 확인한다.

| `process_check` | 의미와 조치 |
| --- | --- |
| `matched` | 기록한 PID와 생성 시각이 일치한다. 실행자가 측정을 정상 종료하고 연결 정리가 끝난 뒤 다시 조회한다. |
| `unverified` | 생성 시각을 확인할 수 없다. Windows에서 동기화 권한이 거부되면 조회 권한만으로 재시도한다. 계속 확인되지 않으면 해당 프로세스를 조회할 수 있는 계정에서 같은 폴더를 다시 조회한다. |
| `no_creation_time` | 기존 기록에 생성 시각이 없다. PID만으로는 재사용 여부를 구분할 수 없다. 해당 PID가 사라진 뒤 다시 조회한다. |

여전히 점유가 남으면 장비 사용을 보류하고 담당 운영자에게 점유 ID와 PID를 전달한다. PID만 보고 다른 프로세스를 종료하거나 공유 DB를 삭제하지 않는다. `reserve cancel`은 예약만 취소한다. 실행 중인 연결의 보호를 위해 강제 해제 명령은 제공하지 않는다.

## 장비 ID와 실행 전 점유 검사

별칭은 레시피에서 장비를 부르는 이름이고 주소는 연결 경로다. 한 실행에서 같은 물리 장비를 다른 주소나 별칭으로 두 번 열려고 하면 측정을 시작하지 않는다. 같은 역할의 후보가 여러 대라면 벤치에 별칭별 주소를 지정하거나 Studio 노드에서 주소를 선택한다.

2400, 81110A, DSO6104A는 연결 시 `*IDN?`의 모델과 일련번호를 확인한다. 회차의 `instruments`에는 연결 주소와 별도로 `physical_id`를 기록한다. 인식된 일련번호는 모델과 함께 해시한 값으로 기록한다. 수동 ID가 달라도 같은 일련번호의 중복 사용은 차단한다.

일련번호를 확인할 수 없는 장비는 실물과 배선을 대조해 사용자 지정 ID를 등록한다. 3532-50과 Newport 1936-R도 이 절차를 따른다. 같은 본체의 여러 주소에는 같은 ID를, 별도 본체에는 서로 다른 ID를 입력한다. 장비 교체나 배선 변경 후에는 다시 확인한다. GUI의 벤치 탭에서 **확인한 장비 ID**를 입력하고 **추가/수정** 후 **bench.yaml 저장**을 누른다. CLI로도 등록할 수 있다.

```powershell
lablive bench set lcr hioki3532 GPIB0::1::INSTR --physical-id LCR-A
```

모의 장비는 신뢰할 일련번호와 수동 ID가 모두 없으면 모의 주소로 구분한다. 연결 전에는 정규화한 주소, 등록한 수동 ID와 이전에 확인한 일련번호로 예약과 실행 점유를 검사한다. 처음 보는 주소는 연결 후 식별 응답을 받아야 다른 주소의 장비와 동일한지 확인할 수 있다. 이때 중복이 확인되면 측정을 시작하지 않는다.

Studio에서는 같은 병렬 스텝에서 한 장비에 설정을 쓰는 노드를 서로 다른 스텝으로 분리한다. 드라이버 YAML에 `independent_channels: true`를 명시하고 각 모드가 서로 다른 양의 정수 `channel`을 지정한 경우에만 별도 채널 쓰기를 허용한다. 기본값은 비활성이다. 채널 선택만 가능하고 설정이나 출력이 본체 전체에 적용되는 장비에는 활성화하지 않는다.
