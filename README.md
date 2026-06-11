# organ-visualsoft-service

A **pure decider** organ extracted from discovery-engine
`app/services/visualsoft_service.py`. It answers one question:

> Given a tenant slug, whether VisualSoft credentials are configured, and the
> allow-list config — **should VisualSoft (VS3 commerce) access be granted to
> this tenant, and should the requested operation proceed?**

It reads `{state, context}` JSON on stdin (or the file named by `ORGAN_INPUT`)
and writes `{output, rationale, self_metric}` on stdout, per the orchestrator
[`CONTRACT.md`](https://github.com/Data-Flow-Advisory/orchestrator).

## Why this is a gate

Live VisualSoft access uses **global env-var credentials**. Without a tenant
allow-list, any tenant's discovery interview could read another tenant's
commerce data — the cross-tenant leak class the platform guards against. The
service therefore grants access only to an allow-listed set of slugs (default
`{"gliderol"}`, overridable via `VISUALSOFT_ALLOWED_TENANT_SLUGS`) **and** only
when the connector's credentials are actually configured.

This organ is the judgement sliced out of that service. The original
`is_available_for_tenant` / `get_connector` / `lookup_*` functions braid the
judgement together with side effects — resolving a `Tenant` row, building a SOAP
connector, calling the WSDL. Those side effects are **excluded**. The organ is
*handed* the facts (`tenant_slug`, the caller-probed `creds_configured` boolean,
and the allow-list) and computes the gate. It performs no DB lookup, builds no
connector, makes no network call, and never raises.

## Contract

### Input

```json
{
  "state": {
    "tenant_slug": "gliderol",
    "creds_configured": true,
    "operation": "lookup_order",
    "allowed_slugs": ["gliderol"]
  },
  "context": {
    "allowed_slugs_raw": "gliderol,acme",
    "default_allowed_slugs": ["gliderol"]
  }
}
```

| Field | Where | Meaning |
|-------|-------|---------|
| `tenant_slug` | state | The tenant requesting access (string, normalised to lowercase). |
| `creds_configured` | state | Caller-probed result of `VisualSoftConnector().is_configured()`. |
| `operation` | state | Which surface is being gated: `availability_check` (default), `lookup_order`, `lookup_customer`, `list_products`, `live_summary`. |
| `allowed_slugs` | state | Explicit allow set (highest priority). |
| `allowed_slugs_raw` | context | Raw `VISUALSOFT_ALLOWED_TENANT_SLUGS` env string, parsed here. |
| `default_allowed_slugs` | context | Overrides the in-code `{"gliderol"}` default. |

**Allow-list resolution priority:** `state.allowed_slugs` →
`context.allowed_slugs_raw` (or `state.allowed_slugs_raw`) →
`context.default_allowed_slugs` → in-code default `["gliderol"]`. The set is
never empty — the default backstops every empty case, so the gate never
silently opens.

### Output

```json
{
  "output": {
    "decision": "allow",
    "available": true,
    "proceed": true,
    "tenant_allowed": true,
    "refusal_reason": null,
    "resolved_slug": "gliderol",
    "allowed_slugs": ["gliderol"],
    "operation": "lookup_order"
  },
  "rationale": "ALLOW lookup_order for tenant 'gliderol': ...",
  "self_metric": { "confidence": 0.95, "tenant_allowed": true, "available": true, "allowed_slug_count": 1, "has_slug": true, "has_creds_signal": true }
}
```

`refusal_reason` is one of `null`, `no_tenant`, `tenant_not_allowed`,
`creds_missing` (or `error` if the decider fails safe). `proceed` tracks
`available` for every operation — the lookup surface only runs when the
connector would be built.

### Fail-safe

On empty / malformed / `None` state the verdict is **refuse** (never a
confident-wrong "yes"), at low confidence. Exit code is `0` for any decision —
a "no" verdict is a *successful* decision; non-zero only on unparseable input.

## Run it

```bash
echo '{"state":{"tenant_slug":"gliderol","creds_configured":true}}' | python3 organ.py

# or from a file
ORGAN_INPUT=samples/gliderol_allowed.json python3 organ.py
```

## Test

```bash
python -m pytest -q       # unit + CLI/subprocess contract tests
python3 check_contract.py  # contract shape on every sample + empty state
```

CI (`.github/workflows/conformance.yml`) runs both on every push/PR.

## Provenance

Extracted from `discovery-engine/app/services/visualsoft_service.py`
(item 12337, 2026-05-30). Stdlib-only; no third-party dependencies.
