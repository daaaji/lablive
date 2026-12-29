"""Compile expression dependencies onto the existing ordered workflow boundaries."""
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from .stability import WAIT_UNTIL_OUTPUTS
from .parameters import ParameterBindings
from .http_analysis import contract
from .variables import initial_reads, inspect_expression


def _has_field(node, field):
    return node.has_output(field) or (
        node.kind == "control" and node.config.get("mode") == "wait_until"
        and field in WAIT_UNTIL_OUTPUTS
    )


class ReferencePlan:
    def __init__(self, graph, blocks, modes=None):
        self.errors = []
        self.parameters = {}
        self.http = {}
        self.parameter_errors = {}
        self.after = defaultdict(list)
        self.step_math = set()
        self.postprocess = {}
        self.raw_sources = set()
        self.owned = defaultdict(set)
        self.aliases = {}
        self.snapshot = {}
        self.events = []
        self.paths = {}
        self.loops = {}
        self.positions = {}
        self.groups = {}
        self.else_sources = {}
        self.boundaries = defaultdict(list)
        self.stream_outputs = defaultdict(set)
        self.fields = {}
        for block in blocks:
            self._walk(block, (), set())
        for key in self.positions:
            node = graph.nodes[key]
            if node.config.get("param_bindings", {}) == {}:
                continue
            try:
                binding = ParameterBindings(graph, node, modes)
                if set(binding.specs) & self.loops[self.events[self.positions[key]]]:
                    raise ValueError("루프 변수와 동적 설정이 같은 파라미터를 지정합니다.")
                self.parameters[key] = binding
            except (KeyError, ValueError, SyntaxError, OverflowError, TypeError) as exc:
                self.parameter_errors[key] = str(exc)
                self.errors.append(f"{key}: {exc}")
        self._compile(graph, modes)

    def _event(self, key, path, names):
        self.events.append(key)
        self.paths[key] = path
        self.loops[key] = names
        return len(self.events) - 1

    def _walk(self, block, path, names):
        g = block.group
        owner = g.id if g else None
        if g:
            path = (*path, g.id)
            if g.loop_kind == "for":
                names = names | {str(g.for_var or "x").strip()}
            if g.loop_kind == "while":
                names = names | {"iter_idx"}
        start = self._event(("enter", owner), path, names)
        for item in block.items:
            if isinstance(item, list):
                pos = self._event(("batch", item[0].id), path, names)
                for node in item:
                    self.positions[node.id] = pos
                order = item[0].step_order
            else:
                self._walk(item, path, names)
                pos = len(self.events) - 1
                order = item.group.order
            self.boundaries[owner].append((int(order), pos))
        end = self._event(("exit", owner), path, names)
        self.groups[owner] = start, end

    def _compile(self, graph, modes):
        deps, names, outputs = {}, {}, {}
        refs = self.fields
        wired = {}
        for n in sorted(graph.nodes.values(), key=lambda n: n.id):
            if n.kind != "math" or (n.group_id in graph.groups and n.group_id not in self.groups):
                continue
            incoming = graph.incoming(n.id)
            wired[n.id] = {e.src_node for e in incoming}
            expr = str(n.config.get("expr") or "")
            default = str(n.config.get("out_name") or "y")
            try:
                refs[n.id], names[n.id], outputs[n.id] = inspect_expression(expr, default)
            except (ValueError, SyntaxError) as exc:
                self.errors.append(f"{n.id}: 분석 수식 오류 ({exc})")
                continue
            deps[n.id] = wired[n.id] | {key for key, _ in refs[n.id]}
            self.snapshot[n.id] = dict(expr=expr, out_name=default, window=n.config.get("window", 1),
                                       group=n.group_id, step=n.step_order,
                                       wires=sorted([e.src_node, e.src_port, e.dst_port] for e in incoming),
                                       sources=sorted(deps[n.id]))
            if "http_analysis" in n.config:
                try:
                    spec = contract(graph, n, modes, deps[n.id], refs[n.id], names[n.id], outputs[n.id])
                    self.http[n.id] = spec
                    self.snapshot[n.id]["http_analysis"] = spec
                except (ValueError, KeyError, TypeError) as exc:
                    self.errors.append(f"{n.id}: HTTP 분석 설정 오류 ({exc})")
        try:
            dependencies = {k: sorted(v) for k, v in deps.items()}
            for k in self.positions:
                gate = graph.nodes[k].config.get("depends_on")
                if isinstance(gate, str) and gate:
                    dependencies[k] = [gate]
                if k in self.parameters:
                    dependencies.setdefault(k, []).extend(sorted({src for src, _ in self.parameters[k].refs}))
            order = list(TopologicalSorter(dependencies).static_order())
        except CycleError as exc:
            self.errors.append("수식 순환 참조: " + " → ".join(exc.args[1]))
            return

        def check(owner, pairs):
            for key, field in sorted(pairs):
                src = graph.nodes.get(key)
                if key not in self.positions:
                    self.errors.append(f"{owner}: 활성 선행 노드 없음 ({key})")
                elif (not _has_field(src, field) or field == "record"
                      or key in outputs and field not in outputs[key]
                      or field in src.output_specs and (src.output_specs[field].dtype not in ("any", "number", "bool")
                                                       or src.output_specs[field].shape != "scalar")):
                    self.errors.append(f"{owner}: 수치 출력 없음 ({key}.{field})")
                elif modes and src.kind == "instrument" and src.config.get("driver"):
                    try:
                        mode = modes.get(src.config["driver"], src.config.get("mode"))
                        port = src.physical_output(field)
                        if mode.port_metadata(port).get("shape", "scalar") != "scalar":
                            self.errors.append(f"{owner}: 스칼라 형태의 출력 필요 ({key}.{field})")
                    except (KeyError, ValueError) as exc:
                        self.errors.append(f"{owner}: {key}.{field} 출력 확인 실패 ({exc})")

        stream_roots = {}
        for key in order:
            if key not in deps:
                continue
            node = graph.nodes[key]
            inputs = deps[key]
            named_inputs = {(src, field) for src in wired[key] for field in names[key]
                            if src in graph.nodes and _has_field(graph.nodes[src], field)}
            check(key, refs[key] | named_inputs)
            if not inputs:
                continue  # disconnected streaming draft
            # A leaf group with only analysis/display nodes runs at its own entry,
            # even for a single wire that would otherwise stream during acquisition.
            owner = node.group_id
            post = owner is not None and owner in self.groups and not self.boundaries[owner]
            step = bool(post or key in self.http or refs[key] or len(inputs) > 1 or inputs & self.step_math
                        or node.config.get("evaluation") == "step")
            if not inputs <= self.positions.keys():
                if step:
                    self.errors.append(f"{key}: 비활성 분석 입력 {sorted(inputs - self.positions.keys())}")
                continue
            pos = max(self.positions[k] for k in inputs)
            if not step:
                source = next(iter(inputs))
                stream_roots[key] = stream_roots.get(source, source)
                self.stream_outputs[stream_roots[key]].add(key)
            else:
                self.step_math.add(key)
                if post:
                    self.postprocess.setdefault(owner, []).append(key)
                # Explicit group ownership lifts child results to the child's exit.
                pos = self._completion(node, pos)
                for src in inputs & self.step_math:
                    if self._out_of_order(graph.nodes[src], node):
                        self.errors.append(f"{key}: {src} 분석은 이전 스텝에서 완료해야 합니다.")
                self.after[self.events[pos]].append(key)
            self.positions[key] = pos
            event = self.events[pos]
            self.snapshot[key].update(evaluation="step" if step else "stream", event=list(event))
            scope = self.paths[event]
            if event[0] == "exit":
                scope = scope[:-1]
            known = set(graph.available_input_keys(key))
            for gid in scope:
                known.update(self.loops[("enter", gid)])
            if not outputs[key]:
                self.errors.append(f"{key}: 분석 수식 누락")
            for name in sorted(names[key] - known):
                self.errors.append(f"{key}: 분석 입력 누락 ({name})")
            if len(wired[key]) > 1:
                for name in sorted(names[key] - self.loops[event]):
                    if sum(_has_field(graph.nodes[k], name) for k in wired[key]) > 1:
                        self.errors.append(f"{key}: 중복 입력 {name}, node_id.field 사용 필요")

        # Follow intermediate Math nodes back to their original acquisition streams.
        pending = [key for keys in self.postprocess.values() for key in keys]
        visited = set()
        while pending:
            key = pending.pop()
            if key not in visited:
                visited.add(key)
                if key in deps:
                    pending.extend(deps[key])
                else:
                    self.raw_sources.add(key)

        for key, binding in self.parameters.items():
            check(key, binding.refs)
            for src, field in sorted(binding.refs):
                if src in self.positions and (self.positions[src] >= self.positions[key] or
                                              self._out_of_order(graph.nodes[src], graph.nodes[key])):
                    self.errors.append(f"{key}: {src}.{field} 값은 이전 스텝에서 완료해야 합니다.")

        for key, pos in self.positions.items():
            gate = graph.nodes[key].config.get("depends_on")
            if isinstance(gate, str) and gate in self.step_math and self._out_of_order(graph.nodes[gate], graph.nodes[key]):
                self.errors.append(f"{key}: {gate} 분석은 이전 스텝에서 완료해야 합니다.")
            event = self.events[pos]
            path = self.paths[event]
            if event[0] == "exit":
                path = path[:-1]
            for group in path:
                self.owned[group].add(key)

        for gid, (start, end) in self.groups.items():
            if gid is None:
                continue
            g = graph.groups[gid]
            if g.loop_kind == "else":
                for key in sorted(self.owned[gid]):
                    if graph.nodes[key].kind in ("instrument", "source"):
                        self.errors.append(f"{gid}: Else에서는 장비나 레시피를 실행할 수 없습니다 ({key})")
                prev = self.events[start - 1] if start else None
                src = graph.groups.get(prev[1]) if prev and prev[0] == "exit" else None
                if (not src or src.loop_kind != "if" or src.parent_group_id != g.parent_group_id
                        or src.order >= g.order):
                    self.errors.append(f"{gid}: Else 바로 앞에 순서가 다른 같은 레벨의 If 그룹이 필요합니다.")
                else:
                    self.else_sources[gid] = src.id
                continue
            if g.loop_kind == "if":
                try:
                    pairs, bare, _ = inspect_expression(g.while_expr.strip())
                except (SyntaxError, ValueError) as exc:
                    self.errors.append(f"{gid}: If 수식 오류 ({exc})")
                    continue
                check(gid, pairs)
                for key, field in sorted(pairs):
                    if self.positions.get(key, -1) >= start:
                        self.errors.append(f"{gid}: If 이전에 완료해야 합니다 ({key}.{field})")
                for name in sorted(bare - self.loops[self.events[start]]):
                    self.errors.append(f"{gid}: If 변수 {name}에 node_id.field 필요")
                continue
            if g.loop_kind != "while" or not g.while_expr.strip():
                continue
            try:
                pairs, bare, _ = inspect_expression(g.while_expr)
            except (SyntaxError, ValueError) as exc:
                self.errors.append(f"{gid}: While 수식 오류 ({exc})")
                continue
            check(gid, pairs)
            for key, field in pairs:
                if self.positions.get(key, -1) >= end:
                    self.errors.append(f"{gid}: While 이후의 값 참조 ({key}.{field})")
            aliases = {}
            for name in bare - self.loops[self.events[start]]:
                # Legacy unqualified fields must have exactly one possible producer.
                choices = [k for k, p in self.positions.items() if p < end and _has_field(graph.nodes[k], name)]
                local = [k for k in choices if k in self.owned[gid]]
                if len(local or choices) == 1:
                    aliases[name] = (local or choices)[0]
                else:
                    self.errors.append(f"{gid}: While 변수 누락 또는 중복 ({name}), node_id.field 필요")
            check(gid, {(key, field) for field, key in aliases.items()})
            for key in sorted(initial_reads(g.while_expr, aliases) & self.owned[gid]):
                self.errors.append(f"{gid}: 첫 While 검사 전 {key} 값이 없습니다. iter_idx 조건을 먼저 확인하세요.")
            self.aliases[gid] = aliases

    @staticmethod
    def _out_of_order(producer, consumer):
        if consumer.kind == "math" and int(consumer.step_order) == 1:
            return False  # automatic input-driven scheduling
        return (producer.group_id == consumer.group_id and int(producer.step_order) > 1
                and int(consumer.step_order) <= int(producer.step_order))

    def _completion(self, node, latest):
        owner, step = node.group_id, int(node.step_order)
        if owner not in self.groups or (owner is None and step == 1):
            return latest
        start, end = self.groups[owner]
        if latest >= end:
            self.errors.append(f"{node.id}: 그룹 이후의 입력을 참조합니다.")
            return latest
        if step > 1:
            position = max([start] + [p for seq, p in self.boundaries[owner] if seq < step])
            if latest > position:
                self.errors.append(f"{node.id}: 분석 입력은 이전 스텝에서 완료해야 합니다.")
            return position
        if latest <= start:
            return start
        return next(p for _, p in self.boundaries[owner] if p >= latest)
