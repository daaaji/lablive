"""Generate the public built-in port catalog without discovery or user plugins."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .binding import mode_port
from .driver import DriverRegistry
from .modes import ModeRegistry
from .recipe import RecipeRegistry
from .workflow_format import FORMAT_VERSION


def _params(params):
    return {p.name: {"type": p.type.__name__, "unit": p.unit or "",
                     "required": bool(getattr(p, "required", False))} for p in params}


def builtin_catalog():
    drivers = DriverRegistry().load_all()
    modes = ModeRegistry().load_all()
    operations = []
    for driver in sorted(modes.list_drivers()):
        control = driver == "control"
        for mode in sorted(modes.modes_for(driver), key=lambda m: m.name):
            outputs = {}
            for key in mode.outputs:
                spec = mode_port(mode, key)
                outputs[key] = dict(dtype=spec.dtype, unit=spec.unit, shape=spec.shape)
                if spec.quantity:
                    outputs[key]["quantity"] = spec.quantity
                if spec.value_kind:
                    outputs[key]["value_kind"] = spec.value_kind
            operations.append(dict(kind="control" if control else "instrument", driver=driver,
                                   mode=mode.name, roles=[] if control else drivers.get(driver).roles,
                                   params=_params(mode.params), outputs=outputs))
    recipes = [dict(recipe=r["name"], required_roles=r["required_roles"], optional_roles=r["optional_roles"],
                    params=_params(r["params"]), outputs=r["output_ports"])
               for r in RecipeRegistry().load_all().list()]
    return {
        "format_version": FORMAT_VERSION,
        "kinds": {
            "instrument": {"inputs": [], "outputs": ["record"], "fields": "operations"},
            "control": {"inputs": [], "outputs": ["record"], "fields": "operations"},
            "source": {"inputs": [], "outputs": ["record"], "fields": "recipes"},
            "math": {"inputs": ["in"], "outputs": ["record"], "fields": "expression"},
            "plot": {"inputs": ["in"], "outputs": []},
            "sink": {"inputs": ["in"], "outputs": []},
        },
        "operations": operations,
        "recipes": recipes,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(json.dumps(builtin_catalog(), indent=2, ensure_ascii=False,
                                      allow_nan=False) + "\n", encoding="utf-8")
