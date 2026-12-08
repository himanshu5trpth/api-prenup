<p align="center"><img src="assets/logo.png" width="220" alt="API Prenup logo"></p>

<h1 align="center">API Prenup</h1>

<p align="center"><i>Make promises your API can actually keep.</i></p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-287c65" alt="MIT License"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/version-0.1.0-4268b2" alt="Version 0.1.0"></a>
  <a href="#install"><img src="https://img.shields.io/badge/platforms-Claude%20%7C%20Antigravity%20%7C%20ChatGPT%20%2F%20Codex-0ea5a4" alt="Supported Platforms"></a>
  <a href="https://github.com/himanshu5trpth/api-prenup/actions/workflows/ci.yml"><img src="https://github.com/himanshu5trpth/api-prenup/actions/workflows/ci.yml/badge.svg" alt="CI Status"></a>
</p>

API Prenup (`/prenup`) diffs baseline and candidate OpenAPI 3.0/3.1 contracts (JSON, YAML, Git refs, or Python FastAPI/Flask ASTs), locates every affected Python and TypeScript/JavaScript client call site by `file:line`, generates backward-compatible additive repairs with v1 regression fixtures, and verifies local servers before a breaking API ships.

## Why it matters and who benefits

Teams rarely break callers out of malice. Someone adds a required `idempotency_key` field, drops `"GBP"` from a currency enum, or renames `receipt_url` to `invoice_link` without checking who consumes the endpoint. By the time CI or production notices, mobile apps, billing jobs, and partner webhooks are failing with HTTP 422 or missing response keys.

- **Backend engineers** diff OpenAPI files or `--git-base` branches in CI, catch breaking changes before merge, and generate additive compatibility shims with `prenup fix`.
- **Frontend and SDK maintainers** trace `requests`, `httpx`, `urllib`, `fetch`, and `axios` call sites down to exact `file:line` locations, separating `CONFIRMED_STATIC` calls from `SUSPECTED_DYNAMIC` template URLs.
- **QA engineers and students** inspect route matrices, client receipts, and local server verification runs inside a single-file offline dark-mode HTML **Contract Settlement Ledger** using Python 3.10+ with zero third-party dependencies.

## How it works

![Quick overview of the API Prenup workflow](assets/overview.png)

## See it run

![API Prenup terminal and Contract Settlement Ledger walkthrough](assets/demo.gif)

[Read the full recorded command transcript](assets/demo-transcript.txt)

## Platform packages

| Platform | Skill location | Invocation |
| --- | --- | --- |
| Claude | `skills/prenup/SKILL.md` with `.claude-plugin/plugin.json` | `/api-prenup:prenup` where plugin skills are supported |
| Antigravity | `skills/prenup/SKILL.md` with `plugin.json` | `/prenup` where skill slash commands are supported |
| ChatGPT / Codex | `skills/api-prenup/SKILL.md` with `plugin.json` | Mention `API Prenup` or `$prenup` with the target spec or command |
| GitHub / CLI | `api-prenup/SKILL.md` with runtime, launchers, and tests | Run `prenup --help` locally or load the skill in a compatible host |

All engine modules, reference rules, the bundled `examples/broken-v2-checkout/` suite, and logo assets ship inside this repository. The core runtime requires Python 3.10 or newer and zero third-party packages, with optional `PyYAML` and `oasdiff` detection in `prenup doctor`.

## Install

### Terminal CLI

```shell
git clone https://github.com/himanshu5trpth/api-prenup.git
cd api-prenup
python -m pip install .
prenup --help
```

### Claude

Install as a Claude Code plugin from GitHub:

```text
/plugin marketplace add himanshu5trpth/api-prenup
/plugin install api-prenup@api-prenup-marketplace
/api-prenup:prenup
```

Or copy the portable skill into a local workspace (uses `/prenup`):

```shell
python api-prenup/scripts/prenup.py install-host claude --workspace /path/to/your/project
```

### Antigravity

Clone directly as a plugin or install the portable skill into a project workspace (uses `/prenup`):

```shell
# Windows PowerShell plugin install
git clone https://github.com/himanshu5trpth/api-prenup.git "$HOME\.gemini\config\plugins\api-prenup"

# macOS / Linux plugin install
git clone https://github.com/himanshu5trpth/api-prenup.git ~/.gemini/config/plugins/api-prenup

# Or copy portable skill into a project workspace
python api-prenup/scripts/prenup.py install-host antigravity --workspace /path/to/your/project
```

### ChatGPT / Codex

Install the portable skill into a Codex workspace (uses `$prenup`):

```shell
python api-prenup/scripts/prenup.py install-host codex --workspace /path/to/your/project
```

For environments that load plugin manifests directly, point to the repository root (`plugin.json`).

### Direct ZIP download

[Download the source ZIP](https://github.com/himanshu5trpth/api-prenup/archive/refs/heads/main.zip), extract it, and run `python api-prenup/scripts/prenup.py --help` or call `prenup.cmd` (Windows) and `sh ./prenup` (macOS or Linux).

## Quick start

Run the bundled checkout demo first, then audit your own OpenAPI specs and client code:

```shell
prenup --version
prenup doctor
prenup demo --verbose
prenup demo --format html --output settlement-ledger.html
prenup diff --old openapi_v1.json --new openapi_v2.yaml --clients ./clients --fail-on-breaking
prenup diff --git-base origin/main --new openapi.yaml --fail-on-breaking
prenup fix --old openapi_v1.json --new openapi_v2.json --spec-out openapi_v2_repaired.json --fixtures-out v1_fixtures.json
prenup verify --old openapi_v1.json --server http://127.0.0.1:8080
```

## Detailed workflow

![Full component architecture showing spec and AST loaders, git safety gate, contract diff engine, client impact scanner, additive reconciler, local server verifier, and HTML Contract Settlement Ledger](assets/architecture.png)

1. **Spec loading, `$ref` resolution, and AST inspection (`spec_loader.py`)**: Loads OpenAPI 3.0/3.1 JSON and YAML using a built-in pure-Python YAML subset parser (or `PyYAML` when installed) and resolves local `#/components/...` pointers with cycle protection. Passing `--git-base REF` loads the baseline via `git show` and rejects ambiguous or malformed refs fail-closed. Passing a `.py` FastAPI or Flask file extracts routes and Pydantic models via `ast` without executing untrusted code.
2. **Contract diff engine (`contract_diff.py`)**: Compares baseline and candidate paths, HTTP methods, path/query/header parameters, request bodies, enums, constraints, response fields, and status codes. Findings classify into `CONFIRMED_BREAKING`, `CONDITIONALLY_BREAKING`, `ADDITIVE_SAFE`, and `SUSPECTED_DYNAMIC`, with optional `oasdiff` CLI cross-checks when installed.
3. **Client call-site scanner (`client_impact.py`)**: Scans Python (`requests`, `httpx`, `urllib`) via AST and TypeScript/JavaScript (`fetch`, `axios`) to attach exact `file:line` receipts to changed endpoints. Literal and parameter-matched paths report as `CONFIRMED_STATIC`, while interpolated or variable endpoints report as `SUSPECTED_DYNAMIC`.
4. **Additive reconciler and server verifier (`reconciler.py`)**: `prenup fix` generates backward-compatible patches (optional defaults for new request fields, deprecated parameter aliases, restored v1 routes/statuses, and response backfill markers) alongside deterministic v1 regression fixtures, honoring `--dry-run`. `prenup verify` runs those fixtures against a local `--server` or `--cmd` process and checks HTTP status codes plus v1 JSON response schemas.
5. **Contract Settlement Ledger (`reporters.py`)**: Exports terminal summaries (`--verbose`, `--quiet`), machine JSON, PR-ready Markdown receipts, and an offline dark-mode HTML **Contract Settlement Ledger** featuring interactive severity/category filters, a route diff matrix, client call-site receipts, and a copyable CI workflow snippet.

## Status taxonomy

| Status | Meaning |
| --- | --- |
| `PASS` | Zero `CONFIRMED_BREAKING` changes, zero impacted static clients, and all executed fixture verifications passed |
| `FAIL` | At least one `CONFIRMED_BREAKING` change, static broken client, or failed regression fixture |
| `WARNING` | `CONDITIONALLY_BREAKING` schema tightening or `SUSPECTED_DYNAMIC` client call site requires review |
| `NOT_RUN` | Stage was not requested (such as `fixture_verify` during `diff`) |
| `UNKNOWN` | Spec unreadable, invalid JSON/YAML, unresolved `$ref`, or ambiguous `--git-base` baseline |

## Commands and options

| Command | Purpose |
| --- | --- |
| `prenup scan [TARGET]` | Inspect an OpenAPI spec or Python FastAPI/Flask file, with optional diff and client scan |
| `prenup diff` | Compare `--old` (or `--git-base REF`) against `--new` for breaking and additive changes |
| `prenup impact` | Map changed routes and fields to Python and TS/JS client call sites |
| `prenup fix` | Generate backward-compatible additive repairs and v1 regression fixtures |
| `prenup verify` | Run old-client regression fixtures against a local or ephemeral server |
| `prenup report` | Render the full Contract Settlement Ledger in terminal, JSON, Markdown, or HTML |
| `prenup demo` | Run the bundled `broken-v2-checkout` walkthrough (detect breakage, fix, and verify) |
| `prenup install-host HOST` | Install portable `/prenup` skill into `claude`, `antigravity`, `codex`, or `cursor` |
| `prenup doctor` | Verify Python runtime, built-in YAML parser, optional `PyYAML`/`oasdiff`, `git`, and demo suite |

Supported flags: `--old`, `--new`, `--git-base`, `--clients`, `--fail-on-breaking`, `--config`, `--output`, `--format {terminal,json,markdown,html}`, `--verbose`, `--quiet`, `--dry-run`, `--help`, and `--version`.

## Testing

Run the standard-library test suite from the repository root:

```shell
python -m unittest discover -s tests -v
```

## License

MIT. Copyright (c) 2026 Himanshu Tripathi.
