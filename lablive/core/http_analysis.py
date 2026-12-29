"""Opt-in loopback analysis of one completed acquisition. No device access."""
from __future__ import annotations

import http.client
import json
import math
import socket
import threading
import time
import uuid

from .parameters import MAX_POINTS, _source_unit
from .variables import VariableError, number


def connection_settings(cfg):
    if not isinstance(cfg, dict) or set(cfg) != {"port", "timeout_s"}:
        raise ValueError("HTTP 설정은 port, timeout_s만 허용합니다.")
    port, timeout = cfg["port"], cfg["timeout_s"]
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("HTTP 포트 범위는 1~65535입니다.")
    if type(timeout) not in (int, float) or not 0.05 <= timeout <= 60:
        raise ValueError("HTTP 시간 제한은 0.05~60초입니다.")
    return port, timeout


def contract(graph, node, modes, sources, fields, names, outputs):
    port, timeout = connection_settings(node.config["http_analysis"])
    if len(sources) != 1 or node.config.get("window", 1) != 1:
        raise ValueError("HTTP 분석은 장비 한 대와 이동평균 1이 필요합니다.")
    source = next(iter(sources))
    if source not in graph.nodes or graph.nodes[source].kind != "instrument":
        raise ValueError("HTTP 입력은 장비 측정이어야 합니다.")
    keys = {field for _, field in fields} | {e.src_port for e in graph.incoming(node.id)}
    if not keys or "record" in keys:
        raise ValueError("HTTP 입력은 record 대신 개별 수치 필드를 지정하세요.")
    if names - keys:
        raise ValueError(f"HTTP 입력에는 연결된 수치 열만 허용합니다 ({sorted(names - keys)})")
    inputs = {k: dict(dtype="number", unit=_source_unit(graph, source, k, modes), required=True)
              for k in sorted(keys)}
    result = {}
    for key in sorted(outputs):
        spec = node.output_specs.get(key)
        dtype = spec.dtype if spec else "number"
        if (key.startswith("_") or key == "record" or key not in node.outputs
                or dtype not in ("number", "bool")):
            raise ValueError(f"HTTP 출력 선언 오류 ({key})")
        result[key] = dict(dtype=dtype, unit=spec.unit if spec else "", required=True)
    if not result:
        raise ValueError("HTTP 분석 출력이 필요합니다.")
    return dict(port=port, timeout_s=timeout, source=source, api_version=1, inputs=inputs, outputs=result)


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("중복 JSON 키")
    return data


def _post(port, body, timeout, abort):
    # A worker owns only the socket and bytes. Late replies cannot publish variables.
    if abort.is_set():
        raise VariableError("CANCELLED", "HTTP 분석")
    done = threading.Event()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    result = None
    sock = None

    def send():
        nonlocal result, sock
        try:
            conn.connect()
            sock = conn.sock
            if abort.is_set() or time.monotonic() >= deadline:
                return
            conn.request("POST", "/v1/analyze", body, {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                if response.status != 200 or response.headers.get_content_type() != "application/json":
                    raise VariableError("INVALID_RESPONSE", f"HTTP {response.status} / Content-Type")
                size = response.length
                if size is not None and size > 65536:
                    raise VariableError("INVALID_RESPONSE", "64 KiB 초과")
                result = response.read(65537)
                if size is not None and size != len(result):
                    raise VariableError("INVALID_RESPONSE", "불완전한 응답")
                if len(result) > 65536:
                    raise VariableError("INVALID_RESPONSE", "64 KiB 초과")
        except Exception as exc:
            result = exc
        finally:
            conn.close()
            done.set()

    deadline = time.monotonic() + timeout
    threading.Thread(target=send, daemon=True, name="lablive-http-analysis").start()
    while not done.is_set() and not abort.is_set() and time.monotonic() < deadline:
        done.wait(min(0.02, max(0, deadline - time.monotonic())))
    if abort.is_set() or time.monotonic() >= deadline or isinstance(result, socket.timeout):
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        raise VariableError("CANCELLED" if abort.is_set() else "TIMEOUT", "HTTP 분석")
    if isinstance(result, VariableError):
        raise result
    if isinstance(result, Exception):
        raise VariableError("HTTP_FAILED", str(result)) from result
    return result


def _validate(raw, envelope):
    try:
        reply = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(reply, dict) or set(reply) != {*envelope, "values"}:
            raise ValueError("응답 구조 오류")
        values = reply.pop("values")
        if json.dumps(reply, sort_keys=True) != json.dumps(envelope, sort_keys=True):
            raise ValueError("버전, 실행 ID, 요청 ID 또는 출력 규격 불일치")
        if not isinstance(values, dict) or values.keys() != envelope["outputs"].keys():
            raise ValueError("출력 필드 불일치")
        for key, spec in envelope["outputs"].items():
            value = values[key]
            if spec["dtype"] == "bool":
                if type(value) is not bool:
                    raise ValueError(f"{key}: bool 필요")
            elif type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"{key}: 유한한 수치 필요")
        return values
    except (ValueError, OverflowError, RecursionError) as exc:
        raise VariableError("INVALID_RESPONSE", str(exc)) from exc


class AnalysisRun:
    def __init__(self, specs, run_id, abort, summary):
        self.run_id, self.abort, self.summary = run_id, abort, summary
        self.samples = {spec["source"]: [] for spec in specs.values()}
        self.fields = {key: set() for key in self.samples}
        for spec in specs.values():
            self.fields[spec["source"]].update(spec["inputs"])

    def begin(self, source):
        if source in self.samples:
            self.samples[source].clear()

    def capture(self, source, row):
        rows = self.samples.get(source)
        if rows is not None:
            if len(rows) >= MAX_POINTS:
                raise VariableError("ANALYSIS_FAILED", f"HTTP 표본 {MAX_POINTS}개 초과")
            rows.append({k: row.get(k) for k in self.fields[source]})

    def analyze(self, key, spec):
        request_id = uuid.uuid4().hex
        entry = dict(node_id=key, request_id=request_id, run_id=self.run_id)
        self.summary.setdefault("http_analysis", []).append(entry)
        try:
            rows = self.samples[spec["source"]]
            if not rows:
                raise VariableError("MISSING", spec["source"])
            envelope = dict(api_version=spec["api_version"], run_id=self.run_id,
                            request_id=request_id, outputs=spec["outputs"])
            samples = []
            for row in rows:
                if self.abort.is_set():
                    raise VariableError("CANCELLED", key)
                samples.append({k: number(row.get(k), k) for k in spec["inputs"]})
            entry["samples"] = len(samples)
            body = json.dumps(dict(envelope, inputs=spec["inputs"], samples=samples),
                              allow_nan=False).encode()
            if len(body) > 8 * 1024 * 1024:
                raise VariableError("ANALYSIS_FAILED", "HTTP 요청 8 MiB 초과")
            values = _validate(_post(spec["port"], body, spec["timeout_s"], self.abort), envelope)
            if self.abort.is_set():
                raise VariableError("CANCELLED", key)
            entry.update(status="completed", values=values)
            return values
        except VariableError as exc:
            entry["status"] = exc.code
            raise
