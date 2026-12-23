# lablive 0.9.0b8 (beta)

[개발 체크리스트](IMPROVEMENTS.md) · [개발 기록](DEVELOPMENT_LOG.md) · [MIT License](LICENSE)

Keithley 2400(정전류 LED 구동, **RS-232 / GPIB 지원**) + Newport 1936-R(광전류)로 LED를 켜고, 광출력이 안정 범위에 들어왔는지 실시간으로 판정한다.
LED마다 프로파일(전류 상한, 전압 상한, 경고 전압, 전류별 기준 열 모델, 측정 회차)을 두고 회차 간 변화를 비교한다.
셔터 캘리브레이션처럼 빛이 켜졌다 꺼졌다 하는 측정은 펄스 모드로 펄스 폭·도달률을 잰다 (1936-R data store 고속 캡처 포함).

## 설치 — 설치 파일 (권장)

설치 파일 받기: [`releases` 브랜치](https://github.com/daaaji/lablive/tree/releases) (파일 열고 Download raw file)

`lablive_Setup_0.9.0b7.exe` 실행 → 다음 → 설치 → 마침. Python 설치 불필요 (64비트 Windows 10/11).
- 서명 없는 프로그램이라 "Windows의 PC 보호" 창이 뜨면 `추가 정보` → `실행`
- 설치 위치 `C:\Program Files\lablive` (관리자 권한). 이전 버전 위에 그대로 설치하면 업데이트
- 시작 메뉴 `lablive` 폴더: lablive(측정 창), 명령 창(led-iv/led-profile 등), 시뮬레이터(장비 없이 연습),
  자가 진단(selftest), 비상 - 2400 출력 끄기, 사용 설명, 제거. 바탕 화면 바로가기(선택)
- 처음 실행 때 `C:\code\control\profiles`가 있으면 그 폴더를 데이터 폴더로, 없으면 `%USERPROFILE%\lablive_data`.
  측정 창의 `경로`에서 변경
- 제거해도 측정 데이터와 설정(`%USERPROFILE%\.lablive.json`)은 남음
- 창 모드 출력/오류: `%LOCALAPPDATA%\lablive\lablive_gui.log`, 예외 기록은 `<데이터 폴더>\logs`
- 설치 파일 다시 만들기(코드 수정 후): `packaging\build_windows.bat` (Python 3.12 + NSIS 3 필요)

## 설치 — 소스에서 (개발용)

1. Python 3.9 이상 (python.org 설치본 권장 — 실시간 그래프 창에 쓰는 tkinter 포함). 설치할 때 "Add python.exe to PATH" 체크
2. 이 폴더를 경로에 괄호/한글이 없는 곳에 둔다 (예: `C:\lablive\lablive-0.9.0b1`)
3. `install.bat` 더블클릭
   - `.venv` 가상환경을 만들고 pyserial, numpy, matplotlib과 lablive를 설치
   - 데이터 폴더를 묻는다. 기본값은 `%USERPROFILE%\lablive_data`, `C:\code\control\profiles`가 있으면 `C:\code\control`
     → 기존 uvc275 프로파일과 회차를 그대로 이어 쓰려면 `C:\code\control`
   - 마지막에 selftest(시뮬레이터, 약 1분)가 돈다. "모두 통과"가 나와야 함 (그래프 창 WARN은 tkinter가 없을 때만)
4. 이후에는 `lablive_gui.bat` 더블클릭 → 측정 창, 또는 `lablive_shell.bat` → 명령 창
   (데이터 폴더는 `%USERPROFILE%\.lablive.json`에 저장됨. 측정 창의 "경로"에서 바꿀 수 있음)

**인터넷이 없는 PC:** 같은 Python 버전의 다른 PC에서
`pip download -d wheels pyserial numpy matplotlib "setuptools>=64" wheel`
로 받은 `wheels` 폴더를 이 폴더에 넣고 install.bat 실행 (wheels 폴더가 있으면 오프라인 설치)

**업데이트:** 새 버전 폴더에서 install.bat 다시 실행 (데이터 폴더는 그대로 사용)

## 명령

| 명령 | 하는 일 | 장비 |
|---|---|---|
| `led-gui` | 측정 창: 설정 → 시작 → 실시간 판정/전류 조정 → 정지 → 요약 | LED 켬 |
| `led-check` | 포트·GPIB 자동 탐색, *IDN?, 1936-R 설정, 오류 큐, 2400 출력 상태 | LED 안 켬 |
| `led-check --off` | 2400 OUTPUT OFF (확인까지 재시도) | 비상용 |
| `led-check --scan` | 모든 COM 포트와 GPIB 리소스에 무엇이 붙어 있는지 (*IDN?) | LED 안 켬 |
| `led-check --speed` | 통신/판독 속도 측정 → 표 + `<home>\logs\speed_*.json` | 2400 출력 ON (0 A) |
| `led-check --pm-restore` | 1936-R을 평소 설정으로 복구 (`--pm-save-default`로 지금 설정을 평소 설정으로 저장) | |
| `led-k2400 [status\|scan\|off\|cmd\|repl\|source-i\|source-v\|speed]` | Keithley 2400 단독 GPIB(및 RS-232) 명령 모드 / 대화형 콘솔 | `status`/`scan` LED 안 켬 |
| `led-profile new/set/show/list/add/link/history` | 프로파일 관리 | 불필요 |
| `led-iv --profile X` | I-V-L 스윕 (문턱, 발진 구간, 효율, 동저항) | LED 켬 |
| `led-iv --unknown` | 정보 없는 LED 안전 탐색 → 제안 i_max/compliance, 프로파일 생성 | LED 켬 |
| `led-live --profile X --current I` | 정전류 구동 + 실시간 안정 판정 | LED 켬 |
| `led-live ... --pulse [--pulse-widths 100,140,…] [--range r]` | 펄스 모드: 셔터 등으로 켜졌다 꺼졌다 하는 빛의 펄스 폭·도달률 (피팅 없음) | LED 켬 |
| `led-live ... --capture S --capture-ms 1` | 켠 뒤 1936-R 내부 data store로 S초 고속 캡처 → 덤프 → 펄스 분석 | LED 켬 |
| `led-pulses <회차 폴더 또는 CSV> [--widths …]` | 기록된 광전류에서 펄스 폭·도달률 다시 계산 (b6 이하 회차도) | 불필요 |
| `lablive-selftest` | 시뮬레이터로 전체 흐름 확인 | 불필요 |

모든 명령에 `-h`(도움말), `--sim`(시뮬레이터; 데이터는 `<home>\sim`에 따로), `--home <폴더>`(데이터 폴더 지정),
`--k-port <COM4|GPIB0::24::INSTR|gpib>`, `--k-bus <auto|rs232|gpib>`.
포트는 매번 `*IDN?`으로 찾는다 (USB-시리얼 어댑터에 시리얼 번호가 없어 COM 번호가 꽂는 위치를 따라 바뀜).
2400은 RS-232와 GPIB(NI-VISA / `pyvisa`) 둘 다 지원하며, `auto`(기본)에서는 지난번 연결 방식을 먼저 시도하고 실패하면 다른 방식으로 자동 전환한다.

## 측정 창 (led-gui, 그리고 led-live의 그래프 창)

도구 막대: `▶ 시작/■ 정지` `LED 설정` `경로` `장비` | `전류 [ ] mA [적용]` `단계 [ ] ▲ ▼` | `고속 캡처` | `색` `데이터` `PNG 저장` `요약`

- **LED 설정**: 프로파일 선택(값 자동 채움), 전류 상한, 전압 상한, 경고 전압, λ, tol, margin, 판정 창,
  1936-R range/읽기 속도/디지털 필터, 2400 읽기 속도, 자동 종료, 4-wire, 메모. `프로파일에 저장`(상한을 올릴 때는 확인), `새 프로파일...`
  - 측정 중 바로 적용되는 것: 전압 상한(현재 단자 V + 0.3 V 이상만), 경고 전압, tol, margin, 메모, 전류 상한 낮추기.
    나머지는 회색 (다음 측정부터)
- **측정 모드** (LED 설정): `안정화`(기본) / `펄스` — 아래 '펄스 모드' 참고. `펄스 공칭 폭`(ms, 쉼표)은 측정 중에도 바꿀 수 있음
- **고속 캡처** (측정 중): 길이, 간격(0.1 ms 단위), 공칭 폭 → 1936-R 내부 data store에 저장 → 덤프 → `ds_시각.csv`와 펄스 분석.
  예상 점 수와 덤프 시간을 미리 보여줌 (덤프 초당 약 270점 → 10만 점 ≈ 6분). 캡처·덤프 동안 그래프(PM:P? 폴링)는 멈춤
- **장비**: 1936-R/2400 포트. 기본 `자동`(시작할 때마다 *IDN?으로 탐색, 지난번 포트 먼저). `포트 찾기`로 각 COM 포트에
  붙은 어댑터와 *IDN? 응답을 표로 확인, 필요하면 고정 (고정 포트도 *IDN?으로 맞는 장비인지 확인)
- **경로**: 데이터 폴더(home)와 회차 저장 폴더(비우면 `<home>\runs`, 공유 드라이브 등 따로 가능). `기본값`, `찾아보기`, `열기`
- **전류 (측정 중)**: 값 입력 후 적용 또는 ▲▼(단계만큼). 확인 후 LED를 켠 채 바꿈
  - 바꾼 시각부터 안정도 판정(최종값 피팅)을 새로 시작. 프로파일 기준 곡선은 쓰지 않음 (냉간 시작이 아니므로)
  - 그래프에 세로 점선으로 표시, meta.json `segments`에 기록
  - 회차 비교(history)와 기준 모델 등록에는 **첫 전류 구간만** 쓰임
  - 2400 소스 range가 바뀌는 전류(예: 100 → 120 mA는 100 mA → 1 A range)는 순간적인 전환이 있을 수 있음
- **색**: 광전류, 피팅/예측 최종값, 프로파일 곡선, ±tol 밴드, 편차, 전압, 경고선, 전류 변경 표시, 배경. 저장하면 다음 실행에도
- **데이터**: 광전류(pd.csv)/2400(k.csv)/이벤트 표, 스크롤, 실시간 추가(최신 행 따라가기). `CSV 열기...`로 다른 회차 파일도
- **요약**: 정지 후 요약 (회차 폴더 열기)
- 창을 닫으면 LED OFF 확인 후 종료. 측정 중 FAULT면 자동 정지 + 알림
- led-gui는 마지막 설정(프로파일, 전류 등)을 기억함

## 펄스 모드 (셔터 캘리브레이션)

셔터·초퍼 등으로 빛이 열렸다 닫혔다 하는 측정. 안정화 모드로 재면 펄스에 열 모델을 맞추느라 의미 없는 판정(ANOMALY,
τ 수십 s)이 나오고, 그 피팅이 무거워 판독이 주기적으로 멈췄다 (아래 트러블슈팅 11/25).

```
led-live --profile blue --current 0.1 --pulse --range 6 --pd-rate 50 --pulse-widths 100,140,200,300,400,500,700,1000
```
- 피팅·SETTLED 판정 없음. 화면: 위 = 최근 30 s 원자료(솎지 않음), 가운데 = 펄스마다 폭, 오른쪽 = 폭 그룹별 표
- **range는 열림 기준으로 고정**: 닫힌 상태에서 자동으로 고르면 첫 펄스가 과범위. `--range`(측정 창 LED 설정 range)를 주거나,
  비우면 첫 과범위에서 r7로 갔다가 열림 수준을 읽고 맞는 range로 내려옴 (펄스 1개 손실). 끝난 range는 프로파일에
  전류별로 기억 → 다음 펄스 측정은 처음부터 그 range
- 결과: `pulses.csv`(펄스별), `pulses_groups.csv`(폭별), `pulses.png`(폭별 겹침), `pulses_summary.txt`, meta.json `pulse_summary`
- 펄스 모드 회차는 프로파일 회차 비교(history)에 넣지 않음. b6 이하에서 안정화 모드로 잰 셔터 회차도 history가 알아서 뺌

계산 (`lablive/pulses.py`)
- 닫힘/열림 수준 = 값 분포 아래/위 무리의 중앙값, 문턱 = 중간(50%). 변조 50% 미만이면 펄스 없음으로 봄
- 에지 시각 = 50% 통과 시각. 1936-R 디지털 필터(이동평균)를 거친 계단은 직선 경사가 되므로, 경사 위 샘플이 둘이면
  직선 보간, 하나면 그 샘플의 위치와 경사 길이로 계산, 없으면 두 샘플 중간(불확도 표시). 50% 폭은 필터와 무관하게 보존됨
  → 자동 필터를 실제 판독 간격에 맞추는 이유 (경사 길이 = 간격이면 에지마다 경사 위 샘플이 거의 항상 하나)
- 판독 시각은 명령을 보내기 직전(포트 잠금 안)에 잼 — 응답 뒤에 재면 다른 스레드가 GIL을 쥔 시간만큼 흔들림
- 도달률 = 펄스 최대값 / 그 시각의 다 열림 수준. 다 열림 수준은 평탄 구간이 있는 펄스들로 시간에 대해 1차 맞춤
  (LED가 데워지며 줄어드는 출력 보정, 11/25 청색 100 mA: −0.19 %/min)
- 펄스 안팎 샘플 간격이 기준의 2.5배를 넘거나 과범위가 끼면 제외 (`--gap`으로 조정)
- 폴링(20–50 Hz)의 한계: 폭 정밀도는 펄스당 수 ms, 필터보다 짧은 펄스(≈ 간격 이하)는 다 열림에 못 미쳐 보임.
  ms 단위 열림 시간이나 100 ms 미만 펄스의 도달률은 고속 캡처로

고속 캡처 (`--capture`, 측정 창 `고속 캡처`)
- `PM:DS:INTerval`(0.1 ms 단위) × `PM:DS:SIZE`(최대 250 000점 — 장비 확인값 사용)로 장비 안에 저장 → `PM:DS:GET?` 500점씩 덤프
- 캡처 중 디지털 필터 = 저장 간격(anti-alias), 끝나면 원래 값으로. range는 그때 값 고정
- 덤프는 38400 baud라 초당 약 270점: 1 ms × 100 s = 10만 점 ≈ 6분, 0.1 ms × 10 s = 10만 점도 같음. 실측 속도는 meta.json `ds_captures`
- 시각은 LED ON 기준 (캡처 시작 명령 시각 + n × 간격), pd.csv/k.csv와 같은 축. 결과 `ds_시각.csv`, `ds_시각_pulses.*`

## 아무 정보도 없는 LED

```
led-iv --unknown                                   10 µA → 20 mA, 6점/decade, 점당 0.3 s, 전력 ≤ 150 mW
led-iv --unknown --save-profile blue2              결과로 프로파일까지 생성 (λ는 비워 둠)
led-iv --unknown --ceiling 0.05 --p-max 0.3        상한을 올려 다시 (보통 2배씩)
```
- 정지 조건 (하나라도 걸리면 그 점에서 멈춤)
  - 다음 점의 예상 전력 V·I > `--p-max` (점에 들어가기 전에 판단)
  - dwell 동안 단자 V가 50 mV 넘게 떨어짐: 정전류에서 V 하강 = 접합 온도 상승(약 −2 mV/K), 급가열
  - 광전류/전류(상대 효율)가 최고치의 75% 미만: droop/발열 영역
  - 전류를 올렸는데 광출력이 줄어듦: 열 roll-over
  - 전압 상한(기본 12 V) 도달: 첫 점부터면 극성 반대/개방/Vf가 12 V 넘는 직렬 소자
- 출력
  - 발광 시작 전류, V @ 1 mA·10 mA, `V = a + n·kT/q·ln I + Rs·I` 피팅의 n, Rs
    (n < 1이면 단일 다이오드 아님 → 문턱 소자/드라이버 내장 모듈 의심. uvc275가 이 경우)
  - Vf로 본 계열 추정(참고만), 발진 의심 구간
  - 제안 i_max: 효율 최고점 위에서 효율 ≥ 최고치 85%이고 전력 ≤ p_max인 최대 시험 전류 (보수적. 정격이 아님)
  - 제안 compliance: 관측 최대 V + 1.5 V
- 효율 저하 감시는 '안정적으로 발광한 점'이 3개 이상이어야 작동. 발진하는 모듈처럼 안정 점이 적으면 경고가 나옴
- 광출력 기준이라 검출기에 빛이 들어가야 의미가 있음 (정렬 먼저). 파장은 분광으로 확인해서 `led-profile set X --lambda`
- 시뮬레이터 연습: `set LABLIVE_SIM_LED=bare` 후 `led-iv --sim --unknown` (bare InGaN 모델), 기본은 uvc275 모듈 모델

## 새 LED 측정 순서 (정격을 아는 경우)

```
0) 정격 확인: 파장, 최대 전류, bare LED인지 드라이버 내장 모듈인지, 예상 Vf
1) led-profile new newled --lambda 365 --i-max 0.05 --desc "365 nm bare, 고정대 v1"
       --i-max는 정격 이하로 (이후 모든 명령이 이 값을 넘는 전류를 거부)
       --compliance 기본 12 V. bare LED면 Vf + 1~2 V 정도로 낮춰 두면 더 안전
2) led-check                                  두 장비가 보이는지
3) led-iv --profile newled                    0.1 mA → i_max, log 25점, 점당 0.3 s
       iv.png: (a) V-I  (b) L-I  (c) 상대 효율  (d) 점 내 광출력 표준편차 (발진 검출)
       불안정 구간이 있으면 경고 전압 제안이 나옴 → led-profile set newled --vf-guard <V>
       드라이버 내장이 의심되면: led-iv --profile newled --mode voltage --vstop <V> --ilim <A>
4) led-live --profile newled --current <A>    냉간 시작(최소 30분 이상 꺼 둔 상태), 충분히 길게
5) led-profile add newled <회차폴더>          이 회차를 그 전류의 기준 모델로
6) 이후 회차: led-live --profile newled --current <A> --note "..."
              led-profile history newled
```

기준 모델이 생기면 다음 회차부터 시작하자마자 최종값과 도달 시각을 예측한다
(시작 전압으로 냉간/데워진 시작 구분 → 다르면 기준 곡선을 쓰지 않고 자유 피팅).

## 안전 동작

- 전류 상한: 프로파일의 `i_max_A` (명령에서 더 낮게만 지정 가능). 프로파일 없이(`--no-profile`) 쓸 때는 `--i-max` 필수
- 시작 전 극성 점검: 1 mA(목표 전류가 더 작으면 그 값)로 0.3 s
  - 전압 상한에 걸림 → 극성 반대 / 개방 / 접촉 불량 / compliance가 Vf보다 낮음 → 중단
  - 0.5 V 미만 → 단락 의심 → 중단
  - 프로파일에 기록된 점검 전압과 ±0.3 V 넘게 다름 → 다른 LED가 연결됐거나 배선 문제로 보고 중단
    (같은 LED가 확실하면 `led-live ... --reset-check` 또는 `led-profile set X --clear-check`)
  - 프로파일의 첫 측정 때 점검 전압이 자동 기록됨
- 구동 직전 2400 상태(FUNC, LEVEL)를 다시 읽어 확인
- 측정 중 compliance trip / 통신 끊김 → 즉시 LED OFF, FAULT
- 어떤 경로로 끝나든 OUTPUT OFF를 `:OUTP?`로 확인, 1936-R 설정은 시작 전 상태로 원복
- 예상 못 한 오류는 `<home>\logs\`에 기록 → 그 파일을 공유

## 데이터 폴더

```
<home>\profiles\<이름>.json        프로파일 (회차 경로는 home 기준 상대경로 → 폴더째 옮겨도 동작)
<home>\profiles\<이름>_history.png  회차 비교
<home>\runs\<시각>_live_<프로파일>_<mA>mA\  pd.csv k.csv meta.json final.png console.log summary.txt
                                    (펄스 모드) pulses.csv pulses_groups.csv pulses.png pulses_summary.txt
                                    (고속 캡처) ds_<시각>.csv ds_<시각>_pulses.*
<home>\runs\<시각>_iv_<프로파일>_<mode>\    iv.csv iv.png meta.json console.log
<home>\logs\                       오류 기록
<home>\pm_default.json             1936-R 평소 설정 (led-check --pm-save-default)
```

## v3(이전 스크립트)와 달라진 점

- 설치형 패키지. `python led_live.py` 대신 `led-live`, 실행 위치와 상관없이 데이터는 항상 `<home>`
- 프로파일 필수. 전류 상한 기본값(0.25 A), 극성 점검 하한 2.0 V, 경고 전압 6.30 V 같은 uvc275 전용 기본값 제거
  → uvc275 프로파일에 `vf_guard_V` 6.30이 들어 있으면 동작은 같음 (`led-profile show uvc275`로 확인, 없으면
    `led-profile set uvc275 --vf-guard 6.30`)
- 2400 소스 range를 전류에 맞춰 선택 (이전: 1 A range 고정 → 1 mA 점검의 정확도가 사양상 ±0.9 mA였음).
  100 mA는 100 mA range, 250 mA는 1 A range. **처음 실측 때 1 mA 점검 전압이 이전(6.24 V 근처)과 달라도 정상**
- led-iv 추가 (정전류 스윕 기본, 1936-R 필터 없이 읽어 kHz 발진을 표준편차로 검출)
- led-check 추가 (1936reset.py 대체)

## 장비 명령 (RS-232 / GPIB)

lablive가 실제로 보내는 명령만 정리했다. 확인한 장비: 1936-R 펌웨어 v1.2.4, 2400 펌웨어 C34.

### 통신 규칙

| | Newport 1936-R (RS-232) | Keithley 2400 (RS-232) | Keithley 2400 (GPIB) |
|---|---|---|---|
| 연결 설정 | 38400 8N1 (고정) | 9600 8N1, 흐름제어 없음 (`MENU → COMMUNICATION → RS-232`) | IEEE-488 주소(기본 24, `GPIB0::24::INSTR`), `MENU → COMMUNICATION → GPIB` + NI-488.2/NI-VISA + `pip install pyvisa` |
| 명령 끝 / 응답 끝 | CR / CRLF | CR / CR | LF / EOI (`read_termination=None`) |
| 시작할 때 | `ECHO 0` (에코가 켜져 있으면 응답 앞에 명령이 되돌아옴) | CR 한 번 + `*CLS` (입력 버퍼에 남은 깨진 문자열 정리) | IEEE-488 SDC(`inst.clear()`) + `*CLS` (RS-232 전용 `:SYST:LOC`는 보내지 않음) |
| 설정 명령 | 그대로 보내고 다시 읽어 확인 | `명령;*OPC?` → `1`이 올 때까지 대기 (연달아 보내면 명령이 사라짐) | `명령;*OPC?` → `1` 확인 (하드웨어 핸드셰이크 + 완료 동기화) |
| 오류 큐 | `ERRSTR?` (비워질 때까지) | `:SYST:ERR?` (`0,"No error"`까지) | `:SYST:ERR?` (`0,"No error"`까지) |

### Keithley 2400 GPIB 명령 모드 사용법

Keithley 2400이 RS-232와 GPIB에서 사용하는 SCPI 명령 집합은 동일하므로 `lablive`의 모든 명령과 GUI에서 그대로 GPIB로 전환할 수 있습니다.

```powershell
# 1) 선택 의존성 설치 (NI-488.2 + NI-VISA 필요)
pip install ".[gpib]"     # 또는 pip install pyvisa

# 2) 기존 lablive 명령에서 2400을 GPIB로 사용
led-check --scan                                # COM + GPIB 리소스 전체 탐색
led-check --k-bus gpib                          # GPIB 자동 탐색으로 2400 확인
led-check --k-port GPIB0::24::INSTR --speed     # GPIB 속도 측정 (1936-R 없어도 2400 단독 측정)
led-live --profile blue --current 0.1 --k-bus gpib
led-gui --k-bus gpib                            # GUI [장비] 창에서 'GPIB (자동)' 또는 리소스 선택 가능

# 3) 2400 단독 GPIB 명령 모드 (led-k2400 또는 python extras/bench/gpib_2400.py)
led-k2400                                       # 읽기 전용 상태 요약 (출력/설정 변경 없음)
led-k2400 scan                                  # GPIB 버스 전체 장비 *IDN? 탐색
led-k2400 off                                   # 비상/안전 OUTPUT OFF
led-k2400 cmd "*IDN?" ":OUTP?" ":SYST:ERR?"     # SCPI 단발 실행 (설정 명령은 ;*OPC? + 오류 확인)
led-k2400 repl                                  # 대화형 GPIB SCPI + 단축 명령(iset/vset/on/off/read/speed)
led-k2400 source-i -i 0.01 -c 12 -n 5           # 정전류 구동·측정 (종료/오류 시 자동 safe_off)
led-k2400 source-v -v 5.0 --ilim 0.01 -n 5      # 정전압 구동·측정 (종료/오류 시 자동 safe_off)
led-k2400 --sim repl                            # 장비 없이 가상 GPIB0::24::INSTR로 연습
```

## 벤치 진단 및 보조 스크립트 (`extras/`)

- [`extras/bench/`](extras/bench/README.md) — NI GPIB-USB-HS / USBTMC 환경의 81110A·DSO6104A·2400 벤치 스크립트 모음:
  - GPIB/USB 점검: `gpib_scan.py`, `gpib_check.py`, `gpib_health.py`, `gpib_integrity.py`, `scope_usb_test.py`
  - 2400 GPIB 명령 모드: `gpib_2400.py` (`lablive.cli.k2400` 래퍼, `pyvisa`만으로 단독 실행 가능)
  - 81110A + DSO6104A 검증 및 경로 측정: `pulse_scope_test.py`, `precise_timing.py`, `tdr_cable.py`, `ito_link_test.py`
- `extras/led_settle.py` — LED ON 순간 10 kHz data store 캡처 보조 스크립트

### Newport 1936-R

| 명령 | 의미 | 비고 |
|---|---|---|
| `*IDN?` | 장비 식별 | 포트 자동 탐색 (`NEWPORT` 포함 여부) |
| `ECHO 0` | 명령 에코 끄기 | |
| `ERRSTR?` | 오류 문자열 하나 읽기 | |
| `PM:MODE 0` | CW continuous | |
| `PM:UNITs 0` | 단위 A (광전류) | 3 = W/cm² (이 연구실 평소 설정) |
| `PM:Lambda <nm>` | 파장 | 단위가 A면 값에 영향 없음 (W 환산용) |
| `PM:AUTO 0` / `1` | auto range 끔 / 켬 | 측정 중에는 0 (아래 `PM:P?` 참고) |
| `PM:RANge <r>` | 전류 range, r = 0–7 | 최대 2.5 nA × 10ʳ (r7 = 25 mA), 대역 1.2 Hz · 4.8 Hz · 48 Hz · 480 Hz · 4 kHz · 43 kHz · 170 kHz · 400 kHz, 분해능 ≈ 최대/32768 |
| `PM:FILTer <n>` | 0 없음 · 1 아날로그 · 2 디지털 · 3 둘 다 | **`PM:DIGITALFILTER`를 100으로 되돌린다 → 반드시 먼저 보낼 것** |
| `PM:ANALOGFILTER <n>` | 아날로그 필터 | 측정은 0(끔), 평소 설정 4 |
| `PM:DIGITALFILTER <n>` | 디지털 이동평균 점 수 (내부 10 kHz 기준) | 500 = 50 ms (20 Hz 판독의 anti-alias). 원격으로 10000까지 설정됨 |
| `PM:P?` | 현재 값 | 과범위나 range 전환 중에는 `3.402823E+38` (FLT_MAX) → 무시하고 range를 올림 |
| `PM:DS:ENable 0` / `1` | data store 정지 / 시작 | `extras/led_settle.py` 10 kHz 캡처 |
| `PM:DS:CLear` | data store 비우기 | |
| `PM:DS:BUFfer 0` | 버퍼 방식 (가득 차면 정지) | |
| `PM:DS:INTerval <n>` | 저장 간격, 내부 샘플(0.1 ms) 단위 정수 | `PM:DS:INTerval?`도 ms가 아니라 이 정수를 돌려줌 |
| `PM:DS:SIZE <n>` | 저장할 점 수 | |
| `PM:DS:Count?` | 저장된 점 수 | |
| `PM:DS:GET? a-b` | a–b번 점 덤프 | 응답에 헤더(`Responsivity: …` 등)가 붙음 → `End of Header`와 `End of Data` 사이만 데이터 |
| `PM:MODE?` `PM:UNITs?` `PM:Lambda?` `PM:AUTO?` `PM:RANge?` `PM:FILTer?` `PM:ANALOGFILTER?` `PM:DIGITALFILTER?` `PM:DS:INTerval?` | 설정 읽기 | 측정 전에 저장해 두고 끝나면 원복. 원복 순서: FILTer → ANALOGFILTER → DIGITALFILTER |

### Keithley 2400

| 명령 | 의미 | 비고 |
|---|---|---|
| `*IDN?` | 장비 식별 | 포트 자동 탐색 (`KEITHLEY` 포함 여부) |
| `*CLS` | 오류 큐·상태 정리 | |
| `*OPC?` | 앞 명령 완료 시 `1` | 설정 명령 뒤에 `;*OPC?`로 붙여 보냄 |
| `:SYST:ERR?` | 오류 하나 읽기 | -101 Invalid character = 깨진 문자열 수신 (아래 트러블슈팅 참고) |
| `:SYST:RSEN ON` / `OFF` | 4-wire / 2-wire | |
| `:SOUR:FUNC CURR` / `VOLT` | 정전류 / 정전압 소스 | 정전류가 기본 (전류가 상한을 넘을 수 없음) |
| `:SOUR:CURR:MODE FIX` | 고정값 소스 | |
| `:SOUR:CURR:RANG:AUTO OFF` | 소스 range 자동 끔 | lablive가 직접 고름 |
| `:SOUR:CURR:RANG <A>` | 소스 range (1 µ/10 µ/100 µ/1 m/10 m/100 m/1 A) | 1 A range의 정확도는 0.27% + 900 µA → 1 mA 점검은 1 mA range로. 올릴 때 range → level, 내릴 때 level → range |
| `:SOUR:CURR:LEV <A>` | 출력 전류 | |
| `:SOUR:FUNC?` `:SOUR:CURR:LEV?` | 소스 상태 읽기 | LED를 켜기 직전에 다시 읽어 확인 |
| `:SENS:FUNC:CONC OFF` / `ON` | 동시 측정 끔 / 켬 | 정전압 스윕은 V와 I를 같이 |
| `:SENS:FUNC "VOLT"` (`,"CURR"`) | 측정 기능 | 정전류에서는 단자 전압만 측정 |
| `:SENS:VOLT:PROT <V>` | 전압 상한 (compliance) | 정전류 모드의 안전 한계. 측정 중 변경 가능 (현재 V + 0.3 V 이상만) |
| `:SENS:VOLT:RANG <V>` `:SENS:VOLT:NPLC <n>` | 전압 측정 range / 적분 시간 | 20 V, NPLC 1 |
| `:SOUR:VOLT:MODE FIX` `:SOUR:VOLT:RANG` `:SOUR:VOLT:LEV <V>` | 정전압 소스 | `led-iv --mode voltage` |
| `:SENS:CURR:PROT <A>` | 전류 상한 (정전압 모드) | ≤ i_max |
| `:SENS:CURR:RANG:AUTO ON` `:SENS:CURR:NPLC <n>` | 전류 측정 | 정전압 모드 |
| `:FORM:ELEM VOLT,CURR` | `:READ?` 응답을 V, I 두 값으로 | |
| `:OUTP ON` / `OFF`, `:OUTP?` | 출력 켜기/끄기, 상태 | 끝날 때 `:OUTP?`가 0인지 확인 (안 되면 포트를 다시 열어 재시도) |
| `:READ?` | 측정 1회 → `V,I` | 정전류 모드의 I는 측정값이 아니라 설정값 |
| `:SENS:VOLT:PROT:TRIP?` | 정전류 모드에서 전압 상한에 걸렸는지 (1/0) | 걸리면 요청 전류를 못 흘리는 중 → FAULT, LED OFF |
| `:SENS:CURR:PROT:TRIP?` | 정전압 모드에서 전류 상한에 걸렸는지 | |

## 판독 간격, 필터, 속도 한계

### 1936-R: 판독 간격과 디지털 필터

| 설정 | 위치 | 기본 | 의미 |
|---|---|---|---|
| 1936-R 읽기 | LED 설정, `--pd-rate` | 20 Hz | `PM:P?`를 묻는 간격 (50 ms) |
| 1936-R 디지털 필터 | LED 설정, `--pd-filter` | auto | 장비 안 이동평균 점 수, 내부 10 kHz 기준 (`PM:DIGITALFILTER`). auto = 실제 판독 간격 (b7) |

- auto (b7): 시작할 때 `PM:P?` 왕복을 12번 재서 실제로 낼 수 있는 간격 = max(1/설정 Hz, 왕복 중앙값)을 구하고 필터를 그 길이로.
  왕복이 설정 간격보다 길면 이벤트로 알림 (예: 50 Hz 설정, 왕복 24 ms → 실제 ~42 Hz, 필터 240점). b6까지는 설정 Hz로 정해
  50 Hz 설정에서 필터 20 ms < 실제 간격 24 ms였음. 결과는 meta.json `pm_filter`(round_trip_ms), `pd_timing`(실제 간격 통계)
- 측정 중 판독 공백(설정 간격 4배 또는 0.2 s 초과)은 이벤트로 기록하고 개수를 정보 줄에 표시

- 필터 길이 = 판독 간격이면 두 판독 사이의 신호가 빠짐없이 한 번씩 평균된다 (anti-alias)
- 필터 < 간격: 간격 사이 신호 일부가 버려지고, 그 구간의 빠른 요동(예: kHz 발진)이 느린 가짜 변동으로 섞일 수 있음
- 필터 > 간격: 연속한 점들이 같은 구간을 겹쳐 평균 → 점은 늘어도 독립 정보는 늘지 않음, 응답이 느려짐
- 실제 설정값은 시작할 때 다시 읽어 `meta.json`의 `pm_digital_filter_readback`, `pm_filter`에 기록 (다르면 경고)
- led-iv는 발진 검출을 위해 필터 없음(순간값) 고정. data store 고속 캡처는 측정 창 `고속 캡처` / `led-live --capture`

### 속도 한계 (계산 추정 — 실측은 `led-check --speed`)

| 동작 | 구성 | 1회 | 상한 |
|---|---|---|---|
| 2400 `:READ?` (NPLC 1) | 전송 7 B + 응답 28 B ≈ 36 ms (9600 baud ≈ 1 ms/byte), 적분 16.7 ms (60 Hz), 자동 영점 ≈ 같은 시간, 처리 수 ms | 75–90 ms | 11–13 Hz |
| 2400 설정 (`명령;*OPC?`) | 약 25 B + 응답 2 B + 실행 | 30–50 ms | |
| 측정 중 전류 변경 | range + level + 재확인 | 0.1–0.2 s | |
| 1936-R `PM:P?` | 38400 baud라 전송은 수 ms, 대부분 USB-시리얼 어댑터 지연 (노트북 PL2303 왕복 ≈ 39 ms 실측) | ≈ 40 ms | ≈ 25 Hz |

- 위 표에 USB-시리얼 어댑터 지연(수–수십 ms)은 1936-R 행에만 반영
- lablive 기본은 1936-R 20 Hz, 2400 2 Hz (trip 조회는 4번에 1번). 두 장비는 따로 돌아서 서로를 늦추지 않음.
  측정 창에서 1936-R 읽기는 50 Hz, 2400 읽기는 10 Hz까지만 받음
- 2400을 더 빠르게: baud를 57600까지 (앞면 메뉴와 코드 둘 다), NPLC를 낮춤(잡음 ↑), `:SYST:AZER OFF`(드리프트 ↑),
  또는 판독을 반복해 묻지 말고 2400 내부 sweep/trigger + 버퍼 사용
- `led-check --speed`: 1936-R `PM:P?`, 2400 `*OPC?` 왕복, 설정 1회, `:READ?`(NPLC 1, 0.1)를 n회(기본 30) 재서 평균·중앙·p95·최대 Hz.
  2400 `:READ?`는 출력이 켜져 있어야 하므로 0 A 정전류 + 전압 상한 2 V로 잠깐 켠 뒤 끄고 확인 (LED에 전류 없음)

## 트러블슈팅 기록

개발과 실측 중 실제로 겪은 문제와 해결 순서. 같은 증상이 다시 보이면 여기부터 확인.

| 증상 | 원인 | 해결 |
|---|---|---|
| `ModuleNotFoundError: No module named 'lablive'` | 실행 스크립트를 `lablive` 폴더 안에 넣고 실행 | 스크립트를 한 단계 위로 (지금은 설치형 패키지라 해당 없음) |
| 어제 되던 COM 번호로 열리지 않음 | USB-시리얼 어댑터(PL2303, CH340)에 시리얼 번호가 없어 COM 번호가 꽂는 USB 구멍을 따라감 | 포트를 고정하지 않고 매번 `*IDN?`으로 탐색. 측정 창 `장비` → `포트 찾기`, `led-check --scan` |
| 측정 중 `PermissionError` / 포트가 사라짐 | 노트북이 흔들려 CH340 어댑터가 순간적으로 빠짐 | 정리 단계를 서로 독립시키고, 2400 OFF는 포트를 다시 열어서라도 `:OUTP?`=0까지 재시도. 케이블 고정 |
| range 자동 결정이 늘 r7로 감 | auto range 전환 중 `PM:P?`가 3.4E+38을 돌려줘 과범위로 읽힘 | auto range를 끄고 r7에서 한 번 읽은 뒤 필요한 range를 계산. 측정 중 과범위면 소프트웨어로 한 단계씩 올림 |
| 10 kHz 덤프 첫 값이 0.098 근처 | `PM:DS:GET?` 응답 헤더의 Responsivity(0.098 A/W @ 275 nm) 값을 데이터로 읽음 | `End of Header`와 `End of Data` 사이만 파싱 |
| 원복 후 `PM:DIGITALFILTER?`가 100 | 처음엔 원격 설정 상한이 100이라고 잘못 판단. 값을 바꿔 써 보니 10000까지 정상 → 실제 원인은 `PM:FILTer`가 디지털 필터 크기를 100으로 초기화 | FILTer → ANALOGFILTER → DIGITALFILTER 순서로 설정/원복 |
| 원복 후 DS 간격이 틀어짐 | `PM:DS:INTerval?` 값을 ms로 보고 변환함 (실제로는 설정 정수) | 읽은 정수를 그대로 다시 씀 |
| 2400 설정이 가끔 일부만 적용됨 | RS-232에 흐름제어가 없어 연달아 보낸 명령이 사라짐 | 모든 설정을 `명령;*OPC?`로 보내 `1`을 받은 뒤 다음 명령. LED를 켜기 직전 `:SOUR:FUNC?`/`:SOUR:CURR:LEV?`로 재확인 |
| 정전압 5 V 점검에서 6.28 V, 3 mA로 읽힘 | 처음엔 명령 타이밍 문제로 판단했으나 `*OPC?` 동기화 후에도 재현 → 1 A range에서 작은 전류의 정확도/제한 문제로 추정 (확정 못 함) | 이 모듈은 정전압 구동 비권장. 정전류 + 전압 상한이 기본. 소스 range를 전류에 맞춰 선택 |
| uvc275 50 mA에서 광출력 ±46% (1.4–1.55 kHz) | 모듈 내부 스위칭 소자의 문턱(단자 V ≈ 6.26 V). 켠 지 40–60 s 뒤 발열로 V가 내려가면 이완 발진 | 100 mA 이상으로 구동, 경고 전압 6.30 V(프로파일 `vf_guard_V`). 새 LED는 `led-iv`(필터 없는 판독의 점 내 표준편차)로 발진 구간 확인 |
| 그 발진이 이상(anomaly)으로 안 잡힘 | 지속 발진은 '급변'이 아니라 배경 잡음으로 학습됨 | 상대 기준과 별도로 절대 기준(0.5%) 추가 |
| 접지 루프 걱정 | 노트북 + 두 장비 공통 접지 | 실측: 250 mA에서 60/180 Hz 성분이 신호의 0.004–0.006% → USB 절연기 불필요 |
| 끈 직후 0 A 근처 점이 피팅에 섞여 최종값이 틀어짐 | LED OFF와 표본 수집 정지 순서 | `led_on=False` → 판정 정지 → OFF 순서. 최종 상태도 정지 표시 전에 기록 |
| SETTLED가 너무 일찍 뜸 (515 s, 실제로는 그때 +1.35%) | 짧은 데이터로 피팅한 최종값이 높게 나옴 (600 s 데이터 +0.42%, 900 s +0.29%) | 30분 실측 데이터로 판정 규칙 6가지를 재생 비교 → 'SETTLED = 예측 최종값 ±tol/2' 채택 (기본 margin 0.5) |
| 프로파일 기준 곡선이 맞지 않음 | 기준으로 등록한 회차가 사실은 데워진 상태에서 시작한 회차 (시작 V 6.571 vs 냉간 6.612) | 시작 전압이 기준과 다르면(양방향) 기준 곡선을 쓰지 않고 자유 피팅. 기준 모델은 가장 차가운 시작 회차로 |
| 그래프 상태 패널 한글이 □□□ | 상태 문구에 한글, 그리고 matplotlib은 'sans-serif' 같은 일반 이름 하나만 주면 글자 단위 대체 글꼴을 쓰지 않음 | 그림 안 고정 문구는 영어, 글꼴 목록을 실제 이름(DejaVu Sans, 맑은 고딕 …)으로 지정 |
| 랩 PC에서 2400 `-101` (Invalid character) | 1936-R을 찾느라 모든 포트에 38400 baud로 `*IDN?`을 보냄 → 2400(9600)이 앞 COM 번호면 깨진 문자열이 입력 버퍼에 남아 다음 명령과 합쳐짐. 노트북은 2400이 뒤 번호라 안 드러남 | 지난번 찾은 포트를 먼저, 다른 장비가 있던 포트는 맨 뒤에 탐색. 2400을 열 때/설정 전 CR + `*CLS` |
| 채팅에서 설치 파일(.exe)을 받을 수 없음 | 다운로드 형식 제한 | zip으로 감싸서 전달 |
| 셔터 캘리브레이션 회차(11/25, 50 Hz)에서 약 19 s마다 판독이 2–5 s 멈춤 (pd.csv·k.csv 동시), 140/300/700 ms 펄스 일부 손실 | 안정도 피팅 스레드. 작은 numpy 호출을 수만 번 반복하는 Nelder–Mead가 GIL을 거의 놓지 않아 샘플러 스레드가 응답을 받고도 못 깨어남. 펄스 데이터라 피팅이 수렴하지 않아 매번 오래 돎 (재현: pty 가짜 장비 + 같은 데이터 피팅 → 50 Hz 폴링이 5 Hz, 공백 최대 0.9 s) | 피팅 목적함수 25번마다 `time.sleep(0)`으로 GIL 양보 (재현에서 47 Hz, 최대 40 ms), 응답을 1바이트씩이 아니라 와 있는 만큼 읽기, 스레드 전환 간격 5 → 1 ms. 펄스 측정은 펄스 모드(피팅 없음). `led-pulses`로 그 회차 재분석 |
| 50 Hz 설정인데 필터 20 ms, 실제 간격 24 ms | auto 필터를 설정 Hz로 계산 | 시작 때 왕복 시간을 재서 실제 간격으로 (위 '판독 간격과 디지털 필터') |

## 알려진 한계 (beta)

- led-iv의 발진 판정 기준(점 내 표준편차 2%)은 시뮬레이터와 uvc275 경험값 기준. 1936-R을 필터 없이 읽으므로
  신호가 range FS의 몇 % 수준이면 장비 잡음만으로 넘을 수 있음 → iv.png (d)를 직접 볼 것
- 고속 캡처는 시뮬레이터로만 검증 (실물에서 `PM:DS:SIZE` 최대값, 덤프 속도, 저장값에 디지털 필터가 걸리는지 확인 필요 —
  첫 실측 결과는 meta.json `ds_captures`). `extras\led_settle.py`(LED ON 순간 10 kHz 캡처)는 별도 스크립트로 남음
- 펄스 분석의 다 열림 수준은 '평탄 구간 있는 펄스'가 3개 이상 있어야 시간 보정. 모든 펄스가 필터보다 짧으면 도달률 기준이 흔들림
- 시뮬레이터는 열 시정수를 압축한 uvc275 흉내 (τ 0.4 s, 4 s). 판정/피팅 파라미터도 짧게 바뀜
- 그림 안 고정 문구는 영어. 한글 글꼴(맑은 고딕 등)이 있으면 글자 단위 fallback으로 같이 씀 (matplotlib ≥ 3.6)

## 통합 모듈에서 쓰기

```python
from lablive import Newport1936, Keithley2400, LedSession, Profile
prof = Profile.load("uvc275")
pm = Newport1936(); k = Keithley2400(exclude=(pm.port,))
with LedSession(pm, k, 0.1, prof["compliance_V"], i_max=prof["i_max_A"], profile=prof,
                vf_guard=prof.get("vf_guard_V"), log=print) as s:
    if s.wait_stable(timeout=1800):
        ...   # LED 켜진 채 다른 측정
```

## 범용 계측 플랫폼 (`lablive` CLI & GUI)

기존 `led-*` 명령을 그대로 유지하면서, 장비 계층(`YAML` 명령 스펙 + Python 안전 훅)과 측정 레시피 계층을 분리한 범용 플랫폼입니다.

논의 사항, 설계 방향성, 시행착오, 단계별 진행도는 [DEVELOPMENT_LOG.md](DEVELOPMENT_LOG.md)에서 확인할 수 있습니다.

### 1단계 (MVP 코어)
- **물리 버스 스케줄러 (`lablive/core/bus.py`)**: `GPIB0` 공유 버스는 단일 워커가 직렬화하고, `COMx`/`USB0::...`는 병렬 실행합니다. 우선순위(`EMERGENCY > CONTROL > BULK > POLL`)로 비상 OFF가 폴링을 즉시 제칩니다.
- **확장 폴더 (재빌드 불필요)**: `<home>/drivers/` (`*.yaml` + 선택적 `*.py` 훅), `<home>/recipes/` (`*.py`)에 파일을 넣으면 자동으로 인식합니다.
- **2단계 안전 & 관리자 PIN 잠금 (`limits.json`)**: 경고 기준 초과는 숙지 확인 후 실행(감사 기록 저장), 절대 상한은 차단됩니다. 상한 수정은 관리자 PIN 설정 후 변경자·사유와 함께 기록됩니다.
- **통합 저장 & 다중 시트 내보내기 (`lablive.db`)**: 회차·시계열·압축 파형·감사 로그를 SQLite에 저장하고 체크한 항목만 `.xlsx` 다중 시트 / CSV 폴더 / CSV ZIP으로 내보낼 수 있습니다.

### 2단계 (워크플로우 루프 · 벤치 레시피 · GUI 런처)
- **계층형 회차 & 조건문 루프 (`store.py`, `recipe.py`)**: 기존 `runs` 테이블을 자동 마이그레이션(`parent_run_id`, `step_index`, `conditions_json`)하며, `ctx.wait()`, `ctx.wait_until()`, `ctx.prompt_user()`, `ctx.call_recipe()`, `abort_event` 기반 즉시 중단을 지원합니다.
- **커스텀 SDK 전송 훅 (`driver.py`)**: 드라이버 YAML에 `transports: [sdk]`(또는 `custom`)와 훅 클래스의 `create_transport(...)`를 구현하면 VersaSTAT 3 등 벤더 SDK/DLL 기반 장비도 동일 인터페이스로 연결할 수 있습니다.
- **내보내기 개선 (`export.py`)**: `latest` / `-1` 단축 회차 참조, 부모 회차 내보내기 시 자식 회차 자동 포함(`--no-children`으로 해제), Excel 31자 제한을 고려한 조건 태그 시트명(`dark_300K_iv` 등)을 지원합니다.
- **벤치 이식 레시피 & 루프 템플릿 (`lablive/recipes/`)**: `ito_link`, `pulse_scope`, `precise_timing`, `loop_example` 추가 (기존 `extras/bench/*` 원본 유지).
- **플랫폼 GUI 런처 (`lablive gui [--sim]`)**: 벤치 / 레시피 실행(파라미터 폼 자동 생성, 2단계 안전 배너·확인 체크, 실행/중단, 실시간 로그) / 데이터 탐색(부모→자식 회차 체크박스 트리, 미리보기, 선택 내보내기) / 상한·감사 로그(관리자 PIN·수정 모달) 4개 탭 + 상단 비상 OFF(`ESTOP`) 버튼.
- **실장비 반영**: GPIB NPLC 0.1 실측(59.4 Hz) 결과를 반영해 `led-gui`의 `k_rate` 입력 상한을 `20` → `60 Hz`로 상향했습니다.

### 3단계 프로토타입 (Hioki 3532-50 · 노드형 실시간 감시 `lablive studio`)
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
lablive export latest -o out.xlsx --format xlsx     # 최신 회차(자식 포함) 다중 시트 내보내기
lablive estop --sim                                 # 전체 출력 장비 비상 OFF
```
