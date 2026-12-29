"""Loopback-only example for lablive HTTP v1. No device or filesystem access."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math


def analyze(samples):
    """Example criterion only: last measured point reached 0.5 mA."""
    last = samples[-1]
    return {"abs_V": abs(last["meas_V"]), "found": float(abs(last["meas_I_A"]) >= 0.0005)}


def ports(**units):
    return {k: dict(dtype="number", unit=u, required=True) for k, u in units.items()}


def response(request):
    if (request["api_version"] != 1 or request["inputs"] != ports(meas_V="V", meas_I_A="A")
            or request["outputs"] != ports(abs_V="V", found="")):
        raise ValueError("unsupported schema")
    samples = request["samples"]
    if not isinstance(samples, list) or not samples:
        raise ValueError("missing samples")
    for row in samples:
        if (not isinstance(row, dict) or row.keys() != request["inputs"].keys()
                or not all(type(x) in (int, float) and math.isfinite(x) for x in row.values())):
            raise ValueError("invalid sample")
    return dict(api_version=1, run_id=request["run_id"], request_id=request["request_id"],
                outputs=request["outputs"], values=analyze(samples))


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/analyze":
            return self.send_error(404)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8 * 1024 * 1024 or self.headers.get_content_type() != "application/json":
                raise ValueError()
            data = json.loads(self.rfile.read(size))
            body = json.dumps(response(data), allow_nan=False).encode()
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            return self.send_error(400)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    with ThreadingHTTPServer(("127.0.0.1", parser.parse_args().port), Handler) as server:
        print(server.server_port, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
