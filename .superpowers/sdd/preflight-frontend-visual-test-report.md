# Preflight Frontend Visual Test Report

Date: 2026-07-28
Scope: bounded SmartOps preflight test-contract correction

## Brief compliance

- Read and followed `.superpowers/sdd/preflight-frontend-visual-test-brief.md`.
- Did not modify production frontend files.
- Kept the change limited to `tests/test_repository_artifacts.py`.
- Preserved `test_frontend_entrypoints_delegate_feature_pages_to_modules` unchanged, including its `< 1500` assertion.

## Root cause

`test_center_ui_visual_baseline_is_product_grade` was reading only `center/frontend/src/main.tsx` and asserting visible overview copy that now lives in the extracted overview module. The accepted modularization moved the hero copy and related implementation into `center/frontend/src/overview/OverviewSummary.tsx`, so the test encoded a stale file-placement assumption rather than the actual rendered product contract.

## Minimal correction applied

Updated `test_center_ui_visual_baseline_is_product_grade` to:

- read the combined center frontend TSX source with `_frontend_tsx_source("center/frontend")`, so the assertion follows the composed overview implementation rather than a single file boundary
- assert `CommandHero` instead of the removed `renderCommandHero` symbol, preserving the visual-baseline intent without pinning the old implementation detail

No visual assertions were deleted. Styling-hook assertions remained intact.

## RED / GREEN verification

### RED

Command:

```bash
/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_repository_artifacts.py -k 'center_ui_visual_baseline_is_product_grade or frontend_entrypoints_delegate_feature_pages_to_modules'
```

Result:

- failed as expected
- `test_center_ui_visual_baseline_is_product_grade` failed on `assert '运维指挥台' in source`
- `test_frontend_entrypoints_delegate_feature_pages_to_modules` still passed

### GREEN

Command:

```bash
/tmp/smartops-test-venv/bin/python -m pytest -q tests/test_repository_artifacts.py -k 'center_ui_visual_baseline_is_product_grade or frontend_entrypoints_delegate_feature_pages_to_modules'
```

Result:

- passed
- output: `.. [100%]`

## Full-suite verification

Command:

```bash
/tmp/smartops-test-venv/bin/python -m pytest -q
```

Result:

- passed
- only existing deprecation warnings were emitted from FastAPI/Starlette test dependencies
- no new failures introduced by this change

## Self-review

- The change corrects the stale ownership assumption while keeping the product-grade visual copy contract alive.
- The test still verifies visible center overview copy and styling hooks.
- The module-boundary contract remains covered separately by `test_frontend_entrypoints_delegate_feature_pages_to_modules`.
- The update is minimal and does not broaden assertions beyond the accepted frontend composition model.

## Files changed

- `tests/test_repository_artifacts.py`

## Commit intent

Use a test-only commit describing the center visual baseline contract correction after overview modularization.
