#!/usr/bin/env python3
"""Connection-standard ports check for organ-visualsoft-service.

Asserts the wiring contract described in the orchestrator CONNECTORS.md
(connection standard): a brick must publish a ``ports.json`` that declares the
state keys its ``decide()`` reads (inputs) and the keys it writes under
``output`` (outputs), each mapped to a type that exists in the type vocabulary
(``types.json``). This lets the orchestrator wire bricks together by matching
output ports to input ports without reading any code.

Checks performed:
  1. ports.json parses and has the {"inputs":[{name,type,required}],
     "outputs":[{name,type}]} shape.
  2. Every declared type exists in the types.json vocabulary.
  3. READS — the set of ``state.get("X")`` / ``"X" in state`` keys that
     ``organ.py``'s decide() actually reads equals the declared input names,
     in BOTH directions (no undeclared read, no declared-but-never-read port).
  4. WRITES — the union of top-level keys under ``output`` produced across all
     samples/*.json AND the empty state equals the declared output names, in
     BOTH directions (no undeclared produced key, no declared-but-never-produced
     port).

This is a single-operation organ (no ``op``/``kind`` discriminator), so the
reads and writes are exact-match rather than per-call-subset. Exit non-zero on
any violation so the conformance Action goes RED.
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Set, Tuple

HERE = Path(__file__).resolve().parent
PORTS = HERE / "ports.json"
TYPES = HERE / "types.json"
ORGAN = HERE / "organ.py"
SAMPLES_DIR = HERE / "samples"


def _fail(msg: str) -> None:
    print(f"::error::{msg}")
    sys.exit(1)


def load_ports() -> dict:
    if not PORTS.exists():
        _fail("ports.json is missing — the brick does not publish its wiring ports.")
    try:
        return json.loads(PORTS.read_text())
    except json.JSONDecodeError as exc:
        _fail(f"ports.json is not valid JSON: {exc}")


def load_vocabulary() -> Set[str]:
    if not TYPES.exists():
        _fail("types.json is missing — cannot validate port types against the vocabulary.")
    try:
        data = json.loads(TYPES.read_text())
    except json.JSONDecodeError as exc:
        _fail(f"types.json is not valid JSON: {exc}")
    return {k for k in data.keys() if not k.startswith("_")}


def check_shape(ports: dict, vocab: Set[str]) -> Tuple[List[str], List[str]]:
    if not isinstance(ports, dict):
        _fail("ports.json top-level must be a JSON object.")
    for key in ("inputs", "outputs"):
        if key not in ports:
            _fail(f"ports.json missing required {key!r} array.")
        if not isinstance(ports[key], list):
            _fail(f"ports.json {key!r} must be a list.")

    input_names: List[str] = []
    for i, port in enumerate(ports["inputs"]):
        if not isinstance(port, dict):
            _fail(f"ports.json inputs[{i}] must be an object.")
        for field in ("name", "type", "required"):
            if field not in port:
                _fail(f"ports.json inputs[{i}] missing {field!r}.")
        if not isinstance(port["name"], str) or not port["name"]:
            _fail(f"ports.json inputs[{i}].name must be a non-empty string.")
        if not isinstance(port["required"], bool):
            _fail(f"ports.json inputs[{i}].required must be a boolean.")
        if port["type"] not in vocab:
            _fail(
                f"ports.json inputs[{i}] ({port['name']!r}) type {port['type']!r} "
                f"is not in the type vocabulary {sorted(vocab)}."
            )
        input_names.append(port["name"])

    output_names: List[str] = []
    for i, port in enumerate(ports["outputs"]):
        if not isinstance(port, dict):
            _fail(f"ports.json outputs[{i}] must be an object.")
        for field in ("name", "type"):
            if field not in port:
                _fail(f"ports.json outputs[{i}] missing {field!r}.")
        if not isinstance(port["name"], str) or not port["name"]:
            _fail(f"ports.json outputs[{i}].name must be a non-empty string.")
        if port["type"] not in vocab:
            _fail(
                f"ports.json outputs[{i}] ({port['name']!r}) type {port['type']!r} "
                f"is not in the type vocabulary {sorted(vocab)}."
            )
        output_names.append(port["name"])

    if len(input_names) != len(set(input_names)):
        _fail("ports.json has duplicate input port names.")
    if len(output_names) != len(set(output_names)):
        _fail("ports.json has duplicate output port names.")

    return input_names, output_names


def ast_state_reads() -> Set[str]:
    """Collect the state keys decide() reads: state.get("X") and "X" in state."""
    tree = ast.parse(ORGAN.read_text())
    reads: Set[str] = set()

    for node in ast.walk(tree):
        # state.get("X")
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
            reads.add(node.args[0].value)
        # "X" in state
        if (
            isinstance(node, ast.Compare)
            and len(node.ops) == 1
            and isinstance(node.ops[0], ast.In)
            and isinstance(node.left, ast.Constant)
            and isinstance(node.left.value, str)
            and isinstance(node.comparators[0], ast.Name)
            and node.comparators[0].id == "state"
        ):
            reads.add(node.left.value)

    return reads


def runtime_output_keys() -> Set[str]:
    """Union of top-level keys under `output` across every sample + empty state."""
    produced: Set[str] = set()
    inputs = ['{"state":{}}'] + [
        str(p) for p in sorted(SAMPLES_DIR.glob("*.json"))
    ] if SAMPLES_DIR.exists() else ['{"state":{}}']

    for inp in inputs:
        env = os.environ.copy()
        env["ORGAN_INPUT"] = inp
        result = subprocess.run(
            ["python3", str(ORGAN)],
            env=env,
            capture_output=True,
            text=True,
        )
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError:
            _fail(f"organ.py produced invalid JSON for input {inp!r}: {result.stdout!r}")
        out = data.get("output")
        if not isinstance(out, dict):
            _fail(f"organ.py output is not a dict for input {inp!r}.")
        produced.update(out.keys())

    return produced


def main() -> None:
    vocab = load_vocabulary()
    ports = load_ports()
    declared_inputs, declared_outputs = check_shape(ports, vocab)
    print(f"✓ ports.json parses, shape OK, all types ∈ {sorted(vocab)}")

    # READS — exact match (single-op organ).
    declared_in = set(declared_inputs)
    actual_reads = ast_state_reads()
    undeclared = actual_reads - declared_in
    if undeclared:
        _fail(
            f"decide() reads state keys not declared as input ports: "
            f"{sorted(undeclared)}"
        )
    dead = declared_in - actual_reads
    if dead:
        _fail(
            f"ports.json declares input ports that decide() never reads from "
            f"state: {sorted(dead)}"
        )
    print(f"✓ inputs match decide() state reads exactly: {sorted(declared_in)}")

    # WRITES — exact match against produced output-key union.
    declared_out = set(declared_outputs)
    produced = runtime_output_keys()
    undeclared_out = produced - declared_out
    if undeclared_out:
        _fail(
            f"decide() writes output keys not declared as output ports: "
            f"{sorted(undeclared_out)}"
        )
    dead_out = declared_out - produced
    if dead_out:
        _fail(
            f"ports.json declares output ports that decide() never produces: "
            f"{sorted(dead_out)}"
        )
    print(f"✓ outputs match decide() produced keys exactly: {sorted(declared_out)}")

    print("✓ ports contract OK")


if __name__ == "__main__":
    main()
