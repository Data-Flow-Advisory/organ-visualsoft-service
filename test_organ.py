#!/usr/bin/env python3
"""Tests for the VisualSoft access-gate organ."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import organ
from organ import (
    DEFAULT_ALLOWED_SLUGS,
    decide,
    resolve_allowed_slugs,
    run_organ,
    _normalise_slug,
    _parse_raw_slugs,
)

HERE = Path(__file__).parent


# ---------------------------------------------------------------------------
# Core gate: allow / refuse
# ---------------------------------------------------------------------------

def test_allowed_tenant_with_creds_allows():
    r = decide({"tenant_slug": "gliderol", "creds_configured": True})
    out = r["output"]
    assert out["decision"] == "allow"
    assert out["available"] is True
    assert out["proceed"] is True
    assert out["tenant_allowed"] is True
    assert out["refusal_reason"] is None
    assert r["self_metric"]["confidence"] >= 0.9


def test_disallowed_tenant_refuses():
    r = decide({"tenant_slug": "acme", "creds_configured": True})
    out = r["output"]
    assert out["decision"] == "refuse"
    assert out["available"] is False
    assert out["proceed"] is False
    assert out["tenant_allowed"] is False
    assert out["refusal_reason"] == "tenant_not_allowed"
    # Confident refusal — slug present, clearly not in the allow set.
    assert r["self_metric"]["confidence"] >= 0.9


def test_allowed_tenant_without_creds_refuses_creds_missing():
    r = decide({"tenant_slug": "gliderol", "creds_configured": False})
    out = r["output"]
    assert out["decision"] == "refuse"
    assert out["available"] is False
    assert out["tenant_allowed"] is True
    assert out["refusal_reason"] == "creds_missing"


def test_no_tenant_refuses_no_tenant():
    r = decide({"creds_configured": True})
    out = r["output"]
    assert out["decision"] == "refuse"
    assert out["refusal_reason"] == "no_tenant"
    assert out["tenant_allowed"] is False
    # Decision rests on absent input -> low confidence.
    assert r["self_metric"]["confidence"] <= 0.5


def test_null_tenant_slug_refuses():
    r = decide({"tenant_slug": None, "creds_configured": True})
    assert r["output"]["refusal_reason"] == "no_tenant"


# ---------------------------------------------------------------------------
# Slug normalisation
# ---------------------------------------------------------------------------

def test_slug_normalisation_case_and_whitespace():
    r = decide({"tenant_slug": "  GLIDEROL  ", "creds_configured": True})
    assert r["output"]["decision"] == "allow"
    assert r["output"]["resolved_slug"] == "gliderol"


def test_normalise_slug_non_string():
    assert _normalise_slug(123) == ""
    assert _normalise_slug(None) == ""
    assert _normalise_slug("  X ") == "x"


# ---------------------------------------------------------------------------
# Allow-list resolution priority
# ---------------------------------------------------------------------------

def test_default_allow_set_is_gliderol():
    assert resolve_allowed_slugs({}, {}) == ["gliderol"]


def test_explicit_allowed_slugs_override():
    allowed = resolve_allowed_slugs(
        {"allowed_slugs": ["Acme", "gliderol"]}, {}
    )
    assert allowed == ["acme", "gliderol"]


def test_explicit_allowed_slugs_admits_new_tenant():
    r = decide(
        {"tenant_slug": "acme", "creds_configured": True, "allowed_slugs": ["acme"]}
    )
    assert r["output"]["decision"] == "allow"


def test_raw_env_string_parsed_from_context():
    allowed = resolve_allowed_slugs(
        {}, {"allowed_slugs_raw": "gliderol, Acme , ,foo"}
    )
    assert allowed == ["acme", "foo", "gliderol"]


def test_raw_env_string_admits_tenant():
    r = decide(
        {"tenant_slug": "foo", "creds_configured": True},
        {"allowed_slugs_raw": "gliderol,foo"},
    )
    assert r["output"]["decision"] == "allow"


def test_explicit_list_beats_raw_string():
    # state.allowed_slugs has higher priority than context.allowed_slugs_raw
    allowed = resolve_allowed_slugs(
        {"allowed_slugs": ["only"]}, {"allowed_slugs_raw": "other"}
    )
    assert allowed == ["only"]


def test_default_override_via_context():
    allowed = resolve_allowed_slugs({}, {"default_allowed_slugs": ["zzz"]})
    assert allowed == ["zzz"]


def test_empty_raw_falls_back_to_default():
    assert resolve_allowed_slugs({}, {"allowed_slugs_raw": "  ,, "}) == ["gliderol"]
    assert resolve_allowed_slugs({}, {"allowed_slugs_raw": ""}) == ["gliderol"]


def test_parse_raw_slugs_helper():
    assert _parse_raw_slugs("a,b,a") == ["a", "b"]
    assert _parse_raw_slugs("") == []
    assert _parse_raw_slugs(None) == []
    assert _parse_raw_slugs(42) == []


def test_allow_set_never_empty():
    # Even with junk inputs everywhere, the default backstops it.
    assert resolve_allowed_slugs(
        {"allowed_slugs": []}, {"allowed_slugs_raw": None, "default_allowed_slugs": []}
    ) == list(DEFAULT_ALLOWED_SLUGS)


# ---------------------------------------------------------------------------
# Operations surface
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "op", ["lookup_order", "lookup_customer", "list_products", "live_summary"]
)
def test_operation_passthrough_and_proceed(op):
    r = decide({"tenant_slug": "gliderol", "creds_configured": True, "operation": op})
    assert r["output"]["operation"] == op
    assert r["output"]["proceed"] is True


def test_operation_default_is_availability_check():
    r = decide({"tenant_slug": "gliderol", "creds_configured": True})
    assert r["output"]["operation"] == "availability_check"


def test_lookup_refused_does_not_proceed():
    r = decide(
        {"tenant_slug": "acme", "creds_configured": True, "operation": "lookup_order"}
    )
    assert r["output"]["proceed"] is False


# ---------------------------------------------------------------------------
# Fail-safe behaviour
# ---------------------------------------------------------------------------

def test_empty_state_refuses_low_confidence():
    r = decide({})
    assert r["output"]["decision"] == "refuse"
    assert r["output"]["refusal_reason"] == "no_tenant"
    assert r["self_metric"]["confidence"] <= 0.5


def test_none_state_refuses():
    r = decide(None, None)
    assert r["output"]["decision"] == "refuse"
    assert r["self_metric"]["confidence"] <= 0.5


def test_non_dict_state_refuses():
    r = decide("garbage", 5)  # type: ignore[arg-type]
    assert r["output"]["decision"] == "refuse"


def test_creds_signal_absent_lowers_confidence_for_allowed_tenant():
    # Allowed slug but creds_configured key absent -> not confident enough to allow.
    r = decide({"tenant_slug": "gliderol"})
    assert r["output"]["decision"] == "refuse"
    assert r["output"]["refusal_reason"] == "creds_missing"
    assert r["self_metric"]["confidence"] <= 0.7


# ---------------------------------------------------------------------------
# Determinism + contract shape
# ---------------------------------------------------------------------------

def test_deterministic():
    state = {"tenant_slug": "gliderol", "creds_configured": True}
    a = decide(dict(state))
    b = decide(dict(state))
    assert a == b


def test_contract_shape_keys_present():
    r = decide({"tenant_slug": "gliderol", "creds_configured": True})
    assert set(r.keys()) == {"output", "rationale", "self_metric"}
    assert isinstance(r["rationale"], str) and r["rationale"]
    assert "confidence" in r["self_metric"]
    c = r["self_metric"]["confidence"]
    assert isinstance(c, (int, float)) and 0.0 <= c <= 1.0


def test_run_organ_wrapper():
    r = run_organ({"state": {"tenant_slug": "gliderol", "creds_configured": True}})
    assert r["output"]["decision"] == "allow"


def test_run_organ_non_dict():
    r = run_organ("nope")  # type: ignore[arg-type]
    assert r["output"]["decision"] == "refuse"


def test_rationale_mentions_cross_tenant_for_disallowed():
    r = decide({"tenant_slug": "acme", "creds_configured": True})
    assert "allow set" in r["rationale"]


# ---------------------------------------------------------------------------
# CLI / subprocess contract (mirrors the conformance check)
# ---------------------------------------------------------------------------

def _run_cli(payload: str):
    env = os.environ.copy()
    env["ORGAN_INPUT"] = payload
    return subprocess.run(
        [sys.executable, str(HERE / "organ.py")],
        env=env,
        capture_output=True,
        text=True,
    )


def test_cli_emits_valid_contract_json():
    res = _run_cli('{"state": {"tenant_slug": "gliderol", "creds_configured": true}}')
    assert res.returncode == 0
    data = json.loads(res.stdout)
    assert data["output"]["decision"] == "allow"
    assert "confidence" in data["self_metric"]


def test_cli_empty_state_is_exit_zero_refuse():
    res = _run_cli('{"state": {}}')
    assert res.returncode == 0  # a "no" verdict is still a successful decision
    data = json.loads(res.stdout)
    assert data["output"]["decision"] == "refuse"


def test_cli_invalid_json_nonzero_but_valid_envelope():
    res = _run_cli("{not json")
    assert res.returncode == 1
    data = json.loads(res.stdout)
    assert data["self_metric"]["confidence"] == 0.0


def test_all_samples_conform():
    samples = sorted((HERE / "samples").glob("*.json"))
    assert samples, "expected sample files"
    for sample in samples:
        res = _run_cli(str(sample))
        assert res.returncode == 0, f"{sample}: {res.stderr}"
        data = json.loads(res.stdout)
        for key in ("output", "rationale", "self_metric"):
            assert key in data, f"{sample} missing {key}"
        assert 0.0 <= data["self_metric"]["confidence"] <= 1.0


# ---------------------------------------------------------------------------
# Sample VERDICT pinning — guards against a verdict flip slipping past CI.
#
# test_all_samples_conform above (and check_contract.py in the conformance
# Action) only assert SHAPE: that each sample yields the {output, rationale,
# self_metric.confidence} envelope. A change that makes gliderol_allowed.json
# REFUSE — or, worse, makes foreign_tenant_refused.json ALLOW (a cross-tenant
# leak) — keeps the shape and would pass both. These tests pin the actual
# decision per sample, and a drift guard fails if a new sample lands without
# a pinned expectation.
# ---------------------------------------------------------------------------

SAMPLE_EXPECTATIONS = {
    "gliderol_allowed.json": {
        "decision": "allow",
        "available": True,
        "proceed": True,
        "tenant_allowed": True,
        "refusal_reason": None,
        "resolved_slug": "gliderol",
        "min_confidence": 0.9,
    },
    "foreign_tenant_refused.json": {
        "decision": "refuse",
        "available": False,
        "proceed": False,
        "tenant_allowed": False,
        "refusal_reason": "tenant_not_allowed",
        "resolved_slug": "holbeck",
        "min_confidence": 0.9,
    },
    "second_tenant_via_env.json": {
        "decision": "allow",
        "available": True,
        "proceed": True,
        "tenant_allowed": True,
        "refusal_reason": None,
        "resolved_slug": "acme",
        "min_confidence": 0.9,
    },
}


def test_samples_pinned_to_expected_verdicts():
    for name, expected in SAMPLE_EXPECTATIONS.items():
        res = _run_cli(str(HERE / "samples" / name))
        assert res.returncode == 0, f"{name}: {res.stderr}"
        out = json.loads(res.stdout)["output"]
        conf = json.loads(res.stdout)["self_metric"]["confidence"]
        assert out["decision"] == expected["decision"], f"{name} decision flipped"
        assert out["available"] == expected["available"], f"{name} available flipped"
        assert out["proceed"] == expected["proceed"], f"{name} proceed flipped"
        assert out["tenant_allowed"] == expected["tenant_allowed"], f"{name} tenant_allowed flipped"
        assert out["refusal_reason"] == expected["refusal_reason"], f"{name} refusal_reason flipped"
        assert out["resolved_slug"] == expected["resolved_slug"], f"{name} resolved_slug flipped"
        assert conf >= expected["min_confidence"], f"{name} confidence dropped below floor"


def test_sample_expectations_cover_every_sample_on_disk():
    """Drift guard: every samples/*.json must have a pinned verdict above.

    Adding a sample file without a SAMPLE_EXPECTATIONS entry (or deleting one
    still listed) fails here — so the verdict-pinning can never silently fall
    out of sync with the sample set.
    """
    on_disk = {p.name for p in (HERE / "samples").glob("*.json")}
    pinned = set(SAMPLE_EXPECTATIONS)
    assert on_disk == pinned, (
        f"samples on disk {sorted(on_disk)} != pinned verdicts {sorted(pinned)}"
    )


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
