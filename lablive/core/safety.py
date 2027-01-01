"""2단계 안전 검증(경고 체크 / 절대 상한 차단) 및 관리자 PIN 잠금 limits.json."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

_PBKDF2_ITERS = 200_000


def _validate_limits(warn, hard):
    if any(v is not None and not math.isfinite(float(v)) for v in (warn, hard)):
        raise ValueError("경고 기준과 절대 상한은 유한한 값이어야 합니다.")


class HardLimitError(RuntimeError):
    """절대 상한 초과 — 사용자 확인 체크로도 우회할 수 없음."""


class WarningAckRequiredError(RuntimeError):
    """경고 기준 초과 — 실행 전 '숙지했습니다' 확인 체크가 필요함."""


@dataclass
class SafetyCheck:
    driver: str
    param: str
    value: float
    label: str = ""


@dataclass
class SafetyIssue:
    level: str  # "warn" | "hard"
    driver: str
    param: str
    value: float
    limit: float
    unit: str
    label: str

    def message(self) -> str:
        u = f" {self.unit}" if self.unit else ""
        tag = "절대 상한 초과" if self.level == "hard" else "경고 기준 초과"
        lbl = f" ({self.label})" if self.label else ""
        return f"[{tag}] {self.driver}.{self.param}{lbl}: 요청 {self.value:g}{u} > 한계 {self.limit:g}{u}"


@dataclass
class SafetyReport:
    hard_violations: list[SafetyIssue] = field(default_factory=list)
    warnings: list[SafetyIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.hard_violations and not self.warnings


def _hash_pin(pin: str, salt_hex: str | None = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, _PBKDF2_ITERS)
    return f"pbkdf2_sha256${salt.hex()}${dk.hex()}"


def _verify_pin_hash(pin: str, stored: str | None) -> bool:
    if not stored or not pin:
        return False
    parts = stored.split("$")
    if len(parts) != 3 or parts[0] != "pbkdf2_sha256":
        return False
    expected = _hash_pin(pin, salt_hex=parts[1])
    return hmac.compare_digest(expected, stored)


class LimitsStore:
    """limits.json 관리 (해시된 관리자 PIN 잠금 + 변경 감사 로그)."""

    def __init__(self, path: str | os.PathLike[str], defaults: dict[str, dict[str, dict[str, Any]]] | None = None):
        self.path = Path(path)
        self._defaults = defaults or {}
        self.data = self.load()

    def load(self) -> dict[str, Any]:
        if self.path.is_file():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw.setdefault("admin_pin_hash", None)
                raw.setdefault("drivers", {})
                # 새로 추가된 드라이버 기본값 보충 (기존 값은 유지)
                changed = False
                for drv, params in self._defaults.items():
                    if drv not in raw["drivers"]:
                        raw["drivers"][drv] = {k: dict(v) for k, v in params.items()}
                        changed = True
                if changed:
                    self._save(raw)
                self.data = raw
                return raw
        data = {
            "admin_pin_hash": None,
            "drivers": {drv: {k: dict(v) for k, v in params.items()} for drv, params in self._defaults.items()},
        }
        self._save(data)
        self.data = data
        return data

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def has_pin(self) -> bool:
        return bool(self.data.get("admin_pin_hash"))

    def verify_pin(self, pin: str) -> bool:
        return _verify_pin_hash(pin, self.data.get("admin_pin_hash"))

    def set_admin_pin(
        self,
        new_pin: str,
        old_pin: str | None = None,
        operator: str = "admin",
        reason: str = "PIN 설정",
        store: Any = None,
    ) -> None:
        if not new_pin or len(new_pin) < 4:
            raise ValueError("관리자 PIN/비밀번호는 4자 이상이어야 함")
        if self.has_pin() and not self.verify_pin(old_pin or ""):
            raise PermissionError("기존 관리자 PIN/비밀번호가 일치하지 않음")
        existed = self.has_pin()
        self.data["admin_pin_hash"] = _hash_pin(new_pin)
        self._save(self.data)
        if store is not None:
            store.log_audit(
                event_type="pin_change",
                operator=operator or "admin",
                target="limits.admin_pin",
                old_obj={"set": existed},
                new_obj={"set": True},
                reason=reason or "PIN 설정",
            )

    def update_limit(
        self,
        driver: str,
        param: str,
        warn: float | None,
        hard: float | None,
        pin: str,
        operator: str,
        reason: str,
        store: Any = None,
        unit: str | None = None,
    ) -> dict[str, Any]:
        if not self.has_pin():
            raise PermissionError("관리자 PIN이 설정되지 않음 — 먼저 'lablive limits init-pin' 실행")
        if not self.verify_pin(pin):
            raise PermissionError("관리자 PIN/비밀번호가 일치하지 않음")
        if not operator or not operator.strip():
            raise ValueError("변경자 이름(--operator)은 필수")
        if not reason or not reason.strip():
            raise ValueError("변경 사유(--reason)는 필수")

        drv_map = self.data.setdefault("drivers", {}).setdefault(driver, {})
        old_entry = dict(drv_map.get(param) or {})
        new_warn = warn if warn is not None else old_entry.get("warn")
        new_hard = hard if hard is not None else old_entry.get("hard")
        _validate_limits(new_warn, new_hard)
        if new_warn is not None and new_hard is not None and float(new_warn) > float(new_hard):
            raise ValueError(f"경고 기준({new_warn})은 절대 상한({new_hard})보다 클 수 없음")
        new_entry: dict[str, Any] = {
            "warn": float(new_warn) if new_warn is not None else None,
            "hard": float(new_hard) if new_hard is not None else None,
            "unit": unit if unit is not None else old_entry.get("unit", ""),
        }
        drv_map[param] = new_entry
        self.data["updated_at"] = datetime.now().isoformat(timespec="seconds")
        self._save(self.data)
        if store is not None:
            store.log_audit(
                event_type="limit_change",
                operator=operator.strip(),
                target=f"{driver}.{param}",
                old_obj=old_entry,
                new_obj=new_entry,
                reason=reason.strip(),
            )
        return new_entry


class SafetyGate:
    """레시피 실행 전 안전 검증기 (2단계: 경고 체크 / 절대 상한 차단)."""

    @staticmethod
    def evaluate(checks: list[SafetyCheck], limits_data: dict[str, Any]) -> SafetyReport:
        report = SafetyReport()
        drv_limits = (limits_data or {}).get("drivers") or {}
        for chk in checks:
            val = abs(float(chk.value))
            if not math.isfinite(val):
                raise ValueError(f"{chk.driver}.{chk.param}: 유한한 설정값이 필요합니다.")
            entry = (drv_limits.get(chk.driver) or {}).get(chk.param)
            if not entry:
                continue
            unit = str(entry.get("unit") or "")
            hard = entry.get("hard")
            warn = entry.get("warn")
            _validate_limits(warn, hard)
            if hard is not None and val > float(hard) + 1e-12:
                report.hard_violations.append(
                    SafetyIssue("hard", chk.driver, chk.param, float(chk.value), float(hard), unit, chk.label)
                )
            elif warn is not None and val > float(warn) + 1e-12:
                report.warnings.append(
                    SafetyIssue("warn", chk.driver, chk.param, float(chk.value), float(warn), unit, chk.label)
                )
        return report
