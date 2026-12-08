# API Prenup Compatibility Rules and Status Taxonomy

## 1. Five-State Report Taxonomy

| Status | Meaning |
| --- | --- |
| `PASS` | Zero confirmed breaking changes, zero impacted static clients, and all executed fixture verifications passed |
| `FAIL` | At least one `CONFIRMED_BREAKING` contract change, static broken client, or failed regression fixture |
| `WARNING` | `CONDITIONALLY_BREAKING` schema tightening or `SUSPECTED_DYNAMIC` client call site requires manual review |
| `NOT_RUN` | Stage was not requested (for example `fixture_verify` during `diff`) |
| `UNKNOWN` | Spec unreadable, malformed JSON/YAML, unresolved `$ref`, or ambiguous `--git-base` baseline |

## 2. Finding Categories

- `CONFIRMED_BREAKING`: Old callers are guaranteed to fail (`404`, `405`, `400/422`, or missing response keys).
- `CONDITIONALLY_BREAKING`: Callers fail depending on edge payloads, client strictness, or missing defaults (format tightening, bounds tightened, response enum expanded, response field made nullable/optional).
- `ADDITIVE_SAFE`: Backward-compatible addition (new route/method, new optional request field/parameter, new response field).
- `SUSPECTED_DYNAMIC`: Client call site uses dynamic URL interpolation or variable endpoints and must be verified manually.

## 3. Contract Diff Matrix

| Change | Direction | Category | Default Repair Shim |
| --- | --- | --- | --- |
| Route or HTTP method removed | Endpoint | `CONFIRMED_BREAKING` | Restore deprecated route/method alias (`deprecated: true`) |
| Path/query/header parameter removed | Request | `CONFIRMED_BREAKING` | Restore removed parameter as `required: false, deprecated: true` |
| Optional parameter became required | Request | `CONFIRMED_BREAKING` | Set `required: false` with schema `default` |
| Required request field added (no default) | Request | `CONFIRMED_BREAKING` | Remove from `required` and inject schema `default` |
| Request enum values removed | Request | `CONFIRMED_BREAKING` | Re-add legacy enum values with server mapping note |
| Request `nullable: true` removed | Request | `CONFIRMED_BREAKING` | Restore `nullable: true` |
| Request type changed incompatibly | Request | `CONFIRMED_BREAKING` | Widen via `oneOf: [new_type, old_type]` |
| Response 2xx status code removed | Response | `CONFIRMED_BREAKING` | Restore v1 status code alongside new status |
| Response field removed | Response | `CONFIRMED_BREAKING` | Restore field as `deprecated: true` and backfill for v1 |
| Response enum values added | Response | `CONDITIONALLY_BREAKING` | Gate new enum values behind version header |
| Optional request field or new route added | Either | `ADDITIVE_SAFE` | None required |

## 4. Git Baseline Fail-Closed Policy

`--git-base REF` passes `--verify --end-of-options <REF>^{commit}` to Git and checks `git show-ref` for multiple matching commit SHAs. Range syntax (`A..B`), wildcards (`*`), flag-like strings (`-...`), missing commits, and missing paths at the baseline commit fail closed with exit code `2` and status `UNKNOWN`.
