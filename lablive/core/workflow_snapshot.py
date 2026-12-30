"""Run-local provenance. Never consult the current group library when reading history."""
from collections import Counter, deque
from copy import deepcopy

from lablive import __version__
from .store import guard_cleanup


def snapshot(graph, sim):
    return {"version": 1, "lablive_version": __version__, "sim": sim, "graph": graph.to_dict()}


def instrument_info(dev, limits):
    spec = dev.spec
    return {
        "driver": spec.name, "model": spec.model, "address": dev.address,
        "physical_id": dev.physical_id,
        "hardware_trigger_supported": spec.defaults.get("hardware_trigger_supported"),
        "driver_version": spec.version or ("" if spec.is_user else __version__),
        "yaml_sha256": spec.yaml_sha256, "hook_sha256": spec.hook_sha256,
        "limits": deepcopy(limits.data.get("drivers", {}).get(spec.name, {})),
    }


class AnalysisHistory:
    """Collect under the engine lock, write batches outside it via delivery callbacks."""

    def __init__(self, store, run_id, references, log, timeline):
        self.timeline = timeline
        self.store = store
        self.log = log
        # Delivery callbacks can run concurrently. Bound memory during prolonged outages.
        self.retry = deque(maxlen=1)
        self.run_id = run_id
        self.references = references
        self.attempts = Counter()
        self.latest = {}
        self.seq = 0
        self.pending = []

    def begin(self, node_id):
        self.attempts[node_id] += 1
        self.latest[node_id] = {"attempt": self.attempts[node_id], "sample": 0}

    def sample(self, node_id):
        if node_id in self.attempts:
            self.latest[node_id]["sample"] += 1

    def record(self, key, values, loop_vars, callbacks):
        spec = self.references.snapshot[key]
        self.seq += 1
        self.pending.append({
            "seq": self.seq, "node_id": key, "evaluation": spec["evaluation"],
            "inputs": {k: dict(self.latest[k]) for k in spec["sources"] if k in self.latest},
            "loop_vars": dict(loop_vars), "values": dict(values),
        })
        self.latest[key] = {"analysis_seq": self.seq}
        if len(self.pending) >= 128:
            callbacks.append((self._flush, self.run_id, self.pending))
            self.pending = []

    def _flush(self, run_id, records):
        with guard_cleanup(run_id, f"분석값 중간 기록 ({records[0]['seq']}~{records[-1]['seq']})", self.log):
            try:
                self.store.save_analysis(run_id, records)
            except Exception:
                self.retry.append(records)
                raise

    def finish(self):
        # Workers have joined. A failed retry must not discard the final short batch.
        if self.retry:
            with guard_cleanup(self.run_id, "분석값 재시도", self.log):
                self.store.save_analysis(self.run_id, self.retry.pop())
        if self.pending:
            self.store.save_analysis(self.run_id, self.pending)
            self.pending = []
