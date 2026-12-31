# lablive 0.9.0b8 (beta)

[개발 체크리스트](IMPROVEMENTS.md) · [0.10.0 체크리스트](docs/LABLIVE_0.10.0_CHECKLIST.md) · [현재 개발 인계](docs/HANDOFF.md) · [개발 기록](docs/archive/DEVELOPMENT_LOG.md) · [MIT License](LICENSE)

lablive는 여러 제조사의 계측기를 하나의 측정 순서로 묶고, 측정 결과를 회차별로 저장하는 Python 프로그램입니다. CLI에서 레시피를 실행하거나 Studio에서 노드를 연결해 측정값을 실시간으로 볼 수 있습니다.

| 하려는 작업 | 문서 |
| --- | --- |
| 장비 연결, 레시피 실행, Studio, 데이터 내보내기 | [범용 계측 플랫폼](docs/PLATFORM.md) |
| 외부 도구로 Studio 워크플로우 작성 | [형식 v1](docs/WORKFLOWS.md#워크플로우-json-형식-v1) · [JSON Schema](lablive/core/workflow.schema.json) · [입출력 목록](docs/workflow/ports.v1.json) · [예제](docs/workflow/example.v1.json) |
| 다른 PC에서 측정 현황 조회 | [원격 읽기 전용 모니터](docs/PLATFORM.md#원격-읽기-전용-모니터) |
| Keithley 2400과 Newport 1936-R로 LED 구동, 안정화 판정, 펄스 측정 | [LED 사용 설명서](docs/archive/LED.md) |
| 기능 변경, 테스트, 배포 준비 | [작업별 개발 안내](AGENTS.md) · [0.10.0 개발·배포 체크리스트](docs/LABLIVE_0.10.0_CHECKLIST.md) |

## 장비 없이 Studio 실행

저장소 루트에서 가상환경을 활성화한 뒤 실행합니다.

```sh
python -m pip install -e ".[studio]"
lablive studio --sim
```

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
