#!/usr/bin/env python3
"""
VisualSoft Access-Gate Organ — extracted decision logic from discovery-engine
``app/services/visualsoft_service.py``.

A pure, stdlib-only decider that reads ``{state, context}`` JSON on stdin (or
the file named by ``ORGAN_INPUT``) and writes ``{output, rationale,
self_metric}`` on stdout.

WHAT IT DECIDES
---------------
Live VisualSoft (VS3 commerce) access is **strictly tenant-scoped**: the
credentials are global env vars, so without an allow-list gate any tenant's
interview could read another tenant's commerce data (the cross-tenant leak
class CLAUDE.md warns about). The service grants access only to an allow-listed
set of slugs (default ``{"gliderol"}``, overridable via
``VISUALSOFT_ALLOWED_TENANT_SLUGS``) AND only when the connector's credentials
are actually configured.

This organ is the *pure decider* sliced out of that service. The original
``is_available_for_tenant`` / ``get_connector`` / ``lookup_*`` functions all
braid one judgement together with side effects (resolving a Tenant row,
building a SOAP connector, calling the WSDL). The judgement is:

    given a tenant slug, a creds-configured flag, and an allow-list config,
    should VisualSoft be reachable for this tenant — and should the requested
    operation proceed?

The organ is *handed* the facts it needs (the slug, the boolean
``creds_configured`` the caller computed by probing the connector, and the
allow-list — explicit or as a raw env string to parse). It performs no DB
lookup, builds no connector, makes no network call.

CONTRACT
--------
INPUT::

    {
      "state": {
        "tenant_slug": "gliderol",          # the tenant requesting access (str | null)
        "creds_configured": true,            # caller-probed: VisualSoftConnector().is_configured()
        "operation": "lookup_order",         # which surface is being gated (optional)
        "allowed_slugs": ["gliderol"]        # explicit allow set (optional)
      },
      "context": {
        "allowed_slugs_raw": "gliderol,acme", # raw VISUALSOFT_ALLOWED_TENANT_SLUGS env (optional)
        "default_allowed_slugs": ["gliderol"] # in-code default (optional)
      }
    }

OUTPUT::

    {
      "output": {
        "decision": "allow" | "refuse",
        "available": false,                  # VS reachable for this tenant?
        "proceed": false,                    # should the requested operation run?
        "tenant_allowed": false,             # slug is in the allow set?
        "refusal_reason": "tenant_not_allowed" | "no_tenant" | "creds_missing" | null,
        "resolved_slug": "gliderol",
        "allowed_slugs": ["gliderol"],
        "operation": "lookup_order"
      },
      "rationale": "...",
      "self_metric": { "confidence": 0.95, ... }
    }

Fail-safe: on empty/malformed state the verdict is **refuse** (never a
confident-wrong "yes"), at low confidence. ``decide()`` never raises.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Optional


# In-code default allow set, mirroring _DEFAULT_ALLOWED_SLUGS in the service.
DEFAULT_ALLOWED_SLUGS = ("gliderol",)

# The fail-open lookup surface (lookup_order / lookup_customer / list_products /
# live_summary) only proceeds when the connector is built, i.e. when access is
# available. availability_check is the cheap gate the interview flow calls first.
KNOWN_OPERATIONS = (
    "availability_check",
    "lookup_order",
    "lookup_customer",
    "list_products",
    "live_summary",
)


def _normalise_slug(slug: Any) -> str:
    """Lowercase + strip a slug, returning '' for anything non-string/empty."""
    if not isinstance(slug, str):
        return ""
    return slug.strip().lower()


def _normalise_slug_set(values: Any) -> List[str]:
    """Normalise an iterable of slugs into a sorted, de-duped, lowercased list."""
    out: set[str] = set()
    if isinstance(values, (list, tuple, set)):
        for v in values:
            s = _normalise_slug(v)
            if s:
                out.add(s)
    return sorted(out)


def _parse_raw_slugs(raw: Any) -> List[str]:
    """Parse a comma-separated env-style string into a normalised slug list.

    Mirrors ``_allowed_slugs()``'s split-on-comma + strip + lower in the service.
    """
    if not isinstance(raw, str) or not raw.strip():
        return []
    parts = [p.strip().lower() for p in raw.split(",") if p.strip()]
    return sorted(set(parts))


def resolve_allowed_slugs(state: Dict[str, Any], context: Dict[str, Any]) -> List[str]:
    """Resolve the effective allow set.

    Priority (highest first):
      1. ``state.allowed_slugs`` — an explicit list handed in.
      2. ``context.allowed_slugs_raw`` / ``state.allowed_slugs_raw`` — the raw
         ``VISUALSOFT_ALLOWED_TENANT_SLUGS`` env string, parsed here.
      3. ``context.default_allowed_slugs`` — an override of the in-code default.
      4. ``DEFAULT_ALLOWED_SLUGS`` — the hard-coded ``{"gliderol"}`` fallback.

    Always returns a non-empty list (the default backstops every empty case),
    so the gate never silently opens to "no restriction".
    """
    explicit = _normalise_slug_set(state.get("allowed_slugs"))
    if explicit:
        return explicit

    raw = context.get("allowed_slugs_raw")
    if raw is None:
        raw = state.get("allowed_slugs_raw")
    parsed = _parse_raw_slugs(raw)
    if parsed:
        return parsed

    override = _normalise_slug_set(context.get("default_allowed_slugs"))
    if override:
        return override

    return list(DEFAULT_ALLOWED_SLUGS)


def decide(state: Optional[Dict[str, Any]], context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Pure decider — return ``{output, rationale, self_metric}``.

    Never raises; fail-safe to ``refuse`` on malformed/empty input.
    """
    try:
        state = state if isinstance(state, dict) else {}
        context = context if isinstance(context, dict) else {}

        allowed = resolve_allowed_slugs(state, context)
        allowed_set = set(allowed)

        raw_slug = state.get("tenant_slug")
        resolved_slug = _normalise_slug(raw_slug)
        has_slug = bool(resolved_slug)

        has_creds_signal = "creds_configured" in state
        creds_configured = bool(state.get("creds_configured", False))

        operation = state.get("operation")
        if not isinstance(operation, str) or not operation.strip():
            operation = "availability_check"
        else:
            operation = operation.strip()

        tenant_allowed = has_slug and resolved_slug in allowed_set

        # Gate, in the same order the service checks: tenant present ->
        # tenant allowed -> creds configured. First failing rung decides.
        if not has_slug:
            decision = "refuse"
            refusal_reason = "no_tenant"
            available = False
        elif not tenant_allowed:
            decision = "refuse"
            refusal_reason = "tenant_not_allowed"
            available = False
        elif not creds_configured:
            decision = "refuse"
            refusal_reason = "creds_missing"
            available = False
        else:
            decision = "allow"
            refusal_reason = None
            available = True

        # The lookup surface only runs when the connector would be built,
        # i.e. when access is available. availability_check itself is just the
        # gate read, so "proceed" tracks availability for every operation.
        proceed = available

        output = {
            "decision": decision,
            "available": available,
            "proceed": proceed,
            "tenant_allowed": tenant_allowed,
            "refusal_reason": refusal_reason,
            "resolved_slug": resolved_slug,
            "allowed_slugs": allowed,
            "operation": operation,
        }

        # Confidence: high on a fully-specified decision; low when the decision
        # rests on absent input (no slug, or no creds signal). A refuse on a
        # well-specified disallowed tenant is itself a confident decision.
        if not has_slug:
            confidence = 0.3
        elif not tenant_allowed:
            confidence = 0.95  # confidently refused — slug present, not allowed
        elif not has_creds_signal:
            confidence = 0.6   # allowed tenant, but creds_configured was unstated
        else:
            confidence = 0.95

        rationale = _build_rationale(
            decision=decision,
            refusal_reason=refusal_reason,
            resolved_slug=resolved_slug,
            tenant_allowed=tenant_allowed,
            creds_configured=creds_configured,
            has_creds_signal=has_creds_signal,
            allowed=allowed,
            operation=operation,
        )

        self_metric = {
            "confidence": round(confidence, 3),
            "tenant_allowed": tenant_allowed,
            "available": available,
            "allowed_slug_count": len(allowed),
            "has_slug": has_slug,
            "has_creds_signal": has_creds_signal,
        }

        return {
            "output": output,
            "rationale": rationale,
            "self_metric": self_metric,
        }

    except Exception as exc:  # pragma: no cover - defensive, fail-safe to refuse
        return {
            "output": {
                "decision": "refuse",
                "available": False,
                "proceed": False,
                "tenant_allowed": False,
                "refusal_reason": "error",
                "resolved_slug": "",
                "allowed_slugs": list(DEFAULT_ALLOWED_SLUGS),
                "operation": "availability_check",
            },
            "rationale": f"Error during decision; failed safe to refuse: {exc}",
            "self_metric": {"confidence": 0.0},
        }


def _build_rationale(
    decision: str,
    refusal_reason: Optional[str],
    resolved_slug: str,
    tenant_allowed: bool,
    creds_configured: bool,
    has_creds_signal: bool,
    allowed: List[str],
    operation: str,
) -> str:
    """Human-readable why, derivable from state alone."""
    allow_str = ", ".join(allowed) if allowed else "(none)"
    slug_str = resolved_slug or "(none)"
    if decision == "allow":
        return (
            f"ALLOW {operation} for tenant '{slug_str}': slug is in the allow "
            f"set [{allow_str}] and VisualSoft credentials are configured."
        )
    if refusal_reason == "no_tenant":
        return (
            f"REFUSE {operation}: no tenant slug supplied — VisualSoft access "
            f"is tenant-scoped and cannot be granted without a tenant."
        )
    if refusal_reason == "tenant_not_allowed":
        return (
            f"REFUSE {operation}: tenant '{slug_str}' is not in the VisualSoft "
            f"allow set [{allow_str}]. Live commerce access is restricted to "
            f"prevent cross-tenant credential leakage."
        )
    if refusal_reason == "creds_missing":
        return (
            f"REFUSE {operation}: tenant '{slug_str}' is allowed, but VisualSoft "
            f"credentials are not configured, so the connector cannot be built."
        )
    return f"REFUSE {operation}: failed safe."


# ---------------------------------------------------------------------------
# Orchestrator entrypoint plumbing
# ---------------------------------------------------------------------------

def run_organ(input_data: Dict[str, Any]) -> Dict[str, Any]:
    """Run the organ on a ``{state, context}`` dict, returning the result dict."""
    if not isinstance(input_data, dict):
        input_data = {}
    return decide(input_data.get("state"), input_data.get("context"))


def main() -> None:
    """CLI entry point: read JSON from ORGAN_INPUT (path or literal) or stdin."""
    try:
        input_str = os.environ.get("ORGAN_INPUT")
        if input_str:
            if os.path.isfile(input_str):
                with open(input_str, "r") as fh:
                    input_str = fh.read()
        else:
            input_str = sys.stdin.read()

        input_data = json.loads(input_str)
        result = run_organ(input_data)

        json.dump(result, sys.stdout, indent=2)
        sys.stdout.write("\n")

    except json.JSONDecodeError as exc:
        json.dump(
            {
                "output": {
                    "decision": "refuse",
                    "available": False,
                    "proceed": False,
                    "tenant_allowed": False,
                    "refusal_reason": "error",
                    "resolved_slug": "",
                    "allowed_slugs": list(DEFAULT_ALLOWED_SLUGS),
                    "operation": "availability_check",
                },
                "rationale": f"Invalid JSON input: {exc}",
                "self_metric": {"confidence": 0.0},
            },
            sys.stdout,
            indent=2,
        )
        sys.stdout.write("\n")
        sys.exit(1)
    except Exception as exc:
        json.dump(
            {
                "output": {
                    "decision": "refuse",
                    "available": False,
                    "proceed": False,
                    "tenant_allowed": False,
                    "refusal_reason": "error",
                    "resolved_slug": "",
                    "allowed_slugs": list(DEFAULT_ALLOWED_SLUGS),
                    "operation": "availability_check",
                },
                "rationale": f"Error: {exc}",
                "self_metric": {"confidence": 0.0},
            },
            sys.stdout,
            indent=2,
        )
        sys.stdout.write("\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
