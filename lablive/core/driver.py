"""혼합형 장비 드라이버 계층: 역할(Capability) + YAML 명령 스펙 + Python 안전 훅.

- 단순 SCPI 명령은 <name>.yaml의 commands 맵에 선언한다.
- *OPC? 동기화, range 전환 순서, safe_off() 등 절차·안전 로직은 같은 폴더의
  <name>.py 훅 클래스(BaseDriver 상속)가 담당한다.
- 기본 내장 드라이버(lablive/drivers/) + 사용자 확장 폴더(<home>/drivers/)를
  자동 로드하며, 같은 이름의 사용자 드라이버가 내장 정의를 덮어쓸 수 있다.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from .bus import BaseBusTransport, BusManager, Priority, SerialBusTransport, SimBusTransport, VisaBusTransport

ROLES = ("source_meter", "optical_detector", "pulse_generator", "oscilloscope",
         "impedance_analyzer", "monochromator", "temperature_controller")

_SAFE_OFF_LABELS: dict[str, str] = {
    "verified_off": "OFF 확인",
    "unverified": "미확인",
    "failed": "실패 (미확인)",
    "passive": "출력 없음",
}

# Hioki restores its minimum test level and has no switchable OFF readback.
SWITCHABLE_OUTPUT_ROLES = frozenset({"source_meter", "pulse_generator", "temperature_controller"})


def run_status_label(status: str, summary: dict) -> str:
    """Keep acquisition status separate from the final shutdown result."""
    uncertain = [alias for alias, result in (summary.get("shutdown") or {}).items()
                 if result not in ("verified_off", "passive")]
    if uncertain:
        return f"{status} / OFF 미확인 ({', '.join(uncertain)})"
    return status


def safe_off_status_label(status: str) -> str:
    """장비 안전 종료 상태 코드를 사용자 표시용 문자열로 변환한다."""
    return _SAFE_OFF_LABELS.get(status, "미확인")


def safe_off_result(dev, ok: bool) -> str:
    """Command success alone is not evidence of an OFF readback."""
    status = getattr(dev, "last_safe_off_status", "unverified")
    if not ok:
        return "failed"
    return status if status in _SAFE_OFF_LABELS else "unverified"


def shutdown_devices_by_bus(
    dev_items: list[tuple[str, Any]],
    reason: str,
    log: Callable[[str], None],
) -> list[tuple[str, str, str, str]]:
    """물리 버스별로 병렬, 동일 버스 내에서는 직렬로 safe_off()를 실행한다.

    반환: [(alias, driver_name, address, status), ...] (입력 순서 유지)
    """
    if not dev_items:
        return []
    groups: dict[Any, list[tuple[int, str, Any]]] = {}
    for idx, (alias, dev) in enumerate(dev_items):
        worker = getattr(getattr(dev, "transport", None), "worker", None)
        gkey = getattr(worker, "key", None) or id(dev)
        groups.setdefault(gkey, []).append((idx, alias, dev))

    ordered: list[tuple[str, str, str, str] | None] = [None] * len(dev_items)
    res_lock = threading.Lock()

    def _safe_log(msg: str) -> None:
        try:
            log(msg)
        except Exception:  # noqa: BLE001
            pass

    def _run_group(items: list[tuple[int, str, Any]]) -> None:
        for idx, alias, dev in items:
            status = "failed"
            try:
                try:
                    ok = bool(dev.safe_off(reason=reason))
                except TypeError:
                    ok = bool(dev.safe_off())
                status = safe_off_result(dev, ok)
                if status == "failed":
                    _safe_log(f"!! [{alias}] safe_off() 확인 실패 (미확인) — 장비 전면 패널 확인 필요 !!")
                elif status == "unverified":
                    _safe_log(f"!! [{alias}] safe_off() 상태 미확인 — 장비 전면 패널 확인 필요 !!")
            except Exception as e:  # noqa: BLE001
                status = "failed"
                _safe_log(f"!! [{alias}] safe_off() 오류 (미확인): {e} !!")
            finally:
                with res_lock:
                    ordered[idx] = (alias, dev.spec.name, dev.address, status)

    if len(groups) <= 1:
        for items in groups.values():
            _run_group(items)
    else:
        threads = [
            threading.Thread(target=_run_group, args=(items,), name=f"estop-{gkey}", daemon=True)
            for gkey, items in groups.items()
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    return [r for r in ordered if r is not None]


@dataclass
class DriverSpec:
    name: str
    model: str
    roles: list[str]
    match_idn: list[str] = field(default_factory=list)
    transports: list[str] = field(default_factory=lambda: ["gpib"])
    defaults: dict[str, Any] = field(default_factory=dict)
    commands: dict[str, str] = field(default_factory=dict)
    limits_defaults: dict[str, dict[str, Any]] = field(default_factory=dict)
    outputs: list[str] = field(default_factory=list)
    hook_class: str = "Driver"
    source_path: str = ""
    hook_cls: type[BaseDriver] | None = None
    is_user: bool = False
    independent_channels: bool = False
    manual_output: bool = False
    version: str = ""
    yaml_sha256: str = ""
    hook_sha256: str = ""


class BaseDriver:
    """모든 플랫폼 드라이버의 공통 베이스."""

    def __init__(
        self,
        spec: DriverSpec,
        address: str,
        transport: BaseBusTransport,
        device_id: str | None = None,
    ):
        self.spec = spec
        self.address = address
        self.transport = transport
        self.device_id = device_id or f"{spec.name}@{address}"
        self.physical_id: str | None = None
        self.opc_sync = bool(spec.defaults.get("opc_sync", False))
        self.err_cmd = spec.commands.get("err_pop", ":SYST:ERR?")
        self.idn_cmd = spec.commands.get("idn", "*IDN?")
        self.last_safe_off_status: str = "unverified"

    # ---- 탈출구 (raw SCPI) ----
    def raw_write(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> None:
        self.transport.write(cmd, pause=pause, priority=priority)

    def raw_query(self, cmd: str, priority: Priority = Priority.CONTROL) -> str:
        return self.transport.query(cmd, priority=priority)

    def raw_ws(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> bool:
        return self.transport.write_opc(cmd, pause=pause, priority=priority)

    def run_cmd(self, name: str, priority: Priority = Priority.CONTROL, **kwargs: Any) -> Any:
        """YAML commands 맵의 명령 템플릿을 실행한다."""
        if name not in self.spec.commands:
            raise KeyError(f"드라이버 '{self.spec.name}'에 명령 '{name}'이 정의되어 있지 않음")
        cmd = self.spec.commands[name].format(**kwargs)
        if "?" in cmd:
            return self.raw_query(cmd, priority=priority)
        if self.opc_sync:
            return self.raw_ws(cmd, priority=priority)
        self.raw_write(cmd, priority=priority)
        return True

    # ---- 공통 인터페이스 ----
    def idn(self, priority: Priority = Priority.CONTROL) -> str:
        return self.raw_query(self.idn_cmd, priority=priority)

    def clear(self, priority: Priority = Priority.CONTROL) -> None:
        self.transport.clear(priority=priority)

    def errors(self, limit: int = 20, priority: Priority = Priority.CONTROL) -> list[str]:
        out: list[str] = []
        for _ in range(limit):
            e = self.raw_query(self.err_cmd, priority=priority)
            if not e or e.lstrip("+").startswith("0"):
                break
            out.append(e)
        return out

    def safe_off(self, reason: str = "finish") -> bool:
        """비상/종료 시 출력을 안전하게 끈다 (서브클래스에서 반드시 구현 권장)."""
        try:
            with self.transport.worker.emergency_stop(self.device_id, keep_latched=(reason == "estop")):
                if "output_off" in self.spec.commands:
                    self.raw_write(self.spec.commands["output_off"], priority=Priority.EMERGENCY)
                    self.last_safe_off_status = "unverified"
                elif SWITCHABLE_OUTPUT_ROLES.intersection(self.spec.roles) or "impedance_analyzer" in self.spec.roles:
                    self.last_safe_off_status = "unverified"
                else:
                    self.last_safe_off_status = "passive"
                return True
        except Exception:  # noqa: BLE001
            self.last_safe_off_status = "failed"
            return False

    def close(self) -> None:
        self.transport.close()

    def __repr__(self) -> str:
        return f"<{self.spec.name} ({self.spec.model}) @ {self.address} [{self.transport.transport}]>"


def _builtin_drivers_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "drivers"


def _load_hook_class(py_path: Path, class_name: str, spec_name: str, is_user: bool = False) -> type[BaseDriver] | None:
    if not is_user:
        mod = importlib.import_module(f"lablive.drivers.{py_path.stem}")
    else:
        mod_name = f"_lablive_driver_hook_{spec_name}_{abs(hash(str(py_path))) & 0xFFFF:x}"
        spec = importlib.util.spec_from_file_location(mod_name, str(py_path))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
    cls = getattr(mod, class_name, None)
    if cls is None or not isinstance(cls, type) or not issubclass(cls, BaseDriver):
        raise TypeError(f"{py_path}에 BaseDriver 상속 클래스 '{class_name}'가 없음")
    return cls


def _detect_transport(address: str, spec: DriverSpec) -> str:
    u = address.strip().upper()
    if u.startswith("GPIB"):
        return "gpib"
    if u.startswith("USB"):
        return "usb"
    if u.startswith("COM") or u.startswith("ASRL") or u.startswith("/DEV/"):
        return "rs232"
    if spec.transports:
        return spec.transports[0].lower()
    return "gpib"


class DriverRegistry:
    """내장 + 사용자 폴더의 YAML/Python 드라이버를 관리하는 레지스트리."""

    def __init__(self):
        self._specs: dict[str, DriverSpec] = {}

    def load_all(self, extra_dirs: tuple[str | os.PathLike[str], ...] = ()) -> DriverRegistry:
        self._specs.clear()
        dirs: list[tuple[Path, bool]] = [(_builtin_drivers_dir(), False)]
        for d in extra_dirs:
            if d:
                dirs.append((Path(d), True))
        for folder, is_user in dirs:
            if not folder.is_dir():
                continue
            for yaml_path in sorted(folder.glob("*.yaml")):
                try:
                    self._load_one(yaml_path, is_user=is_user)
                except Exception as e:  # noqa: BLE001
                    raise RuntimeError(f"드라이버 로드 실패 ({yaml_path}): {e}") from e
        return self

    def _load_one(self, yaml_path: Path, is_user: bool) -> None:
        content = yaml_path.read_bytes()
        raw = yaml.safe_load(content.decode("utf-8")) or {}
        if not isinstance(raw, dict) or not raw.get("name"):
            raise ValueError("YAML에 name 필드가 필요함")
        hook_name = str(raw.get("hook_class") or "Driver")
        py_path = yaml_path.with_suffix(".py")
        hook_cls = (
            _load_hook_class(py_path, hook_name, str(raw["name"]), is_user=is_user)
            if py_path.is_file()
            else BaseDriver
        )
        spec = DriverSpec(
            name=str(raw["name"]),
            model=str(raw.get("model") or raw["name"]),
            roles=[str(r) for r in (raw.get("roles") or [])],
            match_idn=[str(m) for m in (raw.get("match_idn") or [])],
            transports=[str(t).lower() for t in (raw.get("transports") or ["gpib"])],
            defaults=dict(raw.get("defaults") or {}),
            commands={str(k): str(v) for k, v in (raw.get("commands") or {}).items()},
            limits_defaults=dict(raw.get("limits_defaults") or {}),
            outputs=[str(o) for o in (raw.get("outputs") or [])],
            hook_class=hook_name,
            source_path=str(yaml_path),
            hook_cls=hook_cls or BaseDriver,
            is_user=is_user,
            version=str(raw.get("version") or ""),
            yaml_sha256=hashlib.sha256(content).hexdigest(),
            hook_sha256=hashlib.sha256(py_path.read_bytes()).hexdigest() if py_path.is_file() else "",
            independent_channels=raw.get("independent_channels") is True,
            manual_output=raw.get("manual_output") is True,
        )
        self._specs[spec.name] = spec

    def list(self) -> list[DriverSpec]:
        return list(self._specs.values())

    def get(self, name: str) -> DriverSpec:
        if name not in self._specs:
            avail = ", ".join(sorted(self._specs)) or "없음"
            raise KeyError(f"알 수 없는 드라이버 '{name}' (사용 가능: {avail})")
        return self._specs[name]

    def by_role(self, role: str) -> list[DriverSpec]:
        return [s for s in self._specs.values() if role in s.roles]

    def match_idn(self, idn_str: str) -> DriverSpec | None:
        up = (idn_str or "").upper()
        for spec in self._specs.values():
            if spec.match_idn and any(key.upper() in up for key in spec.match_idn):
                return spec
        return None

    def limits_defaults(self) -> dict[str, dict[str, dict[str, Any]]]:
        out: dict[str, dict[str, dict[str, Any]]] = {}
        for spec in self._specs.values():
            if spec.limits_defaults:
                out[spec.name] = {k: dict(v) for k, v in spec.limits_defaults.items()}
        return out

    def open_driver(
        self,
        driver_name: str,
        address: str,
        bus_manager: BusManager,
        sim: bool = False,
        device_id: str | None = None,
    ) -> BaseDriver:
        spec = self.get(driver_name)
        if spec.transports == ["sim"] and not sim:
            raise ValueError(f"{driver_name}: 모의 장비는 --sim 전용입니다.")
        worker = bus_manager.worker_for(address)
        dev_id = device_id or f"{spec.name}@{address}"
        cls = spec.hook_cls or BaseDriver
        tr: BaseBusTransport | None = None
        is_custom_transport = ("sdk" in spec.transports) or ("custom" in spec.transports)
        if hasattr(cls, "create_transport") and (is_custom_transport or not sim):
            tr = cls.create_transport(spec, address, worker, device_id=dev_id, sim=sim)
        if tr is None:
            if sim:
                tr = SimBusTransport(
                    address,
                    worker,
                    kind=spec.name,
                    device_id=dev_id,
                    shared_state=getattr(bus_manager, "_sim_shared", None),
                )
            else:
                kind = _detect_transport(address, spec)
                timeout = float(spec.defaults.get("timeout_s", 5.0))
                if kind == "rs232":
                    baud = int(spec.defaults.get("baud", 9600))
                    term = str(spec.defaults.get("term", "\r"))
                    eol = str(spec.defaults.get("eol", "\r")).encode("ascii")
                    tr = SerialBusTransport(
                        address, worker, baud=baud, term=term, eol=eol, timeout=timeout, device_id=dev_id
                    )
                else:
                    write_term = str(spec.defaults.get("write_term", "\n"))
                    read_term = spec.defaults.get("read_term", None)
                    chunk_size = spec.defaults.get("chunk_size", None)
                    tr = VisaBusTransport(
                        address,
                        worker,
                        timeout=timeout,
                        write_term=write_term,
                        read_term=read_term,
                        chunk_size=int(chunk_size) if chunk_size else None,
                        device_id=dev_id,
                    )
        return cls(spec, address, tr, device_id=dev_id)
