# Antigravity 개발 인계

2027-01-02 · 기준 `5d0e29e` + 작업 트리 · **03 ESTOP 모의 검증 완료. 전체 351/351 통과(114.274초), 실패·오류·건너뜀 0건. 다음은 04 장비 명령 실패를 측정 결과에 반영하는 작업이다.**

CLI·GUI·Studio가 출력 대상 수와 장비별 OFF 확인 결과를 공유한다. 대상 0건과 부분 실패는 코드 1이다. Hold 복원 중 ESTOP 시 ON 호출 0건을 확인했다. 별도 프로세스 시험에서 외부 점유 4대 중 측정 전용 3대를 제외하고 2400의 OFF 확인과 외부 실행 중단 미확인을 함께 기록했다. **별도 CLI로 다른 프로세스의 재출력을 막을 수 없다.** [03 종료 기록](LABLIVE_0.10.0_CHECKLIST.md)과 [모의 지연 시험](SAFETY.md) 참조. 실장비·설치판 미검증, 출시 보류.

**02 검토 반영 기록**

2027-01-01 · 기준 `3f7959a` + 작업 트리 · **02 검토 반영 후 전체 331/331 통과(106.012초), 실패·오류·건너뜀 0건. 다음은 03 ESTOP의 성공 조건과 재출력 방지다.**

02 전용 회귀 18건. LED 정지·고장 후 상태바와 그래프·저장 PNG에 OFF 미확인이 유지된다. 2400의 조회 미지원 재시도와 마지막 재연결을 없애고 RunTab·Studio의 실패·중단 표시, 노드 배지 강조와 속도 시험의 복원 오류 로그를 보완했다. 모의 LED 자체 시험은 첫 실행에서 정상 펄스 4개로 기준 5개 미달, 단독 재실행에서 6개로 17/17 통과했다. 편차 원인은 미확정이다. [02 검토 기록](LABLIVE_0.10.0_CHECKLIST.md) 참조. 실장비·설치판 미검증, 출시 보류.

**02 최초 검증 기록**

2027-01-01 · 기준 `3f7959a` + 작업 트리 · **02 출력 OFF 판정 통일 모의 검증 완료. 전체 325/325 통과(88.563초), 실패·오류·건너뜀 0건. 다음은 03 ESTOP의 성공 조건과 재출력 방지다.**

모의 2400·81110A와 기존 LED가 `BAD_REPLY_10`을 OFF로 오인한 문제를 수정했다. 81110A는 두 채널 OFF를 시도하고 각각 확인한다. 실패·미확인과 출력 없는 장비를 구분하며, 회차의 측정 상태와 최종 종료 결과는 별도로 보존한다. `tests/test_output_state.py` 12건, Studio 모의 표시와 LED 자체 시험 통과. [안전 판정 기준](SAFETY.md) 및 [02 종료 기록](LABLIVE_0.10.0_CHECKLIST.md) 참조. 설치판·실장비 미검증, 출시 보류.

**01 종료 당시 기록**

2027-01-01 · 기준 `79aeb13` + 작업 트리 · **01 잔여 검토 반영. 전체 모의 회귀 313/313 통과(93.151초), 실패·오류·건너뜀 0건. 다음은 02 출력 OFF 판정 통일이다.**

01 전용 테스트 총 22건. 단독 실행에서 필수 역할의 드라이버가 유일하면 자동 탐색 전에 상한을 검사한다. 선택 장비나 복수 후보는 매핑 결과로 판단한다. 대화형 승인은 장비 열기 전에 받으며 승인 이후 변경된 경고는 차단한다. Studio 지연 검사의 상태 콜백과 반복문 밖 장비 노드의 실행 직전 상한·승인 재검사를 확인했다. [01 잔여 검토 기록](LABLIVE_0.10.0_CHECKLIST.md) 참조. 실장비와 설치판은 미검증이며 출시 보류.

**이전 검토 기록**

2026-12-31 · 기준 `79aeb13` + 작업 트리 · **01 검토 반영 후 전체 308/308 통과(97.940초), 실패·오류·건너뜀 0건. 다음은 02 출력 OFF 판정 통일이다.**

01 검토에서 7건을 더해 전용 테스트는 총 17건이다. Studio는 전체 필수 역할을 기준으로 선택 장비를 검사한다. 독립 실행과 드라이버 후보가 여러 개인 Studio 노드는 매핑 후 열기 전에 검사한다. 경고 승인 재시도, instrument/source 회차 및 감사 기록, 런타임 안전 예외 타입, 하위 호출의 동일 범위 승인과 범위 변경 차단을 확인했다. 임시 홈의 `loop_example --sim --ack-warnings`에서 210 mA dark/light 두 단계가 완료됐다.

**01 최초 검증 기록 (301/301, 83.792초)**

`tests/test_recipe_limits.py` 10건을 추가했다. 모의 2400 상한 1 mA에서 2 mA 한 점 요청 시 설정/ON은 수정 전 source 2/1, instrument와 독립 레시피 각 0/0이었다. 수정 후 세 경로 모두 0/0이다. 동적 값·For 두 번째 반복·하위 호출·수동 변경·경고 범위·비정상 입력과 정상/실패/중단을 검증했다. [01 종료 기록](LABLIVE_0.10.0_CHECKLIST.md) 참조. 00 사본은 유지했고 실장비·설치판은 검증하지 않았다. 출시 보류.

**00 종료 당시 기록**

2026-12-31 · 기준 커밋 `5880aa5` + 작업 트리 · **0.10.0 `00` 기준선 확보 완료. 기존 290건에 비식별 사본 검사 1건을 추가한 전체 모의 회귀 291/291 통과 (93.915초). 다음은 `01`(레시피 노드의 안전 상한 우회 차단)이다. AI 실험 설계는 0.10.0 출시 범위에서 제외(12단계 이관)하고 ntfy는 보류한다.**

[00 · 기준선 확보](LABLIVE_0.10.0_CHECKLIST.md) 참조. `main` @ `5880aa5`(기록 전 작업 트리 깨끗함), Windows 11 10.0.26300 x64, `.venv` Python 3.13.7, lablive 0.9.0b8, PySide6-Essentials 6.12.1(shiboken6 6.12.1), pyqtgraph 0.14.0, numpy 2.5.5, matplotlib 3.11.2, pyserial 3.5, pyvisa 1.16.2, PyYAML 6.0.5, openpyxl 3.1.5, jsonschema 4.26.0을 확인했고 `lablive.core.studio` import가 정상 동작한다. `tests/test_*.py` 25개 모듈에서 수집 누락·import 오류 0건을 확인하고 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 실행 결과 290건 수집 / 290 통과 / 0 실패 / 0 오류 / 0 건너뜀 (92.259초)였다. [비식별 사본](upgrade-0.9.0b8/)의 로드와 모의 표본 553개 보존은 `test_upgrade_copy`로 확인했다. 설치판 업그레이드는 09에서 별도 검증한다.

[다중 사용자 장비 예약](PLATFORM.md#다중-사용자-장비-예약)과 `tests/test_reservations.py` 16건 참조. 같은 PC의 공용 데이터 폴더에서 예약 경쟁, 별도 프로세스 간 점유 차단과 비정상 종료 후 회수, 예약 만료 중 측정 유지, 워커 종료 지연, 모의 비상 정지를 확인했다. Studio `--sim`에서 토큰이 없으면 회차 생성 전에 차단됐고, 토큰을 설정하면 온도 제어기가 실행 중 `in_use`, 종료 시 `verified_off`로 확인되고 예약만 남았다. Windows 생성 시각 기록과 PID 재사용 모의, 기존 DB 갱신, 직접 연결 실패 시 새 점유만 회수, 예약 CLI 저장소 오류 처리를 확인했다. 기본 홈에 쓰지 못하도록 설정한 상태에서 검증 관련 9건이 각자 임시 홈을 사용하고 설정을 복원했다. `test_windows_access_denied_retries_query_only_and_keeps_unknown_owner`로 접근 거부 시 조회 권한 재시도와 점유 보호를 확인했다. Windows 모의 점유 프로세스를 `os._exit(42)`로 종료한 뒤 첫 CLI 조회에서 점유가 회수됐다. [비정상 종료 후 Windows 점유 확인](PLATFORM.md#비정상-종료-후-windows-점유-확인) 참조. 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 290건 통과 (81.306초). 다중 PC는 지원 범위 밖이다. 실제 재부팅과 별도 Windows 사용자 계정의 접근 권한과 실장비의 복수 주소 식별·종료는 현장 검증 대상이다.

[원격 읽기 전용 모니터](PLATFORM.md#원격-읽기-전용-모니터)와 `tests/test_monitor.py` 10건 참조. `test_ctrl_c_closes_monitor_cleanly`에서 Ctrl+C 모의 시 종료 코드 0과 소켓 정리를 확인했다. Edge에서 시작 시각이 null·숫자·누락인 회차도 표시됐다. 별도 CLI가 기존 DB의 최근 12개 회차와 수치 표본을 조회한다. 제어 요청 거부, 명령·플러그인·쓰기 경로 미호출, 인증 실패와 DB 오류 후 복구를 확인했다. 로컬 HTTPS에서 모의 온도 표본 갱신과 완료·종료 확인 상태를 조회했고, 헤드리스 Edge에서 토큰 로그인 후 회차 ID와 수치 표시를 확인했다. 보완 전 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 273건 수집·통과, 실패·오류·건너뜀 0건 (83.673초). 별도 PC의 접속·기관 인증서·방화벽, Windows 설치판과 실장비 검증은 남아 있다.

[가상 시계와 장애 재현](WORKFLOWS.md#가상-시계와-장애-재현)과 `tests/test_fault_replay.py` 7건 참조. `fault-replay --sim --full --at 251`로 공유 버스 대기 502 ms, 응답 누락·손상, 온도 이탈 1건, 분석기 중단을 검증했다. 실패·중단 회차는 각 250점을 보존했다. 정상과 새 회차의 25,272점에서 키 누락·추가·중복 0건, 동일 정상 기록 재생 시 모든 시계열 일치를 확인했다. 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 264건 통과 (91.677초). 전용 가상 회차만 재생한다. 실장비 로그 변환·물리 출력 종료·실제 분석기 프로세스 종료는 미검증이다.

[버스별 시각과 폴링 부하 비교](WORKFLOWS.md#버스별-시각과-폴링-부하-비교)와 `tests/test_poll_benchmark.py` 5건 참조. 모의 SMU 두 대와 온도 제어기에서 100 ms 주기 1,000구간을 비교했다. 센서별 누락은 후처리 부하를 끄면 447회, 연속 RMS 계산을 켜면 926회였다. 세 센서를 순회한 뒤 한 주기를 기다리며 저장·전달 중에도 지연된다. 후속 성능 개선 시 표본 저장 완료와 출력 차단 순서를 유지하면서 두 구간을 분리 측정한다. Studio `--sim` 타임라인의 GPIB0 검색, 버스 시각 5개, 감시와 부하 상세를 확인했다. 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 257건 통과 (86.284초). 실장비 전송 시각·응답 지연·출력 차단은 현장 검증 대상이다.

[모의 광어드미턴스 복합 Sweep](WORKFLOWS.md#모의-광어드미턴스-복합-sweep)과 `tests/test_admittance.py` 5건 참조. Studio `--sim`에서 안정화 2회와 80점 저장, 온도 제어기 verified_off를 확인했다. 정상 48점, 컴플라이언스만 16점, 과부하만 12점, 두 조건 동시 4점이었다. 온도 이탈 주입으로 세 플래그의 동시 기록과 다음 표본의 재판정을 확인했다. `runs quality <회차ID> --flagged`로 원시값과 근거를 조회한다. 별도 모의 실행에서 250점 중단 회차 보존 후 새 회차 25,272점의 누락·추가·중복이 모두 0건이었다 (146.873초). 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 252건 통과 (71.671초). 조명·바이어스·전기 응답은 모의 모델이며 실장비 보호 동작과 판정 기준은 미검증이다.

[모의 온도 제어와 안정화](WORKFLOWS.md#모의-온도-제어와-안정화)와 `tests/test_temperature.py` 9건 참조. `test_temperature_role_registered`와 `test_direct_safe_off_bus_failure`로 역할 등록, 직접 종료 호출 중 버스 예외 시 failed 기록과 재시도 성공을 확인했다. Studio `--sim`에서 25°C부터 30°C와 27°C를 차례로 설정해 두 번의 CONDITION_MET, 판독값 29.996°C와 27.006°C, 온도 제어기 verified_off를 확인했다. 미리보기는 For target을 표시하고 안정화 센서에는 temp_c만 노출한다. 모의 하드웨어 트리거 미지원과 소프트웨어 명령 UTC를 따로 기록한다. 시간 초과·사용자 중단 시 부분 표본 보존과 후속 판독 차단을 검증했다. Studio 대기 중 ESTOP에서도 partial_stage만 남고 온도 제어기는 verified_off였다. 추가 탐색된 모의 HIOKI 3532는 unverified이므로 전체 ESTOP 감사 기록은 ok=false였다. 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 247건 수집·통과 (76.925초). 실장비 연결과 온도 응답, 하드웨어 트리거, 실제 출력 종료는 미검증이다.

[워크플로우 코드 구성](WORKFLOWS.md#워크플로우-코드-구성)과 `tests/test_flow_contract.py` 2건 참조. 기존 `lablive.core.flow` 경로를 유지하고 구현을 7개 모듈로 분리했다. 함수·메서드 82개 시그니처와 내장 그래프 8개의 직렬화 및 일반·하이브리드 계획이 이전과 일치했다. Studio `--sim`에서 Hold → Wait Until → 후속 노드의 CONDITION_MET, 예비 I–V → PASS → Sweep과 모의 장비 verified_off를 확인했다. 버스 해제 신호가 후처리 Hold 판독을 앞당기던 문제는 수식에 35 ms 지연을 넣은 분광 프리셋으로 재현했다. 수정 후 3회 통과, `test_postprocess_bus_release_does_not_trigger_early_hold_read` 추가. 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 238건 수집·통과, 실패·오류·건너뜀 0건 (74.518초). 실장비 검증은 남아 있다.

[읽기 전용 실행 타임라인](WORKFLOWS.md#읽기-전용-실행-타임라인)과 `tests/test_timeline.py` 9건, `test_fresh_polls_and_group_remap` 참조. Studio `--sim`에서 실행 중 버튼 비활성화, 종료 후 실행 로그 옆 버튼, 예비 I–V → 판정 → Sweep의 개요 7건과 버스 필터 65건을 확인했다. `lablive runs timeline <회차ID>`로도 조회한다. 성공한 버스·폴링·스트림 세부 기록은 합계 최근 20,000건까지 남긴다. 종료 이벤트 누락 표시와 손상된 JSON 조회 후 정상 화면 복구를 확인했다. 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 235건 수집·통과, 실패·오류·건너뜀 0건 (76.920초). 실장비 버스 지연, 기록 부하와 실제 출력 종료는 현장 검증 대상이다.

[스텝 원본과 후처리 그룹](WORKFLOWS.md#스텝-원본과-후처리-그룹)과 `tests/test_http_analysis.py`의 `test_postprocess_*` 7건 참조. Studio `--sim`에서 공개 예제의 Math를 별도 그룹으로 옮겨 미리보기 표시, `raw_pause`와 10 ms 결과, JSON 재저장 일치를 확인했다. 원본 저장 실패 시 분석 차단, HTTP 실패 뒤 원본 재조회, 분석 중 Hold 폴링과 감시 오류, 사용자 중단·ESTOP, 폴링 종료 후 다음 출력을 검증했다. 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 226건 수집·통과, 실패·오류·건너뜀 0건 (47.862초). 실장비 통신과 실제 출력 종료는 미검증이다.

[실행 스냅샷 조회](WORKFLOWS.md#실행-스냅샷-조회)와 `tests/test_workflow_snapshot.py` 7건 참조. Studio `--sim` 공개 예제의 그래프 일치, 원본 `raw_pause`와 10 ms 결과를 확인했다. 라이브러리 갱신 후 조회, 사용자 드라이버 버전, 실패 시 130건 보존, 분석값 중간 저장 오류 시 측정 유지·종료 재시도·누락 표시, 레시피 표·파형 연결과 플러그인 없는 JSON 복사를 검증했다. HTTP 분석값과 실시간 변경 기록도 확인했다. 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 219건 수집·통과, 실패·오류·건너뜀 0건 (67.413초). 실장비 미검증.

[워크플로우 JSON 형식 v1](WORKFLOWS.md#워크플로우-json-형식-v1)의 공개 스키마, 내장 모드 20개·레시피 10개 목록, 외부 작성 예제를 추가했다. Studio `--sim`에서 예제를 열고 10 ms 결과와 재저장 후 동일성을 확인했다. `tests/test_workflow_format.py` 6건 통과. 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 212건 수집·통과, 실패·오류·건너뜀 0건 (61.351초). wheel의 스키마 원본 일치와 jsonschema 의존성 선언을 확인했다. Windows 설치 파일 빌드와 실장비 검증은 진행하지 않았다.

Studio `--sim`에서 Keithley 2400 예비 I–V 역할을 시험용 모의 SMU 플러그인으로 변경했다. 이전 주소 초기화 후 `volts`·`amps`를 기존 출력에 연결하고 For 2회 모두 If PASS와 후속 Sweep 완료를 확인했다. [재연결 절차](WORKFLOWS.md#다른-제조사-장비로-역할-재연결)와 `tests/test_role_rebinding.py` 8건 참조. 빈 YAML 메타데이터 상속, 일반 장비 배열 참조 차단, 출력 매핑 제약과 정상 종료 후 원본 필드 보존을 검증했다. 실장비 및 타 제조사 실제 통신은 미검증이다. 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 206건 수집·통과, 실패·오류·건너뜀 0건 (61.639초).

Studio `--sim`에서 400~800 nm 21점을 완주했다. `test_spectral_preset_matches_recipe_and_skips_zero_power`로 레시피와 유효 표본을 대조했다. 차광 해제는 수동이며 실장비 미검증이다. [모의 실행 절차](WORKFLOWS.md#분광-응답도-프리셋-모의-실행)

Studio `--sim`에서 그룹 모드 전환을 확인했다. `test_branch_blocks_dynamic_sweep`에서 모의 분석값으로 PASS·FAIL·PENDING에 따른 Sweep 호출 여부를 확인했다. 실제 V* 탐색 알고리즘과 실장비 동작은 검증하지 않았다. [분기 사용법](WORKFLOWS.md#적응형-측정과-재현성)

집에서는 모의 장비로 P0부터 P2까지 개발한다. 실장비 검색·연결·출력 명령은 실행하지 않는다. 첫 연구실 방문에서 P0부터 검증하고 결과를 집에서 재현할 테스트에 반영한다. 방문 전에도 독립적인 P1·P2 작업은 진행할 수 있다.

## 완료된 P0 모의 구현·검증

| 커밋 | 내용 | 주요 테스트 |
| --- | --- | --- |
| `36acee2` | ESTOP 취소·래치, 활성 워크플로우/레시피·공유 버스 직렬 종료, `close()`/`submit()` 대기자 정리, `verified_off`/`unverified`/`failed`/`passive` 상태 구분 및 Studio 미확인 유지 | `tests/test_bus_estop.py`, `test_studio_rebuild_preserves_unverified_output` |
| `ee726a8` | 물리 장비 식별(`*IDN?` 지문·수동 `physical_id`), 중복 주소·일련번호·수동 ID 차단, 동일 스텝 충돌 노드 표시 및 `independent_channels` 제어 | `tests/test_identity.py` |
| `642a0d1` | `run_samples` 트랜잭션 기반 부분 데이터 보존, `SeriesBuffer`, 실패 그룹 경로·종료 결과 기록, `guard_cleanup` 예외 격리 및 `BEGIN IMMEDIATE` 쓰기 일관성 | `tests/test_partial_runs.py` |
| `b840b65` | 대상 지정 진단 CLI `lablive verify` (`report.json`/`summary.csv`, 잔여 워커 보고), 커밋 후 격리 호출 `LabStore(on_failure=...)` 확장 지점 | `tests/test_verify.py` |
| `c614af1` | Newport 1936-R 전원 투입 직후 `ECHO 1` 응답 시 `Driver.idn()`에서 `echo_off()` 후 재조회하도록 자동 복구 | `test_newport1936_idn_recovers_from_echo_on` |
| `19b06db` | NEO Chromex 250is 드라이버(`QM` 프레이밍, 영구/보정 명령 차단, 0 nm 미이동 `passive` 안전 종료), FT2232H 전용 탐색, `SIM-MONO`, Studio 모드 3종, `spectral_responsivity` 레시피·프리셋 | `tests/test_chromex.py` |

전체 모의 회귀 검증은 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v`로 실행했다. 177건 수집 / 177 통과 / 0 실패 / 0 오류 / 0 건너뜀 (`31.753s`). 초기 표본 전송 후 Hold 등록이 수동 OFF를 ON으로 덮어쓰던 경합을 재현해 수정했다. 장비별로 토글과 등록을 직렬화하고 복원 설정을 보존한다. `test_dual_keithley2400_independent_addresses_and_toggles` 10회 연속 통과. Keithley 2400 설정 중 OFF가 먼저 완료된 경우에는 ON 명령을 차단하고 해당 실행을 실패 처리한다. 1차 현장 실장비 검증 결과와 잔여 미검증 범위는 [안전 검증](SAFETY.md)에 있다.

## 다음 세션에서 할 일

**[체크리스트](LABLIVE_0.10.0_CHECKLIST.md) 04부터 진행한다.** 장비 명령의 반환 규약을 확인하고 모의 장비의 첫 설정 실패부터 재현한다. 00 사본의 기본 상한은 그대로 보존한다.

1. 저장소 루트에서 `git status --short --branch`와 `git log -1 --oneline`으로 로컬 변경과 기준 버전을 확인한다.
2. **연구실 현장 검증 (1차 완료, 잔여 대기)**:
   - 1차 완료: 6대 읽기 전용 확인, `smu`/`pulser` ON→OFF 및 `smu2` OFF→OFF 확인, Hioki 3532-50 `UNVERIFIED UNKNOWN` 정상 기준선, 빈 주소·전원 OFF `VI_ERROR_NLISTENERS` 안전 실패, Newport 1936-R `ECHO 1` 수정(`c614af1`). 세부 기록은 [안전 검증](SAFETY.md).
   - 잔여 대기: 워크플로우 실행 중 실장비 ESTOP, 출력 장비(`smu`/`smu2`/`pulser`)의 실제 전기적 차단 파형 계측, 현장 재시작 절차 확인. Chromex 통신·분광 응답 통합은 모의 검증만 완료.
3. **집에서 이어갈 구현**:
   - P1 [HTTP 외부 분석](WORKFLOWS.md#외부-분석-노드와-ipc) 완료. `tests/test_http_analysis.py` 9건 통과. 손상된 HTTP 설정은 복구 방법을 선택해 적용하기 전까지 원본을 보존한다. Studio `--sim`에서 별도 프로세스 `extras/iv_analyzer.py`와 연결해 기본 모의 입력 FAIL과 고정 표본 4개 PASS → 0.4~0.6 V 5점 Sweep을 확인했다. 강제 종료·늦은 응답·ESTOP·잘못된 결과에서 후속 출력 0건. 실제 시료의 V* 기준과 실장비는 미검증. 전체 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v` 198건 수집·통과, 실패·오류·건너뜀 0건 (47.682초).
   - P1 동적 장비 파라미터 검증 완료. `tests/test_dynamic_parameters.py` 15건 통과. Hioki Spot의 주파수·레벨·횟수 검사, 동적 설정의 미사용 기본값 제외, Hioki·Agilent 출력 단위를 보강했다. Studio `--sim`에서 동적 Sweep을 DC Hold로 전환한 뒤 이전 바인딩 없이 실행 완료를 확인했다. Studio `--sim`에서 예비 측정 전압 절댓값 5 V를 기준으로 4.90~5.10 V 5점 구간을 계산하고 SQLite의 `summary.applied_params`에서 입력·설정·완료 상태를 확인했다. [동적 설정 예시](WORKFLOWS.md#동적-장비-파라미터-사용법) 참조. 판정 실패·데이터 부족 시 분기와 출력 차단은 모의 검증했다. 실장비 미검증.
   - P1 공통 변수 참조 모의 검증 완료. `lablive/core/variables.py`의 `RunVariables`와 `lablive/core/references.py`의 `ReferencePlan`을 다음 단계에서도 사용한다. `tests/test_variables.py` 15건 통과. 마지막 표본 기준으로 값과 오류를 함께 확정하며 취소 기록과 공유 상태 잠금을 검증했다. Studio `--sim`에서 병렬 입력 a·b → Math → 후속 노드 실행과 While 종료, SQLite 계획의 입력 ID를 확인했다. 암전류·파장별 응답도와 EQE는 고정 모의 표본으로 검증했다. HTTP 모의 연동은 완료했고 실장비 검증은 남아 있다.
   - P0 보류: `LabStore(on_failure=...)`와 연결되는 `ntfy` 로컬 설정·비동기 전송기 및 전송 실패 격리 테스트([SAFETY.md](SAFETY.md)).
   - P1 오프라인 설계와 실행 전 검사 구현. `tests/test_offline_binding.py` 11건과 `test_preflight_driver_cannot_be_replaced_by_bench_alias` 통과. 버스별 폴링 분리, 반복 Hold 점유와 레시피 충돌 검사를 보강했다. Studio `--sim`에서 null 설정을 포함한 미연결 실행 차단 → 두 역할 노드에 드라이버 지정 → 예비 I-V와 분석 후 Sweep 순서를 SQLite에서 확인했다. 실장비 매핑·채널·출력은 현장 검증 대기.
   - P1 Wait Until과 While 종료 처리. `tests/test_stability.py` 13건 통과. Studio `--sim`에서 명시적 출력 목록 없이 While의 `wait.value`와 Math의 `wait.waited_s - wait.stable_s`를 검증했다. 폴링 불가 Hold 제외와 YAML 기반 모드 폴링 위임을 검증했다. Studio `--sim`에서 같은 GPIB0 보드의 bias → [lcr, wait] → next 순서와 `CONDITION_MET`을 SQLite에서 확인했다. 모의 무응답과 한도 소진 시 각각 `TIMEOUT`과 `LIMIT_REACHED`로 상위 성공 경로가 차단되고 모의 장비가 `verified_off`임을 확인했다. 실장비 공유 버스의 폴링 재개와 정상 표본 간격과 통신 단절 시 출력 종료는 현장 검증 대기. [워크플로우 검증](WORKFLOWS.md) 참조.

저장소 루트에서 테스트가 모의 장비만 사용하는지 확인한 뒤 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v`를 실행한다. 0건 수집은 통과로 처리하지 않는다. 테스트명, 실행 명령, 수집·통과·실패·건너뜀 수, 미검증 범위를 남긴다. Antigravity와 Codex를 병행할 때는 같은 파일의 동시 편집을 피하고 커밋 전 diff를 읽기 전용으로 교차 검토한다.

## 이후 진행 순서

| 단계 | 다음 변경 단위 | 완료 조건 원본 |
| --- | --- | --- |
| 0.10.0 | 00 기준선 → 01–05 안전·점유(P0) → 06–08 버퍼·2400·1936-R(P1) → 09–11 설치판·현장 검증·출시 판정 | [0.10.0 체크리스트](LABLIVE_0.10.0_CHECKLIST.md#우선순위와-선행-관계) |
| P0 | 실장비 검증(`lablive verify --live`) → 현장 결과 회귀 반영 | [안전 검증](SAFETY.md) |
| P1 | 모의 검증 완료. 장비별 통신·폴링과 출력 종료는 현장 검증 대기 | [워크플로우 검증](WORKFLOWS.md) |
| P2 | 모의 복합 실험 검증 완료 | [복합 실험](ROADMAP.md) |
| P3 | AI 제안 실험의 초안 유지와 사전 검사 (0.10.0 이후 이관) | [확장 후보](ROADMAP.md#p3--확장-후보) · [0.10.0 체크리스트](LABLIVE_0.10.0_CHECKLIST.md) |

## 연구실에서 받을 증거

- 첫 방문에는 담당자가 확인한 시험 구성에서 P0의 실제 통신 지연, 출력 상태 조회 결과, 정상 종료와 중단 뒤 잔여 세션을 확인한다. 고장 주입은 모의 장비에서 먼저 수행한다. 소프트웨어 ESTOP을 독립적인 하드웨어 보호 수단으로 간주하지 않는다.
- 명령·응답 원문, 상대 시각, 타임아웃 설정, 장비 모델·펌웨어, 오류와 종료 순서를 기록한다. 공유 전 시리얼과 로컬 경로는 일관된 가명으로 바꾼다. 재생기는 실제 장비로 송신하지 않으며 기록과 다른 요청이 들어오면 차이를 보고한다.
- 첫 통합 후보는 Lake Shore 335 + HIOKI 3532-50 + Keithley 2400 온도 의존 TAS다. 장비 보유·옵션과 인터페이스를 확인한 뒤 연결한다. 이후 VersaSTAT 3과 4200A-SCS를 검토한다. 하드웨어 트리거 시차와 출력 차단 지연은 현장 실측으로 남긴다.

## 세션 종료 시 인계

해당 단계 문서의 항목에 검증 근거를 남긴다. 모의 시험만 통과했으면 현장 검증은 대기로 표시한다. 다음 세션이 이 문서 첫 줄의 작업을 반복하지 않도록 다음 작업과 기준 커밋을 갱신한다. 0.10.0 체크리스트 작업 단위는 [0.10.0 체크리스트](LABLIVE_0.10.0_CHECKLIST.md#cli-작업-종료-시-남길-기록)의 종료 기록 양식도 함께 채운다.
