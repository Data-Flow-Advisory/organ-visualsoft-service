#!/usr/bin/env python3
"""Tests for the connection-standard ports.json contract.

Pins the live ports.json against decide()'s real reads/writes (via check_ports.py
as a subprocess) and proves check_ports.py actually rejects each violation class
(undeclared input, bad type, dead input port, undeclared/dead output port).
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


def _run_check(cwd: Path) -> subprocess.CompletedProcess:
    # Run the check_ports.py living in `cwd` (it anchors all paths on its own
    # __file__ dir), so negative scaffolds in a tmp dir are actually exercised.
    return subprocess.run(
        [sys.executable, str(cwd / "check_ports.py")],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )


def test_ports_json_parses_and_has_shape():
    ports = json.loads((HERE / "ports.json").read_text())
    assert isinstance(ports["inputs"], list) and ports["inputs"]
    assert isinstance(ports["outputs"], list) and ports["outputs"]
    for p in ports["inputs"]:
        assert set(p) >= {"name", "type", "required"}
        assert isinstance(p["required"], bool)
    for p in ports["outputs"]:
        assert set(p) >= {"name", "type"}


def test_every_type_is_in_vocabulary():
    vocab = {
        k for k in json.loads((HERE / "types.json").read_text()) if not k.startswith("_")
    }
    ports = json.loads((HERE / "ports.json").read_text())
    for p in ports["inputs"] + ports["outputs"]:
        assert p["type"] in vocab, f"{p['name']} type {p['type']} not in vocab"


def test_live_check_ports_passes():
    """The shipped ports.json must pass check_ports.py against the real organ."""
    result = _run_check(HERE)
    assert result.returncode == 0, f"check_ports.py failed:\n{result.stdout}\n{result.stderr}"


def _scaffold(tmp_path: Path, ports_obj: dict) -> Path:
    """Copy organ.py + types.json + samples into tmp, write a custom ports.json."""
    (tmp_path / "organ.py").write_text((HERE / "organ.py").read_text())
    (tmp_path / "types.json").write_text((HERE / "types.json").read_text())
    (tmp_path / "check_ports.py").write_text((HERE / "check_ports.py").read_text())
    samples = tmp_path / "samples"
    samples.mkdir()
    for s in (HERE / "samples").glob("*.json"):
        (samples / s.name).write_text(s.read_text())
    (tmp_path / "ports.json").write_text(json.dumps(ports_obj))
    return tmp_path


def _base_ports() -> dict:
    return json.loads((HERE / "ports.json").read_text())


def test_rejects_undeclared_input(tmp_path):
    ports = _base_ports()
    ports["inputs"] = [p for p in ports["inputs"] if p["name"] != "tenant_slug"]
    _scaffold(tmp_path, ports)
    result = _run_check(tmp_path)
    assert result.returncode != 0
    assert "tenant_slug" in (result.stdout + result.stderr)


def test_rejects_dead_input_port(tmp_path):
    ports = _base_ports()
    ports["inputs"].append({"name": "never_read", "type": "string", "required": False})
    _scaffold(tmp_path, ports)
    result = _run_check(tmp_path)
    assert result.returncode != 0
    assert "never_read" in (result.stdout + result.stderr)


def test_rejects_bad_type(tmp_path):
    ports = _base_ports()
    ports["inputs"][0]["type"] = "not_a_real_type"
    _scaffold(tmp_path, ports)
    result = _run_check(tmp_path)
    assert result.returncode != 0
    assert "not_a_real_type" in (result.stdout + result.stderr)


def test_rejects_undeclared_output(tmp_path):
    ports = _base_ports()
    ports["outputs"] = [p for p in ports["outputs"] if p["name"] != "decision"]
    _scaffold(tmp_path, ports)
    result = _run_check(tmp_path)
    assert result.returncode != 0
    assert "decision" in (result.stdout + result.stderr)


def test_rejects_dead_output_port(tmp_path):
    ports = _base_ports()
    ports["outputs"].append({"name": "phantom_out", "type": "string"})
    _scaffold(tmp_path, ports)
    result = _run_check(tmp_path)
    assert result.returncode != 0
    assert "phantom_out" in (result.stdout + result.stderr)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
