# lablive 개발 안내

진행 중인 개발을 이어갈 때는 [0.10.0 개발·배포 체크리스트](docs/LABLIVE_0.10.0_CHECKLIST.md)에서 작업 순서(00–11)·CLI 실행 원칙·출시 판정 기준을, [Antigravity 개발 인계](docs/HANDOFF.md)에서 현재 상태와 모의·현장 검증 범위를 먼저 확인합니다.

[개발 체크리스트](IMPROVEMENTS.md)에서 설계 결정과 우선순위를 확인하고, 아래에서 변경할 기능에 해당하는 문서와 코드부터 읽습니다. 경로는 저장소 루트 기준입니다.

| 작업 | 먼저 읽을 문서 | 코드 시작점 |
| --- | --- | --- |
| 0.10.0 개발·배포 순서 (00–11), CLI 실행 원칙, 출시 판정 | [0.10.0 체크리스트](docs/LABLIVE_0.10.0_CHECKLIST.md) | 체크리스트 단계별 대상 경로 참조 |
| ESTOP, 종료 경합, 장비 식별 | [안전 검증](docs/SAFETY.md) | `lablive/core/bus.py`, `lablive/drivers/` |
| Studio 노드, 그룹, 조건 분기 | [워크플로우 검증](docs/WORKFLOWS.md) | `lablive/core/flow.py` |
| 장비 드라이버, 레시피 | [설계 결정](docs/archive/ARCHITECTURE.md) | `lablive/drivers/`, `lablive/recipes/` |
| 플랫폼 CLI, 저장, 내보내기 | [명령과 사용 예](docs/PLATFORM.md) | `lablive/cli/platform.py`, `lablive/core/store.py` |
| 기존 LED 명령과 측정 | [LED 사용 설명서](docs/archive/LED.md) | `pyproject.toml`의 `led-*` 진입점 |
| Windows 배포 | [0.10.0 체크리스트](docs/LABLIVE_0.10.0_CHECKLIST.md) (09–11) · [배포 전 점검](IMPROVEMENTS.md) | `packaging/installer.nsi`, `packaging/build_windows.bat`, `packaging/lablive.spec` |

## 변경 검증

- 저장소 루트에서 [개발 환경](README.md)을 준비합니다. 관련 단위 테스트는 `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v`로 실행해 대상 테스트가 실제로 수집됐는지 확인합니다. Studio 변경은 `lablive studio --sim`으로 재현합니다.
- 장비 출력과 중단 동작은 모의 장비에서 먼저 확인합니다. 시뮬레이션 결과와 실장비 검증 결과를 구분해 기록합니다.
- 완료 조건을 검증한 항목은 해당 문서에서 체크하고 테스트 이름이나 커밋을 남깁니다. 0.10.0 개발·배포 항목은 [0.10.0 체크리스트](docs/LABLIVE_0.10.0_CHECKLIST.md)에 증거와 작업 종료 기록을 남기며, 우선순위별 목록은 한 곳에서만 관리합니다.
- 과거의 결정이나 오류 원인이 필요하면 [개발 기록](docs/archive/DEVELOPMENT_LOG.md)에서 찾아봅니다. 장기 확장 항목은 [로드맵](docs/ROADMAP.md)에 둡니다.
