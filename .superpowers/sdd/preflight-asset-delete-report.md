# Preflight Asset Delete Fix Report

Date: 2026-07-28
Branch: `codex-caddy-support`

## Scope

- `center/backend/app/services/assets.py`
- `tests/test_center_credentials_bindings.py` (inspection and focused verification only; no test edit required)

## Requirement Summary

The preflight rule requires asset deletion to be rejected with HTTP 409 and detail `资产存在关联记录，无法删除` whenever any credential binding exists. Rejection must happen before any database mutation, while preserving the existing rejection audit behavior. Credential-binding delete endpoints must remain unchanged.

## Root Cause

`AssetRepository.delete()` called:

- `asset_has_references(self.session, asset_id, include_credential_bindings=False)`

That bypassed both credential-binding reference checks in `asset_has_references(...)`, so deletion continued into the mutation path:

1. load bindings,
2. delete every binding,
3. null out `asset.credential_id`,
4. delete the asset,
5. commit.

This is why the focused test observed `204 No Content` instead of the required `409 Conflict`.

## TDD Evidence

### RED

Command:

```bash
/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_center_credentials_bindings.py
```

Observed failure:

- `test_asset_delete_is_rejected_when_any_credential_binding_exists`
- expected `409`
- actual `204`

### GREEN

Command:

```bash
/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_center_credentials_bindings.py
```

Result:

- `19 passed`
- exit code `0`

## Production Change

Applied the smallest behavior change in `center/backend/app/services/assets.py`:

1. Removed the explicit opt-out and let `asset_has_references(...)` include credential bindings during asset deletion.
2. Added an explicit `credential_binding` message mapping so the rejection detail matches the existing focused test expectation exactly: `资产存在关联记录，无法删除`.

No credential-binding endpoint behavior was changed.

## Audit Behavior

The rejection path still goes through:

- `_reject("asset_delete_rejected", {"asset_id": asset_id, "reason": reference}, 409, ...)`

So the existing rejection audit event remains intact. Because rejection now happens before the binding deletion loop, no asset or binding mutation occurs before the `409`.

## Self-Review

- Diff is intentionally narrow and limited to `center/backend/app/services/assets.py`.
- No unrelated refactor was introduced.
- The fix enforces the product rule before any delete-side mutation begins.

## Follow-up Alignment

Follow-up requirement clarified the product decision: assets with any account or credential binding must not be deleted automatically; users must unbind first.

To align the stale legacy expectation with that rule, I updated `tests/test_asset_management.py`:

- renamed the legacy test to reflect rejection behavior,
- changed the expected delete response from `204` to `409`,
- asserted response detail `资产存在关联记录，无法删除`,
- asserted the asset still exists,
- asserted the binding still exists,
- asserted the credential still exists,
- asserted `asset_delete_rejected` is audited,
- asserted no binding-removal audit event is emitted.

Follow-up verification command:

```bash
/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_center_credentials_bindings.py tests/test_asset_management.py
```

Follow-up result:

- `25 passed`
- exit code `0`

## Historical Note

I ran one adjacent legacy-behavior test during self-review:

```bash
/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_asset_management.py -k "asset_delete_unbinds_credentials_without_deleting_the_credential"
```

It now fails because that older test still expects deleting an asset with a legacy/default credential relationship to return `204`, while the new product rule blocks deletion with `409` when any credential binding exists.

This neighboring expectation originally sat outside the first bounded change. The follow-up work above now brings that legacy test into line with the confirmed product rule.
