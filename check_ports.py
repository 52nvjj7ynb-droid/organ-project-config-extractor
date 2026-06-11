#!/usr/bin/env python3
"""
Connection-standard ports conformance check for the project-config-extractor organ.

Asserts, with a non-zero exit on any failure (so CI goes red):

  1. ports.json parses and has the {inputs:[{name,type,required}], outputs:[{name,type}]}
     shape.
  2. Every declared port type exists in the vendored types.json vocabulary.
  3. decide() READS exactly the declared input names — static AST scan of
     `state.get("<literal>")` calls in organ.py; the set of read keys must equal
     the set of declared input names (no undeclared read, no phantom declared input).
  4. decide() WRITES exactly the declared output names — behavioural union over a
     set of representative states covering the eligible/valid path and every
     rejection path. Every key produced under result["output"] must be declared,
     and every declared output must be produced by at least one representative call.

The canonical standard (orchestrator CONNECTORS.md + types.json) is unreachable to
this build; types.json is vendored. See its _comment for the reconciliation note.
"""

from __future__ import annotations

import ast
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

_PRIMITIVE_REQUIRED = {"name", "type"}


def _fail(msg: str) -> "NoReturn":  # type: ignore[name-defined]
    print(f"FAIL: {msg}")
    sys.exit(1)


def _load_json(name: str) -> dict:
    path = os.path.join(HERE, name)
    if not os.path.exists(path):
        _fail(f"{name} not found")
    try:
        with open(path) as f:
            return json.load(f)
    except Exception as e:
        _fail(f"{name} does not parse as JSON: {e}")


# --------------------------------------------------------------------------- #
# 1. ports.json shape
# --------------------------------------------------------------------------- #
def check_ports_shape(ports: dict) -> tuple[list[dict], list[dict]]:
    if not isinstance(ports, dict):
        _fail("ports.json is not an object")
    for key in ("inputs", "outputs"):
        if key not in ports or not isinstance(ports[key], list):
            _fail(f"ports.json missing list '{key}'")
    for p in ports["inputs"]:
        if not isinstance(p, dict) or not (_PRIMITIVE_REQUIRED | {"required"}) <= set(p):
            _fail(f"input port malformed (need name,type,required): {p}")
        if not isinstance(p["required"], bool):
            _fail(f"input port 'required' must be bool: {p}")
    for p in ports["outputs"]:
        if not isinstance(p, dict) or not _PRIMITIVE_REQUIRED <= set(p):
            _fail(f"output port malformed (need name,type): {p}")
    return ports["inputs"], ports["outputs"]


# --------------------------------------------------------------------------- #
# 2. every type exists in the vocabulary
# --------------------------------------------------------------------------- #
def check_types(ports_inputs: list[dict], ports_outputs: list[dict], vocab: dict) -> None:
    types = vocab.get("types")
    if not isinstance(types, dict):
        _fail("types.json missing 'types' object")
    known = set(types)
    for p in ports_inputs + ports_outputs:
        if p["type"] not in known:
            _fail(f"port {p['name']!r} declares unknown type {p['type']!r} (vocab: {sorted(known)})")


# --------------------------------------------------------------------------- #
# 3. decide READS exactly the declared inputs (static AST scan)
# --------------------------------------------------------------------------- #
def _state_get_keys(source: str) -> set[str]:
    """Collect every literal key passed to `state.get("...")` in organ.py."""
    tree = ast.parse(source)
    keys: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "state"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            keys.add(node.args[0].value)
    return keys


def check_reads(ports_inputs: list[dict]) -> None:
    with open(os.path.join(HERE, "organ.py")) as f:
        read_keys = _state_get_keys(f.read())
    declared = {p["name"] for p in ports_inputs}
    undeclared = read_keys - declared
    if undeclared:
        _fail(f"organ reads state keys not declared as inputs: {sorted(undeclared)}")
    unread = declared - read_keys
    if unread:
        _fail(f"declared inputs never read from state by organ: {sorted(unread)}")


# --------------------------------------------------------------------------- #
# 4. decide WRITES exactly the declared outputs (behavioural union coverage)
# --------------------------------------------------------------------------- #
# Single output port (`config`): every branch — eligible/valid AND each rejection
# path — emits output={"config": ...}, so the union of produced keys == {"config"}.
# Representative states cover all branches to prove no branch leaks an extra key.
_REPRESENTATIVE_STATES = [
    # non-dict input -> reject
    {"transcript": "not-a-bundle"},
    # wrong interview type -> reject
    {"transcript": {"interview_type": "survey", "text": "x", "extracted": {}}},
    # empty transcript -> reject
    {"transcript": {"interview_type": "kickoff", "text": "   ", "extracted": {}}},
    # missing extraction -> reject
    {"transcript": {"interview_type": "kickoff", "text": "Q: Why?\nA: Because."}},
    # missing required field -> reject
    {"transcript": {"interview_type": "review", "text": "t", "extracted": {"purpose": "p"}}},
    # eligible + valid -> config
    {"transcript": {"interview_type": "kickoff", "text": "Q: Why?\nA: Because.",
                    "extracted": {"purpose": "p", "scope": "s", "desired_outcomes": "d"}}},
]


def check_writes(ports_outputs: list[dict]) -> None:
    sys.path.insert(0, HERE)
    import organ  # noqa: E402

    declared = {p["name"] for p in ports_outputs}
    produced: set[str] = set()
    for st in _REPRESENTATIVE_STATES:
        result = organ.decide(st)
        out = result.get("output")
        if isinstance(out, dict):
            for k in out:
                if k not in declared:
                    _fail(f"organ produced undeclared output key {k!r} for state op={st.get('op')!r}")
                produced.add(k)
    # also fold the committed samples in
    samples_dir = os.path.join(HERE, "samples")
    if os.path.isdir(samples_dir):
        for fn in sorted(os.listdir(samples_dir)):
            if not fn.endswith(".json"):
                continue
            with open(os.path.join(samples_dir, fn)) as f:
                payload = json.load(f)
            out = organ.decide(payload["state"], payload.get("context")).get("output")
            if isinstance(out, dict):
                for k in out:
                    if k not in declared:
                        _fail(f"sample {fn} produced undeclared output key {k!r}")
                    produced.add(k)
    unproduced = declared - produced
    if unproduced:
        _fail(f"declared outputs never produced by any representative call: {sorted(unproduced)}")


def main() -> int:
    ports = _load_json("ports.json")
    vocab = _load_json("types.json")
    inputs, outputs = check_ports_shape(ports)
    check_types(inputs, outputs, vocab)
    check_reads(inputs)
    check_writes(outputs)
    print("OK: ports.json conforms — shape, types, reads, and writes all verified.")
    print(f"  inputs : {[p['name'] for p in inputs]}")
    print(f"  outputs: {[p['name'] for p in outputs]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
