"""GPIB (NI-VISA / pyvisa) 공통 계층: 리소스 탐색, 잠금(lock)으로 보호된 write/query, 재연결.

serialdev.SerialDevice와 같은 인터페이스를 제공해 Keithley2400 드라이버가
RS-232와 GPIB를 같은 코드로 다룰 수 있게 한다.
pyvisa는 선택 의존성 — 설치되지 않았거나 NI-VISA가 없어도 RS-232 동작에는 영향 없음.
"""
import re
import threading
import time

_rm_factory = None          # 시뮬레이터(--sim)가 대체하는 ResourceManager 생성자
_GPIB_SEP = re.compile(r"^gpib(\d*)(?:::|:)(\d+)(?:::instr)?$", re.IGNORECASE)
_GPIB_NOSEP = re.compile(r"^gpib(\d+)$", re.IGNORECASE)


def _load_pyvisa():
    try:
        import pyvisa
        return pyvisa
    except ImportError as e:
        raise RuntimeError(
            "GPIB 모드를 쓰려면 pyvisa와 NI-VISA(NI-488.2) 드라이버가 필요함 — pip install pyvisa"
        ) from e


def _open_rm():
    if _rm_factory is not None:
        return _rm_factory()
    pyvisa = _load_pyvisa()
    try:
        return pyvisa.ResourceManager()
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"VISA ResourceManager 열기 실패 ({e}) — NI-VISA / NI-488.2 설치 확인") from e


def _visa_io_error():
    if _rm_factory is not None:
        return (OSError,)
    try:
        import pyvisa
        return (pyvisa.errors.VisaIOError, OSError)
    except Exception:  # noqa: BLE001
        return (OSError,)


def gpib_available():
    """(사용 가능 여부, VISA 백엔드 설명 또는 사유)."""
    try:
        rm = _open_rm()
        try:
            return True, str(getattr(rm, "visalib", "VISA"))
        finally:
            try:
                rm.close()
            except Exception:  # noqa: BLE001
                pass
    except Exception as e:  # noqa: BLE001
        return False, str(e)


def is_gpib_spec(port):
    """포트 문자열이 GPIB 지정인지 ('GPIB0::24::INSTR', 'GPIB::24', 'gpib:24', 'gpib24', 'GPIB', 'SIM-K-GPIB')."""
    if not port:
        return False
    s = str(port).strip()
    u = s.upper()
    if u in ("GPIB", "SIM-K-GPIB") or u.startswith("GPIB"):
        return True
    return False


def normalize_gpib_spec(port):
    """GPIB 지정 문자열 → 정규화된 VISA 리소스 문자열 (예: 'GPIB0::24::INSTR').
    'GPIB' (주소 생략)이면 None 반환 (자동 탐색 신호)."""
    s = str(port).strip()
    u = s.upper()
    if u == "GPIB":
        return None
    if u == "SIM-K-GPIB":
        return "SIM-K-GPIB"
    if "::INSTR" in u and u.startswith("GPIB"):
        return s
    m = _GPIB_SEP.match(s)
    if m:
        board = m.group(1) or "0"
        pad = int(m.group(2))
        if not 0 <= pad <= 30:
            raise ValueError(f"GPIB 주소는 0–30 범위 (입력: {port})")
        return f"GPIB{board}::{pad}::INSTR"
    m = _GPIB_NOSEP.match(s)
    if m:
        pad = int(m.group(1))
        if not 0 <= pad <= 30:
            raise ValueError(f"GPIB 주소는 0–30 범위 (입력: {port})")
        return f"GPIB0::{pad}::INSTR"
    if u.startswith("GPIB"):
        return s
    raise ValueError(f"GPIB 리소스 형식이 아님: {port}")


class GpibDevice:
    transport = "gpib"

    def __init__(self, port, timeout=5.0, write_term="\n", read_term=None):
        self.port = normalize_gpib_spec(port) or str(port)
        self.timeout = timeout
        self.write_term = write_term
        self.read_term = read_term     # None = GPIB EOI로 읽기 종료 (종단 문자 경고 방지)
        self.lock = threading.RLock()
        self.io_errors = _visa_io_error()
        self.rm = None
        self.inst = None
        self.open()

    def open(self):
        self.rm = _open_rm()
        try:
            inst = self.rm.open_resource(self.port)
            inst.timeout = int(self.timeout * 1000)
            inst.write_termination = self.write_term
            inst.read_termination = self.read_term
            self.inst = inst
        except Exception:
            try:
                self.rm.close()
            except Exception:  # noqa: BLE001
                pass
            self.rm = None
            raise

    def close(self):
        try:
            if self.inst is not None:
                self.inst.close()
        except Exception:  # noqa: BLE001
            pass
        finally:
            self.inst = None
        try:
            if self.rm is not None:
                self.rm.close()
        except Exception:  # noqa: BLE001
            pass
        finally:
            self.rm = None

    def reopen(self):
        """GPIB 연결을 닫고 다시 연 뒤 장치 버퍼를 비운다 (SDC)."""
        with self.lock:
            self.close()
            time.sleep(0.5)
            self.open()
            self.clear()

    def clear(self):
        """IEEE-488 Selected Device Clear (장치 입출력 버퍼만 정리, 설정은 유지)."""
        with self.lock:
            try:
                self.inst.clear()
            except self.io_errors:
                pass

    def flush_input(self):
        pass

    def write(self, cmd, pause=0.0):
        with self.lock:
            self.inst.write(cmd)
        if pause:
            time.sleep(pause)

    def query(self, cmd):
        with self.lock:
            return self.inst.query(cmd).strip()

    def write_opc(self, cmd, pause=0.0):
        """명령 + *OPC? → 실행 완료 응답('1')까지 대기. 반환: 완료 확인 여부."""
        with self.lock:
            ok = self.inst.query(cmd + ";*OPC?").strip().endswith("1")
        if pause:
            time.sleep(pause)
        return ok


def list_gpib_resources():
    """[(VISA 리소스, 설명)] — pyvisa/NI-VISA가 없거나 GPIB 버스가 없으면 빈 목록."""
    try:
        rm = _open_rm()
    except Exception:  # noqa: BLE001
        return []
    try:
        res = list(rm.list_resources("GPIB?*::INSTR"))
        return [(r, "GPIB (NI-VISA)") for r in sorted(res)]
    except Exception:  # noqa: BLE001
        return []
    finally:
        try:
            rm.close()
        except Exception:  # noqa: BLE001
            pass


def _last_ports():
    try:
        from . import config
        return config.load_user().get("last_ports") or {}
    except Exception:  # noqa: BLE001
        return {}


def find_gpib_port(idn_key="KEITHLEY", exclude=(), role="k", timeout=1.5):
    """GPIB 리소스에 *IDN?을 보내 idn_key가 들어 있는 리소스 이름을 반환 (없으면 None).
    지난번 이 장비(role)가 GPIB에 있었으면 그 주소를 먼저 확인한다. 설정 변경(*RST 등)은 하지 않음."""
    resources = [r for r, _ in list_gpib_resources() if r not in exclude]
    mine = _last_ports().get(role)
    if mine and is_gpib_spec(mine) and mine not in exclude:
        norm = normalize_gpib_spec(mine)
        if norm and norm not in resources:
            resources.insert(0, norm)
        elif norm in resources:
            resources.remove(norm)
            resources.insert(0, norm)
    for res in resources:
        try:
            d = GpibDevice(res, timeout=timeout)
        except Exception:  # noqa: BLE001
            continue
        try:
            d.clear()
            idn = d.query("*IDN?")
            if idn_key.upper() in idn.upper():
                return res
        except Exception:  # noqa: BLE001
            pass
        finally:
            d.close()
    return None


def scan_gpib_instruments(probes=(("2400", "KEITHLEY"),), log=None, timeout=1.5):
    """GPIB 리소스마다 *IDN?을 보내 응답을 모은다.
    반환: [{"port", "desc", "kind", "idn"}] (serialdev.scan_instruments와 같은 형식)."""
    out = []
    for res, desc in list_gpib_resources():
        hit = {"port": res, "desc": desc, "kind": None, "idn": ""}
        if log:
            log(f"{res} …")
        try:
            d = GpibDevice(res, timeout=timeout)
        except Exception as e:  # noqa: BLE001
            hit["idn"] = f"(열 수 없음: {e})"
            out.append(hit)
            continue
        try:
            d.clear()
            idn = d.query("*IDN?")
            hit["idn"] = idn
            up = idn.upper()
            for name, key in probes:
                if key.upper() in up:
                    hit["kind"] = name
                    break
        except Exception as e:  # noqa: BLE001
            hit["idn"] = f"(응답 없음: {e})"
        finally:
            d.close()
        out.append(hit)
    return out
