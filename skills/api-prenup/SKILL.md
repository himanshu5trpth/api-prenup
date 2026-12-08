---
name: prenup
description: "Catch breaking OpenAPI 3.0/3.1 contract changes before deploy, map impacted Python and TypeScript/JavaScript client call sites, generate backward-compatible additive repairs, and verify old-client regression fixtures against local servers. Use when comparing API versions, auditing FastAPI/Flask routes, checking client impact, generating compatibility shims, or running /prenup."
---

# API Prenup (`/prenup`)

*Make promises your API can actually keep.*

API Prenup (`prenup`) acts like a cynical divorce lawyer for your OpenAPI contracts. It diffs baseline and candidate OpenAPI 3.0/3.1 specs (JSON, YAML, `--git-base REF`, or safe Python FastAPI/Flask AST inspection), maps every breaking change to exact `file:line` call sites in Python and TypeScript/JavaScript clients, synthesizes backward-compatible additive repairs plus v1 regression fixtures, and verifies servers locally before you break production.

## Short Command and Host Syntax

- **Terminal CLI**: `prenup --help` (or `python <skill-dir>/scripts/prenup.py --help`)
- **Antigravity**: `/prenup`
- **Claude**: `/api-prenup:prenup`
- **ChatGPT / Codex**: Mention `API Prenup` or `$prenup` with the target spec or command

## Four-Stage Contract Settlement Workflow

### 1. Diff Specs and Inspect ASTs (`diff`, `scan`)
Compare an older baseline (`--old` or `--git-base REF`) against a candidate spec (`--new`), or inspect a Python FastAPI/Flask file via `ast` without executing untrusted code:

```shell
python <skill-dir>/scripts/prenup.py diff \
  --old openapi_v1.json \
  --new openapi_v2.yaml \
  --clients ./clients \
  --fail-on-breaking
```

Use `--git-base origin/main` to load the baseline directly via `git show`; ambiguous or invalid Git refs fail closed. See `references/compatibility-rules.md` for the full breaking vs additive classification matrix.

### 2. Map Client Call-Site Impact (`impact`)
Scan Python (`requests`, `httpx`, `urllib`) and TypeScript/JavaScript (`fetch`, `axios`) client code to separate `CONFIRMED_STATIC` calls from `SUSPECTED_DYNAMIC` template URLs:

```shell
python <skill-dir>/scripts/prenup.py impact \
  --old openapi_v1.json \
  --new openapi_v2.json \
  --clients ./clients
```

### 3. Generate Backward-Compatible Repairs (`fix`)
Preview (`--dry-run`) or write an additive, backward-compatible repaired spec plus deterministic v1 regression fixtures:

```shell
python <skill-dir>/scripts/prenup.py fix \
  --old openapi_v1.json \
  --new openapi_v2.json \
  --spec-out openapi_v2_repaired.json \
  --fixtures-out v1_fixtures.json
```

### 4. Verify Old Clients and Export the Ledger (`verify`, `report`, `demo`)
Replay old-client fixtures against a running or ephemeral server and export an interactive offline dark-mode HTML **Contract Settlement Ledger**:

```shell
python <skill-dir>/scripts/prenup.py verify --old openapi_v1.json --server http://127.0.0.1:8080
python <skill-dir>/scripts/prenup.py report --old openapi_v1.json --new openapi_v2.json --clients ./clients --format html --output ledger.html
python <skill-dir>/scripts/prenup.py demo --verbose
```

Consult `references/worked-example.md` for worked inputs/outputs and `assets/prenup.config.example.json` for reusable CLI defaults.
