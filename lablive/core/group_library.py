"""Versioned local groups. Instances are ordinary, self-contained FlowGraph subtrees."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .flow_graph import FlowEdge, FlowGraph, FlowGroup, PortSpec
from .workflow_format import read_json, validate_workflow


@dataclass(frozen=True)
class GroupPort:
    node: str
    direction: str
    key: str
    spec: PortSpec


def members(graph: FlowGraph, root: str) -> set[str]:
    groups = graph.group_descendants(root) | {root}
    return {n.id for n in graph.nodes.values() if n.group_id in groups}


def role_fields(graph: FlowGraph, root: str):
    """Nested instances have independent role namespaces, even in one parent."""
    for key in sorted(members(graph, root)):
        node = graph.nodes[key]
        if node.kind != "instrument":
            continue
        owner = graph.groups[node.group_id]
        seen = set()
        while owner.id != root and not owner.library_name:
            if owner.id in seen:
                raise ValueError("그룹 순환 참조")
            seen.add(owner.id)
            owner = graph.groups[owner.parent_group_id]
        role = node.config.get("group_role") or _local(owner.id, key)
        scope = "" if owner.id == root else _local(root, owner.id) + "/"
        yield key, scope, role


def _role_candidates(graph: FlowGraph, root: str) -> dict[str, list[str]]:
    candidates = {}
    for key, scope, name in role_fields(graph, root):
        candidates.setdefault(scope + name, []).append(key)
    return candidates


def device_roles(graph: FlowGraph, root: str) -> dict[str, str]:
    """Map stable logical roles to the instrument nodes owned by this instance."""
    roles = {}
    for role, keys in _role_candidates(graph, root).items():
        if len(keys) != 1:
            raise ValueError(f"중복 장비 역할: {role}")
        roles[role] = keys[0]
    return roles


def public_ports(graph: FlowGraph, root: str, *, _legacy: bool = False) -> list[GroupPort]:
    """The expanded group's visible sockets are its public interface."""
    ports = []
    for nid in sorted(members(graph, root)):
        n = graph.nodes[nid]
        for direction, keys, specs in (("input", n.inputs if _legacy else n.input_keys(), n.input_specs),
                                       ("output", n.outputs if _legacy else n.output_keys(), n.output_specs)):
            for key in keys:
                spec = specs.get(key, PortSpec())
                if direction == "output" and key == "record":
                    spec = replace(spec, dtype="record")
                if not spec.description:
                    spec = replace(spec, description=f"{n.title} · {key}")
                ports.append(GroupPort(nid, direction, key, spec))
    return ports


def _validate(graph: FlowGraph, root: str) -> None:
    graph.compile_plan()
    if root not in graph.groups or graph.groups[root].parent_group_id:
        raise ValueError("라이브러리 최상위 그룹이 올바르지 않습니다.")
    if graph.group_descendants(root) | {root} != set(graph.groups):
        raise ValueError("그룹 밖의 하위 그룹이 있습니다.")
    if not graph.nodes or members(graph, root) != set(graph.nodes):
        raise ValueError("그룹에 노드가 없거나 소속이 잘못되었습니다.")
    device_roles(graph, root)
    errors = graph.port_errors(allow_open_inputs=True)
    if errors:
        raise ValueError("\n".join(errors))


def _local(root: str, key: str) -> str:
    return key.removeprefix(root + "__")


class GroupLibrary:
    def __init__(self, directory: str | Path):
        self.directory = Path(directory)

    def versions(self, name: str | None = None) -> list[tuple[str, int]]:
        found = []
        for path in self.directory.glob("*.json"):
            match = re.fullmatch(r"(.+)\.v([1-9]\d*)\.json", path.name)
            if match and (name is None or name.casefold() == match[1].casefold()):
                found.append((match[1], int(match[2])))
        return sorted(found)

    def _path(self, name: str, version: int) -> Path:
        if not name or name != name.strip() or re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
            raise ValueError("그룹 이름을 확인하세요.")
        return self.directory / f"{name}.v{int(version)}.json"

    def save(self, graph: FlowGraph, root: str, name: str) -> int:
        name = name.strip()
        versions = self.versions(name)
        if versions:
            name = min(versions, key=lambda pair: pair[1])[0]
        version = max((v for _, v in versions), default=0) + 1
        path = self._path(name, version)
        graph.compile_plan()
        groups = graph.group_descendants(root) | {root}
        nodes = members(graph, root)
        sub = FlowGraph(name)
        sub.groups = {k: deepcopy(g) for k, g in graph.groups.items() if k in groups}
        sub.nodes = {k: deepcopy(n) for k, n in graph.nodes.items() if k in nodes}
        sub.edges = [e for e in graph.edges if e.src_node in nodes and e.dst_node in nodes]
        group = sub.groups[root]
        group.parent_group_id = None
        group.library_name, group.library_version = name, version
        _validate(sub, root)
        data = {"format": 1, "root": root, "graph": validate_workflow(sub.to_dict()),
                "ports": [asdict(p) for p in public_ports(sub, root)]}
        content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        self.directory.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            stream.write(content)
        graph.groups[root].library_name = name
        graph.groups[root].library_version = version
        return version

    def load(self, name: str, version: int) -> tuple[FlowGraph, str]:
        name = next((n for n, v in self.versions(name) if v == version), name)
        data = read_json(self._path(name, version))
        if data["format"] != 1:
            raise ValueError("지원하지 않는 그룹 형식입니다.")
        sub = FlowGraph.from_dict(data["graph"])
        root = data["root"]
        _validate(sub, root)
        group = sub.groups[root]
        if (group.library_name, group.library_version) != (name, version):
            raise ValueError("그룹 이름 또는 버전 불일치")
        # Early format 1 files listed only explicitly stored sockets.
        for item in data["ports"]:
            for field, default in (("quantity", ""), ("value_kind", ""), ("shape", "scalar")):
                item["spec"].setdefault(field, default)
        if (data["ports"] != [asdict(p) for p in public_ports(sub, root)]
                and data["ports"] != [asdict(p) for p in public_ports(sub, root, _legacy=True)]):
            raise ValueError("공개 포트와 내부 노드 선언 불일치")
        return sub, root

    def place(self, graph: FlowGraph, name: str, version: int, instance: str,
              *, x: float = 0, y: float = 0) -> FlowGroup:
        sub, root = self.load(name, version)
        if not instance or instance in graph.groups:
            raise ValueError(f"사용할 수 없는 인스턴스 ID: {instance}")

        def mapped(key: str) -> str:
            return instance + "__" + _local(root, key)

        gids = {k: instance if k == root else mapped(k) for k in sub.groups}
        nids = {k: mapped(k) for k in sub.nodes}
        for mapping, existing in ((gids, graph.groups), (nids, graph.nodes)):
            if len(set(mapping.values())) != len(mapping) or set(mapping.values()) & existing.keys():
                raise ValueError("인스턴스 내부 ID가 중복됩니다.")
        dx, dy = x - sub.groups[root].x, y - sub.groups[root].y
        order = max((g.order for g in graph.child_groups(None)), default=0) + 1
        from .variables import remap_expression
        from .parameters import remap_bindings
        for g in sub.groups.values():
            g.while_expr = remap_expression(g.while_expr, nids)
            g.id = gids[g.id]
            g.parent_group_id = gids.get(g.parent_group_id)
            g.x += dx
            g.y += dy
            graph.add_group(g)
        for n in sub.nodes.values():
            n.id, n.group_id = nids[n.id], gids[n.group_id]
            if n.kind == "math" and "expr" in n.config:
                n.config["expr"] = remap_expression(n.config["expr"], nids)
            if isinstance(n.config.get("param_bindings"), dict):
                remap_bindings(n.config["param_bindings"], nids)
            if n.config.get("depends_on") in nids:
                n.config["depends_on"] = nids[n.config["depends_on"]]
            if n.kind == "control" and n.config.get("mode") == "wait_until":
                params = n.config.get("params") or {}
                if params.get("source_id") in nids:
                    params["source_id"] = nids[params["source_id"]]
            n.x += dx
            n.y += dy
            graph.add_node(n)
        for e in sub.edges:
            graph.add_edge(nids[e.src_node], e.src_port, nids[e.dst_node], e.dst_port)
        graph.groups[instance].order = order
        return graph.groups[instance]

    def preview_replace(self, graph: FlowGraph, instance: str, version: int, *,
                        warnings: list[str] | None = None) -> tuple[FlowGraph, list[FlowEdge]]:
        """Stage replacement on a copy. Only the caller can commit it."""
        result = deepcopy(graph)
        old = graph.groups[instance]
        nodes = members(graph, instance)
        external = [e for e in graph.edges if (e.src_node in nodes) != (e.dst_node in nodes)]
        for key in nodes:
            result.remove_node(key)
        for key in graph.group_descendants(instance) | {instance}:
            del result.groups[key]
        new = self.place(result, old.library_name, version, instance, x=old.x, y=old.y)
        new.order, new.parent_group_id, new.muted = old.order, old.parent_group_id, old.muted
        new.title = old.title
        mapped = {key: instance + "__" + _local(instance, key) for key in nodes}
        new_roles = device_roles(result, instance)
        for role, keys in _role_candidates(graph, instance).items():
            if len(keys) != 1:
                if warnings is not None:
                    warnings.append(f"중복 역할 {role} · 기존 주소를 이관하지 않고 저장본을 사용합니다.")
                continue
            key = keys[0]
            dest = new_roles.get(role)
            before, after = graph.nodes[key], result.nodes.get(dest)
            if after and before.config.get("driver") == after.config.get("driver"):
                if "address" in before.config:
                    after.config["address"] = before.config["address"]
                else:
                    after.config.pop("address", None)

        def contracts(g):
            return {(p.node, p.direction, p.key): (p.spec.dtype, p.spec.unit, p.spec.quantity,
                                                  p.spec.value_kind, p.spec.shape)
                    for p in public_ports(g, instance)}

        prior, current = contracts(graph), contracts(result)
        broken = []
        for e in external:
            if e.src_node in nodes:
                key, direction, port = e.src_node, "output", e.src_port
            else:
                key, direction, port = e.dst_node, "input", e.dst_port
            endpoint = (mapped[key], direction, port)
            if endpoint not in current or current[endpoint] != prior.get((key, direction, port)):
                broken.append(e)
            else:
                result.add_edge(mapped.get(e.src_node, e.src_node), e.src_port,
                                mapped.get(e.dst_node, e.dst_node), e.dst_port)
        result.compile_plan()
        return result, broken
