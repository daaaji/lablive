"""A separate, read-only HTTP view of committed lablive.db measurements."""
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import math
import os
from pathlib import Path
import secrets
import sqlite3
import ssl
import threading
import time


# Do not expose arbitrary plugin fields, command strings or workflow configuration.
FIELDS = ("temp_c", "setpoint_c", "meas_V", "meas_I_A", "set_V", "set_I_A", "freq_Hz",
          "bias_V", "light", "G", "B", "Y", "Cp", "D", "raw_I_A", "trip", "out_on",
          "power_W", "I_pd_A", "lambda_nm", "wavelength_nm", "photon_energy_eV", "photon_freq_THz",
          "overload", "temp_deviation", "waited_s", "stable_s", "elapsed_s")
ASSETS = {"/": ("index.html", "text/html"), "/monitor.css": ("monitor.css", "text/css"),
          "/monitor.js": ("monitor.js", "text/javascript")}


def _parse(raw, kind):
    try:
        value = json.loads(raw or "null")
    except (ValueError, RecursionError):
        return kind()
    return value if isinstance(value, kind) else kind()


def _latest(conn, run_id, checkpoint):
    # The checkpoint and the actual rows are read under the same WAL snapshot.
    if checkpoint.get("kind") == "sample" and isinstance(checkpoint.get("name"), str):
        row = conn.execute("""SELECT seq, CASE WHEN length(payload)<=65536 THEN payload END
                              FROM run_samples WHERE run_id=? AND stream=? ORDER BY seq DESC LIMIT 1""",
                           (run_id, checkpoint["name"])).fetchone()
        if row:
            return checkpoint["name"], row[0], _parse(row[1], dict)
    row = conn.execute("""SELECT name, CASE WHEN length(columns_json)<=8192 THEN columns_json END,
                          CASE WHEN length(rows_json)<=524288 THEN rows_json END
                          FROM series WHERE run_id=? AND name NOT IN ('commands','shutdown')
                          ORDER BY id DESC LIMIT 1""", (run_id,)).fetchone()
    if row:
        columns, rows = _parse(row[1], list), _parse(row[2], list)
        if rows and isinstance(rows[-1], list):
            return row[0], len(rows), {k: v for k, v in zip(columns, rows[-1]) if isinstance(k, str)}
    return None, None, {}


def snapshot(db_path):
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
        rows = conn.execute("""SELECT id, recipe, status, started_at, ended_at,
                               CASE WHEN length(summary_json)<=262144 THEN summary_json END
                               FROM runs ORDER BY (status='running') DESC, started_at DESC, rowid DESC
                               LIMIT 12""").fetchall()
        runs = []
        for rid, recipe, status, start, end, raw in rows:
            summary = _parse(raw, dict)
            saved = summary.get("last_saved")
            saved = saved if isinstance(saved, dict) else {}
            stream, seq, record = _latest(conn, rid, saved)
            values = {k: record[k] for k in FIELDS if type(record.get(k)) in (int, float)
                      and abs(record[k]) < 1e308 and math.isfinite(record[k])}
            shutdown = summary.get("shutdown")
            states = list(shutdown.values()) if isinstance(shutdown, dict) else []
            runs.append({"id": rid, "recipe": recipe, "status": status, "started_at": start,
                         "ended_at": end, "saved_at": saved.get("at") if isinstance(saved.get("at"), str) else None,
                         "stream": stream, "sample": seq, "values": values,
                         "shutdown": ("confirmed" if all(s in ("verified_off", "passive") for s in states)
                                      else "unconfirmed") if states else None})
    return {"observed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "runs": runs}


class MonitorServer(ThreadingHTTPServer):
    """Only accepts a DB path. No bus, command dispatcher or plugin registry."""
    allow_reuse_address = False

    def __init__(self, db_path, token, *, bind="127.0.0.1", port=8766, cert=None, key=None):
        address = ipaddress.IPv4Address(bind)
        if bool(cert) != bool(key) or (not address.is_loopback and not cert):
            raise ValueError("외부 접속은 --cert 인증서와 --key 개인 키가 모두 필요합니다.")
        if not 0 <= port <= 65535:
            raise ValueError("포트 범위는 0~65535입니다.")
        if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
            raise ValueError("접속 토큰은 공백 없는 ASCII 문자 32자 이상이어야 합니다.")
        self.tls = None
        if cert:
            self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.tls.load_cert_chain(cert, key)
        self.db_path = Path(db_path).resolve()
        self.auth = ("Bearer " + token).encode("ascii")
        self.assets = {path: (mime, (Path(__file__).with_name("monitor_web") / name).read_bytes())
                       for path, (name, mime) in ASSETS.items()}
        self._slots = threading.BoundedSemaphore(16)
        self._lock = threading.Lock()
        self._until = 0.0
        self.status_json()
        super().__init__((str(address), port), MonitorHandler)

    def status_json(self):
        with self._lock:
            if time.monotonic() >= self._until:
                data = snapshot(self.db_path)
                self._payload = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
                self._until = time.monotonic() + 0.5
            return self._payload

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(5)
            if self.tls:
                request = self.tls.wrap_socket(request, server_side=True)
            self.finish_request(request, client_address)
        except OSError:
            pass
        finally:
            self.shutdown_request(request)
            self._slots.release()


class MonitorHandler(BaseHTTPRequestHandler):
    server_version = "lablive-monitor"
    sys_version = ""

    def log_message(self, fmt, *args):
        # Never log request targets or credentials.
        pass

    def _reply(self, status, content=b"", mime="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "object-src 'none'; base-uri 'none'; form-action 'none'")
        if status == 401:
            self.send_header("WWW-Authenticate", 'Bearer realm="lablive"')
        if status == 405:
            self.send_header("Allow", "GET")
        self.end_headers()
        if content:
            self.wfile.write(content)

    def send_error(self, code, message=None, explain=None):
        self._reply(405 if code == 501 else code)

    def do_GET(self):
        if "Transfer-Encoding" in self.headers or self.headers.get_all("Content-Length", ["0"]) != ["0"]:
            return self._reply(400)
        if self.path in self.server.assets:
            mime, content = self.server.assets[self.path]
            return self._reply(200, content, mime)
        if self.path != "/api/status":
            return self._reply(404)
        headers = self.headers.get_all("Authorization", [])
        if len(headers) != 1 or not secrets.compare_digest(headers[0].encode("latin-1"), self.server.auth):
            return self._reply(401)
        try:
            payload = self.server.status_json()
        except (sqlite3.Error, OSError, ValueError):
            return self._reply(503)
        self._reply(200, payload, "application/json")


def serve(db_path, **options):
    supplied = os.environ.get("LABLIVE_MONITOR_TOKEN")
    token = secrets.token_urlsafe(32) if supplied is None else supplied
    with MonitorServer(db_path, token, **options) as server:
        host, port = server.server_address
        print(f"읽기 전용 모니터 {'https' if server.tls else 'http'}://{host}:{port}/", flush=True)
        if supplied is None:
            print(f"이번 실행의 접속 토큰  {token}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n모니터를 종료합니다.", flush=True)
