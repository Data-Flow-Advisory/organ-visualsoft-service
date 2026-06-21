#!/usr/bin/env python3
"""Connection-standard (ports) conformance check for organ-visualsoft-service.

Extends the contract check (check_contract.py) with the *ports* half of the
standard described in orchestrator CONNECTORS.md — "the Lego stud". It asserts:

  1. ``ports.json`` parses and has the ``{inputs:[{name,type,required}],
     outputs:[{name,type}]}`` shape.
  2. Every declared ``type`` exists in the connection-type vocabulary —
     resolved as the vendored snapshot ``vocab_types.json`` (a pinned copy of
     the PRIVATE orchestrator ``types.json``; the conformance Action's
     repo-scoped token can't read another private repo, so we validate against
     the snapshot, not a live cross-repo fetch) UNION this organ's own
     ``proposed_types.json``. Proposed types pass but emit a loud ``::notice::``.
  3. ``decide()`` actually **reads each declared input name** (the key appears
     in ``organ.py`` and is exercised by at least one sample's ``state``) and
     **writes each declared output name** (the key is present under
     ``output`` when ``decide`` is run on every sample + empty state) — i.e.
     the manifest's wiring addresses are real, "sampled against the organ's
     own samples" per CONNECTORS.md.

A "no valid ports manifest" organ is connectable-by-luck only; this makes the
ports contract machine-checked so the composer only ever type-wires manifests
that match the code. Stdlib-only; exits non-zero on any violation.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).parent


def _fail(msg: str) -> None:
    print(f"::error::{msg}")


def _load_json(path: Path):
    with open(path, "r") as fh:
        return json.load(fh)


def load_vocabulary():
    """Effective vocabulary = vendored upstream snapshot UNION proposed types.

    Returns ``(published_names, proposed_names)``.
    """
    snap = _load_json(HERE / "vocab_types.json")
    published = set(snap.get("types", {}))

    proposed: set = set()
    proposed_path = HERE / "proposed_types.json"
    if proposed_path.exists():
        proposed = set(_load_json(proposed_path).get("types", {}))

    overlap = published & proposed
    if overlap:
        # A proposed type that already exists upstream should be removed from
        # proposed_types.json (and the snapshot re-synced), not shadowed here.
        _fail(
            "proposed_types.json re-declares types already in the published "
            f"vocabulary: {sorted(overlap)} — promote/delete them."
        )
        sys.exit(1)
    return published, proposed


def check_ports_shape(ports):
    ok = True
    if not isinstance(ports, dict):
        _fail("ports.json top-level is not a JSON object")
        return False
    for side in ("inputs", "outputs"):
        if side not in ports:
            _fail(f"ports.json missing required key {side!r}")
            ok = False
            continue
        if not isinstance(ports[side], list):
            _fail(f"ports.json {side!r} is not a list")
            ok = False
            continue
        for i, port in enumerate(ports[side]):
            if not isinstance(port, dict):
                _fail(f"ports.json {side}[{i}] is not an object")
                ok = False
                continue
            for req_key in ("name", "type"):
                if not isinstance(port.get(req_key), str) or not port[req_key]:
                    _fail(f"ports.json {side}[{i}] missing non-empty {req_key!r}")
                    ok = False
            if side == "inputs" and "required" in port and not isinstance(
                port["required"], bool
            ):
                _fail(f"ports.json inputs[{i}].required must be a bool when present")
                ok = False
    return ok


def check_types_in_vocab(ports, published, proposed):
    ok = True
    for side in ("inputs", "outputs"):
        for port in ports.get(side, []):
            t = port.get("type")
            name = port.get("name")
            if t in published:
                print(f"✓ type OK: {side}.{name} -> {t} (published vocabulary)")
            elif t in proposed:
                print(
                    f"::notice::type PROPOSED: {side}.{name} -> {t} is NOT yet in "
                    f"the published vocabulary; staged in proposed_types.json for "
                    f"promotion into orchestrator/types.json."
                )
            else:
                _fail(
                    f"{side}.{name} declares type {t!r} which is not in the "
                    f"vocabulary (vocab_types.json) nor proposed (proposed_types.json)"
                )
                ok = False
    return ok


def _sample_states():
    """Every samples/*.json state, plus the empty-state fail-safe case."""
    states = [{}]
    for p in sorted((HERE / "samples").glob("*.json")):
        try:
            states.append(_load_json(p).get("state") or {})
        except json.JSONDecodeError:
            pass  # malformed samples are the contract check's problem, not ours
    return states


def check_decide_reads_and_writes(ports):
    """decide() reads each declared input name and writes each declared output name."""
    import organ  # local import so a syntax error surfaces in the Tests step too

    organ_src = (HERE / "organ.py").read_text()
    sample_states = _sample_states()
    sample_state_keys = set().union(*sample_states) if sample_states else set()

    ok = True

    # Inputs: name is referenced in organ.py AND exercised by a sample state.
    for port in ports.get("inputs", []):
        name = port["name"]
        in_source = name in organ_src
        in_samples = name in sample_state_keys
        if in_source and in_samples:
            print(f"✓ input read: state[{name!r}] is read by decide() and in samples")
        else:
            missing = []
            if not in_source:
                missing.append("not referenced in organ.py")
            if not in_samples:
                missing.append("not present in any sample state")
            _fail(f"declared input {name!r} unverified: {', '.join(missing)}")
            ok = False

    # Outputs: name is a key under output for EVERY sample + empty state.
    declared_outputs = [p["name"] for p in ports.get("outputs", [])]
    if declared_outputs:
        for state in sample_states:
            result = organ.decide(state)
            out = result.get("output")
            if not isinstance(out, dict):
                _fail(f"decide() output is not a dict for state {state!r}")
                ok = False
                continue
            for name in declared_outputs:
                if name not in out:
                    _fail(
                        f"declared output {name!r} not written by decide() "
                        f"for state {state!r}"
                    )
                    ok = False
        if ok:
            for name in declared_outputs:
                print(f"✓ output written: output[{name!r}] present on all samples")
    return ok


def main() -> None:
    ports_path = HERE / "ports.json"
    if not ports_path.exists():
        _fail("no ports.json — this organ is connectable-by-luck only (CONNECTORS.md)")
        sys.exit(1)

    try:
        ports = _load_json(ports_path)
    except json.JSONDecodeError as exc:
        _fail(f"ports.json is not valid JSON: {exc}")
        sys.exit(1)
    print("✓ ports.json parses")

    published, proposed = load_vocabulary()

    ok = True
    ok &= check_ports_shape(ports)
    ok &= check_types_in_vocab(ports, published, proposed)
    ok &= check_decide_reads_and_writes(ports)

    if not ok:
        print("::error::ports conformance FAILED")
        sys.exit(1)
    print("✓ ports conformance OK")


if __name__ == "__main__":
    main()
