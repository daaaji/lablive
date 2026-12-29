"""Versioned Studio file boundary. Reading a workflow never loads device plugins."""
from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path

FORMAT_VERSION = 1
SCHEMA_PATH = Path(__file__).with_name("workflow.schema.json")


@lru_cache(maxsize=1)
def _validator():
    from jsonschema import Draft202012Validator

    return Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"중복 JSON 키: {key}")
        result[key] = value
    return result


def _finite(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"유한한 JSON 숫자가 필요합니다: {token}")
    return value


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=_unique,
                      parse_constant=_finite, parse_float=_finite)


def _legacy(data):
    # Only unversioned files used implicit endpoints. Never repair a v1 edge.
    result = dict(data, format_version=FORMAT_VERSION)
    result.setdefault("edges", [])
    if isinstance(result["edges"], list):
        result["edges"] = [{"src_port": "record", "dst_port": "in", **edge}
                           if isinstance(edge, dict) else edge for edge in result["edges"]]
    if isinstance(result.get("groups"), list):
        result["groups"] = [dict(g, loop_mode=g["loop_mode"].lower())
                            if isinstance(g, dict) and isinstance(g.get("loop_mode"), str) else g
                            for g in result["groups"]]
    return result


def validate_workflow(data):
    if not isinstance(data, dict):
        raise ValueError("워크플로우 JSON 객체가 필요합니다.")
    if "format_version" not in data:
        data = _legacy(data)
    version = data["format_version"]
    if type(version) is not int or version != FORMAT_VERSION:
        raise ValueError(f"지원하지 않는 워크플로우 형식 버전: {version!r} (지원: {FORMAT_VERSION})")
    error = next(_validator().iter_errors(data), None)
    if error:
        raise ValueError(f"워크플로우 형식 오류 {error.json_path}: {error.message}")
    for section in ("groups", "nodes"):
        seen = set()
        for item in data.get(section, []):
            if item["id"] in seen:
                raise ValueError(f"{section}: 중복 ID ({item['id']})")
            seen.add(item["id"])
    # A lost group must not silently turn an instrument into a free-running node.
    groups = {g["id"] for g in data.get("groups", [])}
    for section, key in (("groups", "parent_group_id"), ("nodes", "group_id")):
        for item in data.get(section, []):
            if item.get(key) is not None and item[key] not in groups:
                raise ValueError(f"{item['id']}: 그룹 없음 ({item[key]})")
    return data
