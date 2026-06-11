#!/usr/bin/env python3
"""Tests for the connection-standard ports manifest + check_ports.py.

Mirrors test_organ.py's role for the contract: these pin the *ports* half of
the standard (CONNECTORS.md) so a manifest drift — a renamed key, a type that
left the vocabulary, a declared port decide() doesn't actually touch — fails CI.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import check_ports
import organ

HERE = Path(__file__).parent


def _load(name):
    with open(HERE / name) as fh:
        return json.load(fh)


# ---------------------------------------------------------------------------
# Manifest shape + vocabulary
# ---------------------------------------------------------------------------

def test_ports_json_parses_and_has_shape():
    ports = _load("ports.json")
    assert isinstance(ports["inputs"], list) and ports["inputs"]
    assert isinstance(ports["outputs"], list) and ports["outputs"]
    for side in ("inputs", "outputs"):
        for port in ports[side]:
            assert isinstance(port["name"], str) and port["name"]
            assert isinstance(port["type"], str) and port["type"]
    for port in ports["inputs"]:
        if "required" in port:
            assert isinstance(port["required"], bool)


def test_every_port_type_is_in_vocabulary_or_proposed():
    ports = _load("ports.json")
    published, proposed = check_ports.load_vocabulary()
    vocab = published | proposed
    for side in ("inputs", "outputs"):
        for port in ports[side]:
            assert port["type"] in vocab, (
                f"{side}.{port['name']} type {port['type']!r} not in vocabulary"
            )


def test_proposed_types_do_not_shadow_published():
    published, proposed = check_ports.load_vocabulary()
    assert not (published & proposed), "proposed type already exists upstream"


def test_vendored_snapshot_has_tenantcontext():
    # The input port relies on TenantContext being a published vocabulary type.
    published, _ = check_ports.load_vocabulary()
    assert "TenantContext" in published


def test_proposed_accessverdict_present_with_schema():
    proposed = _load("proposed_types.json")["types"]
    assert "AccessVerdict" in proposed
    schema = proposed["AccessVerdict"]["schema"]
    # The schema must cover every flat key decide() writes under output.
    written = set(organ.decide({"tenant_slug": "gliderol", "creds_configured": True})["output"])
    assert written.issubset(set(schema)), (
        f"AccessVerdict schema misses output keys: {written - set(schema)}"
    )


# ---------------------------------------------------------------------------
# decide() really reads/writes the declared names
# ---------------------------------------------------------------------------

def test_declared_inputs_are_read_by_decide():
    ports = _load("ports.json")
    src = (HERE / "organ.py").read_text()
    for port in ports["inputs"]:
        assert port["name"] in src, f"input {port['name']!r} not referenced in organ.py"


def test_declared_outputs_are_written_on_every_sample():
    ports = _load("ports.json")
    declared = [p["name"] for p in ports["outputs"]]
    states = [{}]
    for p in sorted((HERE / "samples").glob("*.json")):
        states.append(_load(f"samples/{p.name}").get("state") or {})
    for state in states:
        out = organ.decide(state)["output"]
        for name in declared:
            assert name in out, f"output {name!r} missing for state {state!r}"


def test_required_input_is_the_gate_key():
    ports = _load("ports.json")
    required = [p["name"] for p in ports["inputs"] if p.get("required")]
    # tenant_slug is the one input without which the gate fail-safes to refuse.
    assert "tenant_slug" in required
    assert organ.decide({"creds_configured": True})["output"]["refusal_reason"] == "no_tenant"


# ---------------------------------------------------------------------------
# check_ports.py end-to-end (mirrors the conformance Action step)
# ---------------------------------------------------------------------------

def test_check_catches_unknown_type():
    # A type in neither the snapshot nor proposed must be rejected.
    bad = {"inputs": [{"name": "tenant_slug", "type": "NopeType", "required": True}], "outputs": []}
    published, proposed = check_ports.load_vocabulary()
    assert check_ports.check_types_in_vocab(bad, published, proposed) is False


def test_check_catches_undeclared_output():
    # An output name decide() never writes must be rejected.
    bad = {"inputs": [], "outputs": [{"name": "not_a_real_output_key", "type": "AccessVerdict"}]}
    assert check_ports.check_decide_reads_and_writes(bad) is False


def test_check_catches_unread_input():
    bad = {"inputs": [{"name": "totally_unread_key", "type": "TenantContext"}], "outputs": []}
    assert check_ports.check_decide_reads_and_writes(bad) is False


def test_check_ports_script_passes():
    res = subprocess.run(
        [sys.executable, str(HERE / "check_ports.py")],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"check_ports.py failed:\n{res.stdout}\n{res.stderr}"
    assert "ports conformance OK" in res.stdout


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
