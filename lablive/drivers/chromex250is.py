"""NEO Chromex 250is 모노크로메이터/스펙트로그래프 드라이버 훅.

통신 규약 (Neo-Chromex-Control 실측 기준):
- FTDI FT2232H (VID 0403 / PID 6010) A 채널, 115200 8N1, 흐름 제어 없음
- 송신: `명령[ 인수]\\r`
- 수신: 에코 + 줄들(LF CR 종단) + 프롬프트 `>`
- 영구/보정 변경 명령(FC, CG, DA~DM, PU)은 드라이버 레벨에서 차단
- safe_off() 시 0 nm(0차 강한 빛)로 이동하지 않고 현재 파장을 유지하며 passive 처리
"""
from __future__ import annotations

import math
import re
import threading
import time
from typing import Any

from ..core.bus import BaseBusTransport, Priority
from ..core.driver import BaseDriver

FTDI_VID = 0x0403
FT2232H_PID = 0x6010
PROBE_MARKERS = ("CHROMEX", "MODEL NAME")

# 영구/보정 변경 명령 — 자동/직접 호출 모두 기본 차단
BLOCKED_PERSISTENT_CMDS: frozenset[str] = frozenset(
    {"FC", "CG", "DA", "DB", "DC", "DG", "DH", "DI", "DJ", "DE", "DX", "DM", "PU"}
)

_C_NM_THZ = 299792.458  # c [nm * THz]
_HC_EV_NM = 1239.841984  # h*c [eV * nm]
_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d*)?(?:[Ee][-+]?\d+)?")


def wavelength_to_photon_freq_thz(wavelength_nm: float) -> float:
    """파장(nm)을 광자 주파수(THz)로 변환. 0 이하 또는 비유한 값은 NaN."""
    wl = float(wavelength_nm)
    if not math.isfinite(wl) or wl <= 0.0:
        return math.nan
    return _C_NM_THZ / wl


def wavelength_to_photon_energy_ev(wavelength_nm: float) -> float:
    """파장(nm)을 광자 에너지(eV)로 변환. 0 이하 또는 비유한 값은 NaN."""
    wl = float(wavelength_nm)
    if not math.isfinite(wl) or wl <= 0.0:
        return math.nan
    return _HC_EV_NM / wl


def clean_prompt_response(cmd: str, raw: str) -> str:
    """NEO Chromex 250is 응답에서 에코, 빈 줄, `>`, `@` 프롬프트 마커를 제거."""
    text = (raw or "").replace("\n\r", "\n").replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.rstrip() for ln in text.split("\n")]
    if lines and lines[0].strip() == cmd.strip():
        lines = lines[1:]
    lines = [ln for ln in lines if ln.strip() not in ("", ">", "@")]
    return "\n".join(lines)


def parse_qm_config(text: str) -> dict[str, str]:
    """`QM` 응답 텍스트를 {정규화된 키: 값} 딕셔너리로 파싱."""
    out: dict[str, str] = {}
    for ln in (text or "").splitlines():
        if ":" in ln:
            k, v = ln.split(":", 1)
            norm_k = " ".join(k.split())
            if norm_k:
                out[norm_k] = v.strip()
    return out


def _cmd_head(cmd: str) -> str:
    parts = (cmd or "").strip().split(None, 1)
    return parts[0].upper() if parts else ""


def _check_not_blocked(cmd: str) -> None:
    head = _cmd_head(cmd)
    if head in BLOCKED_PERSISTENT_CMDS:
        raise ValueError(f"Chromex 250is 영구/보정 변경 명령은 차단되어 있습니다: {head}")


class ChromexSerialTransport(BaseBusTransport):
    """`명령\\r` 송신 → `>` 프롬프트까지 수신하는 직렬 전송 (BusWorker 호환)."""

    transport = "rs232"

    def __init__(
        self,
        address: str,
        worker: Any,
        baud: int = 115200,
        timeout: float = 30.0,
        move_timeout: float = 180.0,
        device_id: str | None = None,
    ):
        super().__init__(address, worker, device_id=device_id)
        import serial

        self._serial_mod = serial
        self.baud = int(baud)
        self.timeout = float(timeout)
        self.move_timeout = float(move_timeout)
        self.io_errors = (OSError, serial.SerialException, TimeoutError)
        self._lock = threading.Lock()
        self._ser: Any = None
        self._open()

    def _open(self) -> None:
        def _do() -> None:
            ser = self._serial_mod.Serial(self.address, self.baud, timeout=0.1, write_timeout=2.0)
            try:
                ser.dtr = True
                ser.rts = True
            except OSError:
                pass
            time.sleep(0.2)
            ser.reset_input_buffer()
            self._ser = ser
            # 프롬프트 동기화 (무응답이어도 무시)
            try:
                self._exchange_unlocked("", timeout=2.0, check=False)
            except TimeoutError:
                pass

        self._run(_do, priority=Priority.CONTROL)

    def _exchange_unlocked(self, cmd: str, timeout: float | None = None, check: bool = True) -> str:
        if self._ser is None or not self._ser.is_open:
            raise OSError(f"포트가 열려 있지 않음: {self.address}")
        wait_s = self.timeout if timeout is None else float(timeout)
        with self._lock:
            self._ser.reset_input_buffer()
            self._ser.write((cmd + "\r").encode("ascii"))
            buf = b""
            t0 = time.monotonic()
            while True:
                chunk = self._ser.read(4096)
                if chunk:
                    buf += chunk
                    if buf.rstrip(b"\r\n \t").endswith(b">"):
                        break
                if time.monotonic() - t0 > wait_s:
                    raise TimeoutError(f"'{cmd}': {wait_s}s 내 프롬프트(>) 없음")
        text = clean_prompt_response(cmd, buf.decode("ascii", "replace"))
        if check and "ERROR" in text.upper():
            raise RuntimeError(f"Chromex 명령 오류 '{cmd}': {text}")
        return text

    def clear(self, priority: Priority = Priority.CONTROL) -> None:
        def _do() -> None:
            if self._ser is not None and self._ser.is_open:
                self._ser.reset_input_buffer()

        self._run(_do, priority=priority)

    def write(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> None:
        self.query(cmd, priority=priority)
        if pause > 0:
            time.sleep(pause)

    def query(self, cmd: str, priority: Priority = Priority.CONTROL) -> str:
        head = _cmd_head(cmd)
        timeout = self.move_timeout if head in ("GW", "GS", "SW", "IE", "IX", "RG", "RE", "MS") else self.timeout
        return self._run(lambda: self._exchange_unlocked(cmd, timeout=timeout, check=True), priority=priority)

    def write_opc(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> bool:
        self.query(cmd, priority=priority)
        if pause > 0:
            time.sleep(pause)
        return True

    def send_bang(self, priority: Priority = Priority.CONTROL) -> str:
        """원본 Chromex 프로토콜 호환 옵션: 이동 명령 후 `!` 시작 문자 송신."""
        return self._run(lambda: self._exchange_unlocked("!", timeout=self.move_timeout, check=True), priority=priority)

    def reopen(self, priority: Priority = Priority.EMERGENCY) -> None:
        self.close()
        self._open()

    def close(self) -> None:
        def _do() -> None:
            if self._ser is not None:
                try:
                    self._ser.close()
                finally:
                    self._ser = None

        self._run(_do, priority=Priority.EMERGENCY)


class Driver(BaseDriver):
    def __init__(self, spec, address, transport, device_id=None):
        super().__init__(spec, address, transport, device_id=device_id)
        self._arg_sep: str = str(spec.defaults.get("arg_sep", " "))
        self._send_bang: bool = bool(spec.defaults.get("send_bang", False))
        self._config_cache: dict[str, str] = {}
        self._current_grating: int | None = None
        self._current_wl_nm: float | None = None

    @classmethod
    def create_transport(
        cls,
        spec: Any,
        address: str,
        worker: Any,
        device_id: str | None = None,
        sim: bool = False,
    ) -> BaseBusTransport | None:
        if sim:
            return None
        return ChromexSerialTransport(
            address=address,
            worker=worker,
            baud=int(spec.defaults.get("baud", 115200)),
            timeout=float(spec.defaults.get("timeout_s", 30.0)),
            move_timeout=float(spec.defaults.get("move_timeout_s", 180.0)),
            device_id=device_id,
        )

    def raw_write(self, cmd: str, pause: float = 0.0, priority: Priority = Priority.CONTROL) -> None:
        _check_not_blocked(cmd)
        super().raw_write(cmd, pause=pause, priority=priority)

    def raw_query(self, cmd: str, priority: Priority = Priority.CONTROL) -> str:
        _check_not_blocked(cmd)
        return super().raw_query(cmd, priority=priority)

    def errors(self, limit: int = 1, priority: Priority = Priority.CONTROL) -> list[str]:
        # Chromex 250is는 *ESR? / :SYST:ERR? 큐가 없으며 명령 응답에 ERROR를 반환한다.
        return []

    def query_config(self, priority: Priority = Priority.CONTROL) -> dict[str, str]:
        text = self.raw_query("QM", priority=priority)
        cfg = parse_qm_config(text)
        if not cfg:
            raise ValueError(f"QM 응답 해석 실패: {text!r}")
        self._config_cache = cfg
        try:
            self._current_grating = int(float(cfg["Current Grating"]))
        except (KeyError, ValueError):
            pass
        try:
            self._current_wl_nm = float(cfg["Current Wavelength"])
        except (KeyError, ValueError):
            pass
        return dict(cfg)

    def idn(self, priority: Priority = Priority.CONTROL) -> str:
        cfg = self.query_config(priority=priority)
        model = cfg.get("Model Name", "").strip()
        fw = cfg.get("Firmware Version", "").strip()
        if not model:
            raise ValueError("Chromex 250is QM 응답에 Model Name이 없습니다")
        return f"NEO,{model},FW{fw}" if fw else f"NEO,{model}"

    def max_wavelength_nm(self, grating: int | None = None) -> float | None:
        g = grating if grating is not None else self._current_grating
        if g is None:
            return None
        raw = self._config_cache.get(f"Grating {g} Maximum Wavelength")
        if raw is None:
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    def wavelength(self, priority: Priority = Priority.CONTROL) -> float:
        text = self.raw_query("QW", priority=priority)
        m = re.search(r"([-+]?\d+(?:\.\d+)?)\s*nm", text, re.I)
        if not m:
            m = _NUM_RE.search(text or "")
        if not m:
            raise ValueError(f"QW 응답 해석 실패: {text!r}")
        wl = float(m.group(1) if m.lastindex else m.group())
        self._current_wl_nm = wl
        return wl

    def scan_speed(self, priority: Priority = Priority.CONTROL) -> float:
        text = self.raw_query("QS", priority=priority)
        m = _NUM_RE.search(text or "")
        if not m:
            raise ValueError(f"QS 응답 해석 실패: {text!r}")
        return float(m.group())

    def entrance_slit(self, priority: Priority = Priority.CONTROL) -> int:
        text = self.raw_query("QE", priority=priority)
        m = _NUM_RE.search(text or "")
        if not m:
            raise ValueError(f"QE 응답 해석 실패: {text!r}")
        return int(float(m.group()))

    def exit_slit(self, priority: Priority = Priority.CONTROL) -> int:
        text = self.raw_query("QX", priority=priority)
        m = _NUM_RE.search(text or "")
        if not m:
            raise ValueError(f"QX 응답 해석 실패: {text!r}")
        return int(float(m.group()))

    def _move_cmd(self, verb: str, arg: str, priority: Priority = Priority.CONTROL) -> str:
        cmd = f"{verb}{self._arg_sep}{arg}"
        resp = self.raw_query(cmd, priority=priority)
        if self._send_bang and hasattr(self.transport, "send_bang"):
            self.transport.send_bang(priority=priority)
        return resp

    def set_wavelength(self, nm: float, priority: Priority = Priority.CONTROL) -> float:
        wl = float(nm)
        if not math.isfinite(wl) or wl < 0.0:
            raise ValueError(f"파장은 0 nm 이상이어야 합니다: {nm!r}")
        if not self._config_cache:
            self.query_config(priority=priority)
        max_wl = self.max_wavelength_nm()
        if max_wl is not None and wl > max_wl:
            raise ValueError(
                f"그레이팅 G{self._current_grating} 최대 파장({max_wl:g} nm) 초과: {wl:g} nm"
            )
        self._move_cmd("GW", f"{wl:.3f}", priority=priority)
        self._current_wl_nm = wl
        return wl

    def set_grating(self, n: int, priority: Priority = Priority.CONTROL) -> int:
        g = int(n)
        if g not in (1, 2, 3):
            raise ValueError(f"그레이팅 번호는 1, 2, 3 중 하나여야 합니다: {n!r}")
        self._move_cmd("GS", str(g), priority=priority)
        self._current_grating = g
        return g

    def _validate_slit(self, um: int) -> int:
        val = int(um)
        if val != 0 and not (10 <= val <= 2000):
            raise ValueError(f"슬릿 폭은 0 또는 10~2000 um 범위여야 합니다: {um!r}")
        return val

    def set_entrance_slit(self, um: int, priority: Priority = Priority.CONTROL) -> int:
        val = self._validate_slit(um)
        self._move_cmd("AE", str(val), priority=priority)
        return val

    def set_exit_slit(self, um: int, priority: Priority = Priority.CONTROL) -> int:
        val = self._validate_slit(um)
        self._move_cmd("AX", str(val), priority=priority)
        return val

    def set_exit_mirror(self, mode: int, priority: Priority = Priority.CONTROL) -> int:
        m = int(mode)
        if m not in (1, 2):
            raise ValueError(f"출사 미러 모드는 1(스펙트로그래프) 또는 2(모노크로메이터)여야 합니다: {mode!r}")
        self._move_cmd("MS", str(m), priority=priority)
        return m

    def set_scan_speed(self, nm_per_min: float, priority: Priority = Priority.CONTROL) -> float:
        spd = float(nm_per_min)
        if not math.isfinite(spd) or spd <= 0.0:
            raise ValueError(f"스캔 속도는 양수여야 합니다: {nm_per_min!r}")
        self._move_cmd("AS", f"{spd:g}", priority=priority)
        return spd

    def status_summary(self, priority: Priority = Priority.CONTROL) -> dict[str, Any]:
        cfg = self.query_config(priority=priority)
        wl = self.wavelength(priority=priority)
        ent = self.entrance_slit(priority=priority)
        ext = self.exit_slit(priority=priority)
        spd = self.scan_speed(priority=priority)
        grating = int(float(cfg.get("Current Grating", 0))) if cfg.get("Current Grating") else 0
        return {
            "idn": f"NEO,{cfg.get('Model Name', '')},FW{cfg.get('Firmware Version', '')}",
            "model": cfg.get("Model Name", ""),
            "firmware": cfg.get("Firmware Version", ""),
            "grating": grating,
            "wavelength_nm": wl,
            "photon_freq_THz": wavelength_to_photon_freq_thz(wl),
            "photon_energy_eV": wavelength_to_photon_energy_ev(wl),
            "entrance_slit_um": ent,
            "exit_slit_um": ext,
            "scan_speed_nm_min": spd,
            "exit_mirror": cfg.get("Exit Mirror Position", ""),
            "max_wavelength_nm": self.max_wavelength_nm(grating),
        }

    def safe_off(self, reason: str = "finish") -> bool:
        """0 nm(0차 강한 빛)로 이동하지 않고 현재 파장을 유지한 채 passive 상태로 종료."""
        with self.transport.worker.emergency_stop(self.device_id, keep_latched=(reason == "estop")):
            self.last_safe_off_status = "passive"
            return True
