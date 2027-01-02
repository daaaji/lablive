"""Shared ESTOP verdict for CLI, launcher and Studio."""
from dataclasses import dataclass

from .bench import EstopRequest
from .driver import safe_off_status_label
from .identity import address_key
from .reservations import ReservationBook


@dataclass
class EstopReport:
    ok: bool
    summary: str
    devices: list[dict[str, str]]

    def output_state(self, key: str):
        """A driver-only toggle must not inherit a sibling device's readback."""
        driver, _, addr = key.partition("@")
        matches = [d for d in self.devices if d["driver"] == driver
                   and (not addr or address_key(d["address"]) == address_key(addr))]
        if len(matches) == 1 and matches[0]["status"] == "verified_off":
            return False
        return None


def perform_estop(shutdown, registry, sim: bool, request: EstopRequest | None, *,
                  bench_path, store_factory, operator: str, registry_error=None) -> EstopReport:
    reasons = {}
    warnings = []
    claimed = set()
    try:
        claimed = ReservationBook(bench_path, sim).active_addresses()
    except Exception as exc:
        reasons["claims_unknown"] = f"활성 장비 목록 미확인 ({exc})"

    # Neither audit storage nor an incomplete inventory may prevent the OFF attempt.
    try:
        rows = shutdown(registry, sim, request, warn=warnings.append)
    except Exception as exc:
        rows = []
        reasons["shutdown_failed"] = f"정지 처리 실패 ({exc})"

    if registry_error:
        reasons["registry_failed"] = f"드라이버 목록 불완전 ({registry_error})"
    owned = {address_key(a) for a in request.owned} if request else set()
    if warnings:
        reasons["scan_failed"] = "장비 검색 실패 또는 일부 누락"

    devices = []
    seen = set()
    passive = set()
    for name, addr, status in rows:
        if name == "장비 검색":
            reasons["scan_failed"] = "장비 검색 실패 또는 일부 누락"
            continue
        if name == "연결 대기 시간 초과":
            reasons["opening_timeout"] = name
            warnings.append(f"{name} ({addr})")
            continue
        if name == "활성 장비":
            if addr == "-":
                reasons["shutdown_failed"] = "활성 장비 정지 처리 실패"
            continue
        seen.add(address_key(addr))
        if status == "passive":
            passive.add(address_key(addr))
            continue
        devices.append(dict(driver=name, address=addr, status=status))
        if status != "verified_off":
            reasons["device_unconfirmed"] = "장비 OFF 미확인"
    external = claimed - passive
    if external:
        reasons["process_unconfirmed"] = "별도 실행의 중단 미확인 (" + ", ".join(sorted(external)) + ")"
    for addr in sorted((external | owned) - seen):
        reasons["active_missing"] = "활성 장비 확인 누락"
        devices.append(dict(driver="활성 장비", address=addr, status="unverified"))
    if not devices:
        reasons["no_targets"] = "확인할 출력 장비 없음"

    result = dict(scope="device_off", ok=not reasons, target_count=len(devices),
                  devices=devices, reasons=list(reasons), warnings=warnings,
                  external_addresses=sorted(external), local_stop_requested=request is not None)
    try:
        store_factory().log_audit(event_type="estop", operator=operator, target="all",
                                  new_obj=result, reason="비상 OFF")
    except Exception as exc:
        reasons["audit_failed"] = f"감사 기록 실패 ({exc})"

    lines = [f"ESTOP 출력 대상 {len(devices)}건"]
    for d in devices:
        lines.append(f"  ESTOP {d['driver']} @ {d['address']}: {safe_off_status_label(d['status'])}")
    lines.extend(reasons.values())
    lines.extend(warnings)
    if request is not None:
        lines.append("현재 실행에 중단 요청 전달 (종료 여부는 실행 기록 확인)")
    lines.append("다른 프로세스의 실행 중단 및 재출력 방지는 미확인입니다.")
    return EstopReport(not reasons, "\n".join(lines), devices)
