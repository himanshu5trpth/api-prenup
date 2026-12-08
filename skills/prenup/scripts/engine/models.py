"""Domain models and 5-state status taxonomy for API Prenup."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

PROJECT_NAME = "API Prenup"
ALIAS = "prenup"
VERSION = "0.1.0"
TAGLINE = "Make promises your API can actually keep."

STATUS_VALUES = ("PASS", "FAIL", "WARNING", "NOT_RUN", "UNKNOWN")

FINDING_CATEGORIES = (
    "CONFIRMED_BREAKING",
    "CONDITIONALLY_BREAKING",
    "ADDITIVE_SAFE",
    "SUSPECTED_DYNAMIC",
)

CLIENT_CONFIDENCE = ("CONFIRMED_STATIC", "SUSPECTED_DYNAMIC")

PRENUP_QUIPS: dict[str, str] = {
    "PASS": "Your API kept its vows. Nobody has to call the divorce lawyer today.",
    "FAIL": "Breach of contract! You quietly rewrote the terms and left your clients outside with packed boxes.",
    "WARNING": "Technically legal, deeply suspicious. Read the fine print before you push to production.",
    "NOT_RUN": "You walked into court without filing the paperwork. Run a diff or verify check first.",
    "UNKNOWN": "This spec reads like invisible ink on a napkin. Cannot verify what was actually promised.",
}

DEFAULT_CI_WORKFLOW_YAML = """name: API Prenup Contract Gate
on:
  pull_request:
    paths:
      - "openapi*.json"
      - "openapi*.yaml"
      - "openapi*.yml"
      - "clients/**"
jobs:
  prenup:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - name: Audit OpenAPI changes and client impact
        run: |
          python api-prenup/scripts/prenup.py diff \\
            --git-base origin/main \\
            --new openapi.yaml \\
            --clients ./clients \\
            --fail-on-breaking \\
            --format markdown \\
            --output prenup-receipt.md
"""


@dataclass
class BreakageFinding:
    """Single contract difference between baseline and candidate OpenAPI specs."""

    finding_id: str
    rule: str
    category: str  # CONFIRMED_BREAKING | CONDITIONALLY_BREAKING | ADDITIVE_SAFE | SUSPECTED_DYNAMIC
    severity: str  # high | medium | low | info
    method: str
    path: str
    location: str
    summary: str
    detail: str
    old_value: Any = None
    new_value: Any = None
    mitigation: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ClientImpact:
    """Client call site affected by an API route or schema change."""

    file: str
    line: int
    language: str
    client_kind: str
    method: str
    raw_url: str
    matched_route: str
    confidence: str  # CONFIRMED_STATIC | SUSPECTED_DYNAMIC
    snippet: str
    affected_fields: list[str] = field(default_factory=list)
    finding_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RepairSuggestion:
    """Backward-compatible additive repair proposed by the reconciler."""

    repair_id: str
    kind: str
    method: str
    path: str
    description: str
    patch_summary: str
    finding_id: str = ""
    spec_patch: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class VerificationResult:
    """Outcome of running an old-client regression fixture against a live/ephemeral server."""

    fixture_id: str
    method: str
    path: str
    expected_status: int
    actual_status: int | None
    passed: bool
    detail: str
    response_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PrenupReport:
    """Top-level structured report emitted across terminal, JSON, Markdown, and HTML outputs."""

    command: str
    old_source: str
    new_source: str
    clients_dir: str = ""
    status: str = "PASS"
    verdict: str = "Contract Vows Intact"
    quip: str = PRENUP_QUIPS["PASS"]
    checks: dict[str, str] = field(default_factory=dict)
    findings: list[BreakageFinding] = field(default_factory=list)
    client_impacts: list[ClientImpact] = field(default_factory=list)
    repairs: list[RepairSuggestion] = field(default_factory=list)
    verifications: list[VerificationResult] = field(default_factory=list)
    repaired_spec: dict[str, Any] | None = None
    fixtures: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    ci_workflow_yaml: str = DEFAULT_CI_WORKFLOW_YAML
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        breaking = [f for f in self.findings if f.category == "CONFIRMED_BREAKING"]
        conditional = [f for f in self.findings if f.category == "CONDITIONALLY_BREAKING"]
        additive = [f for f in self.findings if f.category == "ADDITIVE_SAFE"]
        static_impacts = [c for c in self.client_impacts if c.confidence == "CONFIRMED_STATIC"]
        dynamic_impacts = [c for c in self.client_impacts if c.confidence == "SUSPECTED_DYNAMIC"]
        return {
            "tool": PROJECT_NAME,
            "alias": ALIAS,
            "version": VERSION,
            "tagline": TAGLINE,
            "command": self.command,
            "old_source": self.old_source,
            "new_source": self.new_source,
            "clients_dir": self.clients_dir,
            "status": self.status,
            "verdict": self.verdict,
            "quip": self.quip,
            "summary": {
                "total_findings": len(self.findings),
                "confirmed_breaking": len(breaking),
                "conditionally_breaking": len(conditional),
                "additive_safe": len(additive),
                "client_impacts": len(self.client_impacts),
                "confirmed_static_clients": len(static_impacts),
                "suspected_dynamic_clients": len(dynamic_impacts),
                "repairs_generated": len(self.repairs),
                "verifications_run": len(self.verifications),
                "verifications_passed": sum(1 for v in self.verifications if v.passed),
            },
            "checks": dict(self.checks),
            "findings": [f.to_dict() for f in self.findings],
            "client_impacts": [c.to_dict() for c in self.client_impacts],
            "repairs": [r.to_dict() for r in self.repairs],
            "verifications": [v.to_dict() for v in self.verifications],
            "fixtures": list(self.fixtures),
            "notes": list(self.notes),
            "ci_workflow_yaml": self.ci_workflow_yaml,
            "metadata": dict(self.metadata),
        }
