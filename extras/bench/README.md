# Bench Diagnostics & Measurement Scripts (`extras/bench`)

NI GPIB-USB-HS / USBTMC 환경에서 **Agilent 81110A(펄스 발생기)**, **Agilent DSO6104A(오실로스코프)**, **Keithley 2400(SMU)** 의 통신 점검·자가 진단·타이밍 검증·케이블 TDR·ITO 경로 측정을 수행하는 벤치 스크립트 모음입니다.

## 장비 주소 및 요구 사항

| 장비 | 기본 주소 / 인터페이스 | 비고 |
|---|---|---|
| Agilent 81110A | `GPIB0::10::INSTR` | 81111A 출력 모듈, 50 Ω 출력 |
| Agilent DSO6104A | `GPIB0::15::INSTR` 또는 `USB0::0x0957::0x1754::<SERIAL>::INSTR` | 파형 대용량 전송은 USBTMC 권장 |
| Keithley 2400 | `GPIB0::24::INSTR` (전면 `MENU → COMMUNICATION → GPIB`) | `lablive.Keithley2400` 드라이버 공유 |

- 필수 드라이버 및 패키지: **NI-488.2 + NI-VISA**, `pip install pyvisa`
- `gpib_2400.py`는 저장소 루트의 `lablive/keithley2400.py`·`lablive/gpibdev.py`를 직접 사용하며, `pyvisa`만 설치된 환경에서도 단독 실행됩니다.

---

### 실험실별 USB 주소 설정

`<SERIAL>`은 예시입니다. `tdr_cable.py`, `ito_link_test.py`, `precise_timing.py`, `pulse_scope_test.py`, `scope_usb_test.py`를 실행할 때는 로컬 터미널에서 스코프 주소를 설정합니다. PowerShell에서 첫 줄을 실행하고 출력된 목록에서 사용할 DSO6104A를 확인한 뒤 두 번째 줄의 예시 전체를 해당 주소로 바꿉니다.

```powershell
python -c "import pyvisa; print(pyvisa.ResourceManager().list_resources('USB?*INSTR'))"
$env:LABLIVE_SCOPE_ADDR = 'USB0::0x0957::0x1754::<SERIAL>::INSTR'
```

주소가 없거나 검색 목록과 일치하지 않으면 중단합니다. `pulse_scope_test.py`의 첫 번째 인자와 `scope_usb_test.py`의 세 번째 인자로 직접 지정한 리소스가 있으면 그 값을 우선합니다. 실제 주소와 터미널 출력은 공개 예제에 복사하지 마세요.

## 역할별 스크립트 안내

### 1. GPIB / USB 통신 점검 및 무결성 진단

| 파일 | 역할 | 설정 변경 / 출력 | 실행 예시 |
|---|---|---|---|
| `gpib_scan.py` | `list_resources()`에 의존하지 않고 `GPIB0` 주소 1~30번을 직접 순회하며 `IFC` 전송 후 `*IDN?` 응답을 조회 | 없음 (읽기 전용) | `python gpib_scan.py` |
| `gpib_check.py` | 검색된 모든 GPIB 장비의 `*IDN?`, `*STB?`/`*ESR?`, `:SYST:ERR?` 큐, 81110A `OUT1`/`OUT2` 상태, DSO6104A 옵션·트리거 상태 확인 | 없음 (읽기 전용) | `python gpib_check.py` |
| `gpib_health.py` | 81110A(`GPIB 10`) + DSO6104A(`GPIB 15`) 2단계 건강 점검: `*TST?` 자가 진단, 81110A `:CAL?` 타이밍 자가 교정, 스코프 CH1~4 임피던스·50 Ω 보호 상태 | 출력 ON / `*RST` 없음 (스코프 입력 케이블 분리 권장) | `python gpib_health.py` |
| `gpib_integrity.py` | 지정된 GPIB/USB/LAN 장비에 `*IDN?`을 N회(기본 500회) 반복 송수신해 응답 불일치 시 바이트별 XOR(뒤집힌 비트) 분석 | `*CLS`만 전송 | `python gpib_integrity.py 1000 GPIB0::10::INSTR GPIB0::24::INSTR` |
| `scope_usb_test.py` | DSO6104A USBTMC 연결 검증: `*IDN?` N회 반복 + STOP 상태 1000점 바이너리 파형 M회 반복 읽기 바이트·비트 대조 | CH1 Probe Comp 연결 권장, 종료 시 STOP | `python scope_usb_test.py 2000 200` |

### 2. Keithley 2400 GPIB 명령 모드

| 파일 | 역할 | 설정 변경 / 출력 | 실행 예시 |
|---|---|---|---|
| `gpib_2400.py` | `lablive`의 `Keithley2400` 드라이버를 활용한 2400 GPIB(및 RS-232) 제어 도구: 읽기 전용 `status`, 버스 `scan`, 비상 `off`, SCPI 단발 `cmd`, 대화형 `repl`, 안전 검증 포함 `source-i`/`source-v`, `speed` 속도 측정 | `status`/`scan` 읽기 전용, 구동 모드는 종료·오류 시 자동 `safe_off()` | 아래 명령 예시 참고 |

```powershell
python gpib_2400.py                                         # GPIB 2400 읽기 전용 상태 점검
python gpib_2400.py scan                                    # GPIB 버스 장비 탐색
python gpib_2400.py off                                     # 비상/안전 OUTPUT OFF
python gpib_2400.py cmd "*IDN?" ":OUTP?" ":SYST:ERR?"       # SCPI 명령/쿼리 단발 실행
python gpib_2400.py repl                                    # 대화형 GPIB 명령 콘솔
python gpib_2400.py source-i -i 0.01 -c 12 -n 5             # 정전류 10 mA, 상한 12 V 구동·측정 후 OFF
python gpib_2400.py source-v -v 5.0 --ilim 0.01 -n 5        # 정전압 5 V, 전류 제한 10 mA 구동·측정 후 OFF
python gpib_2400.py speed -n 30                             # GPIB 통신·:READ?(NPLC 1/0.1) 속도 측정
python gpib_2400.py --sim repl                              # 장비 없이 시뮬레이터 연습
```

### 3. 81110A 펄스 발생기 + DSO6104A 정밀 검증

| 파일 | 역할 | 연결 및 안전 | 산출물 |
|---|---|---|---|
| `pulse_scope_test.py` | 81110A VFO/PLL 주기·폭·전압 레벨(`VTOP`/`VBAS`)·상승/하강 시간(5 ns, 2 ns)·스코프 하드웨어 카운터를 81111A 사양과 비교 | `81110A OUT1 → 스코프 CH1 (50 Ω)` 직결, 0~1.0 V, 종료 시 `OUT1/2 OFF` | `pulse_scope_results.csv` |
| `precise_timing.py` | 스코프 RAW 수집 메모리 원본(최대 200만 점)에서 50% 교차 시각 선형 보간으로 주기(최소제곱)·폭·지터를 정밀 산출. 동일 조건 VFO/PLL 주기 비로 스코프 타임베이스 오차 상쇄 | `81110A OUT1 → 스코프 CH1 (50 Ω)` 직결, 0~1.0 V, 종료 시 `OUT1/2 OFF` | `precise_timing_results.csv`, 이상/덤프 시 `raw_*.bin`/`.txt` |

### 4. 케이블 TDR 및 ITO 연결부 특성 측정

| 파일 | 역할 | 연결 및 절차 | 산출물 |
|---|---|---|---|
| `tdr_cable.py` | 동축 케이블(RG-55 등) 시간 영역 반사(TDR) 점검: 개방 끝단 반사 계단에서 왕복 지연(ns)과 특성 임피던스 $Z_0$ 추정 (`python tdr_cable.py <이름> [반복]`) | `81110A OUT1 → BNC T (CH1 1 MΩ) → 검사 케이블 (끝 개방)` | `tdr_result.csv` (누적), `tdr_wave_<이름>_<k>.csv` |
| `ito_link_test.py` | ITO 2단자 연결부의 경로 저항 $R$, 상승/하강 지연(ps), 10–90% 상승 시간 측정. `cal`(배럴 직결 보정) 후 `meas`(보정값 차감) 순서로 실행 | `81110A OUT1 → BNC T → (CH1 1 MΩ, ITO → CH2 50 Ω/1 MΩ)` | `ito_cal.json`, `ito_link_results.csv` |

```powershell
# 케이블 TDR
python tdr_cable.py nA1 3

# ITO 경로 보정 → 측정
python ito_link_test.py cal 0.5 20 FIFT
python ito_link_test.py meas 0.5 20 FIFT
```

---

## 생성 데이터 파일 관리

측정 실행 시 생성되는 `*.csv`, `raw_*.bin`, `raw_*.txt`, `ito_cal.json`은 로컬 결과 데이터로 `.gitignore`에서 제외되어 있습니다.
