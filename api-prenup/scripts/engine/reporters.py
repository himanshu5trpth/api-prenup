"""5-state status scoring and Terminal, JSON, Markdown, and offline HTML Contract Settlement Ledger reporters."""

from __future__ import annotations

import html
import json
from typing import Any

from .models import (
    ALIAS,
    PRENUP_QUIPS,
    PROJECT_NAME,
    TAGLINE,
    VERSION,
    BreakageFinding,
    ClientImpact,
    PrenupReport,
    RepairSuggestion,
    VerificationResult,
)


def compute_summary_status(
    *,
    findings: list[BreakageFinding],
    client_impacts: list[ClientImpact],
    repairs: list[RepairSuggestion],
    verifications: list[VerificationResult],
    diff_ran: bool = True,
    impact_ran: bool = False,
    repair_ran: bool = False,
    verify_ran: bool = False,
    spec_unknown: bool = False,
) -> tuple[str, dict[str, str], str]:
    """Compute overall 5-state status (PASS/FAIL/WARNING/NOT_RUN/UNKNOWN) and per-check breakdown."""
    if spec_unknown:
        checks = {
            "contract_diff": "UNKNOWN",
            "client_impact": "NOT_RUN",
            "reconciler_patch": "NOT_RUN",
            "fixture_verify": "NOT_RUN",
        }
        return "UNKNOWN", checks, "Contract State Unverified"

    checks: dict[str, str] = {}

    if not diff_ran:
        checks["contract_diff"] = "NOT_RUN"
    else:
        has_confirmed = any(f.category == "CONFIRMED_BREAKING" for f in findings)
        has_cond = any(f.category in ("CONDITIONALLY_BREAKING", "SUSPECTED_DYNAMIC") for f in findings)
        if has_confirmed:
            checks["contract_diff"] = "FAIL"
        elif has_cond:
            checks["contract_diff"] = "WARNING"
        else:
            checks["contract_diff"] = "PASS"

    if not impact_ran:
        checks["client_impact"] = "NOT_RUN"
    else:
        breaking_ids = {f.finding_id for f in findings if f.category == "CONFIRMED_BREAKING"}
        static_broken = any(
            c.confidence == "CONFIRMED_STATIC" and (set(c.finding_ids) & breaking_ids)
            for c in client_impacts
        )
        has_dynamic_or_cond = any(
            c.confidence == "SUSPECTED_DYNAMIC" or bool(c.finding_ids)
            for c in client_impacts
        )
        if static_broken:
            checks["client_impact"] = "FAIL"
        elif has_dynamic_or_cond:
            checks["client_impact"] = "WARNING"
        else:
            checks["client_impact"] = "PASS"

    if repair_ran:
        checks["reconciler_patch"] = "PASS"
    else:
        checks["reconciler_patch"] = "NOT_RUN"

    if not verify_ran or not verifications:
        checks["fixture_verify"] = "NOT_RUN"
    elif all(v.passed for v in verifications):
        checks["fixture_verify"] = "PASS"
    else:
        checks["fixture_verify"] = "FAIL"

    vals = set(checks.values())
    if "FAIL" in vals:
        overall = "FAIL"
    elif "UNKNOWN" in vals:
        overall = "UNKNOWN"
    elif "WARNING" in vals:
        overall = "WARNING"
    elif all(v == "NOT_RUN" for v in vals):
        overall = "NOT_RUN"
    else:
        overall = "PASS"

    verdicts = {
        "PASS": "Contract Vows Intact",
        "FAIL": "Breach of Contract Detected",
        "WARNING": "Suspicious Fine Print — Review Required",
        "NOT_RUN": "Contract Audit Not Executed",
        "UNKNOWN": "Contract State Unverified",
    }
    return overall, checks, verdicts[overall]


def render_terminal(report: PrenupReport, *, verbose: bool = False, quiet: bool = False) -> str:
    summary = report.to_dict()["summary"]
    if quiet:
        return (
            f"[{report.status}] {report.command} | breaking={summary['confirmed_breaking']} "
            f"conditional={summary['conditionally_breaking']} additive={summary['additive_safe']} "
            f"clients={summary['client_impacts']} verified={summary['verifications_passed']}/{summary['verifications_run']}\n"
        )

    lines = [
        f"=== {PROJECT_NAME} ({ALIAS}) v{VERSION} :: {report.command.upper()} ===",
        f"Tagline  : {TAGLINE}",
        f"Status   : [{report.status}] {report.verdict}",
        f"Counsel  : \"{report.quip}\"",
        f"Baseline : {report.old_source or '(none)'}",
        f"Candidate: {report.new_source or '(none)'}",
    ]
    if report.clients_dir:
        lines.append(f"Clients  : {report.clients_dir}")

    lines.append(
        "Counts   : "
        f"breaking={summary['confirmed_breaking']} | "
        f"conditional={summary['conditionally_breaking']} | "
        f"additive={summary['additive_safe']} | "
        f"static_clients={summary['confirmed_static_clients']} | "
        f"dynamic_clients={summary['suspected_dynamic_clients']} | "
        f"repairs={summary['repairs_generated']} | "
        f"verified={summary['verifications_passed']}/{summary['verifications_run']}"
    )

    if report.checks:
        checks_s = ", ".join(f"{k}={v}" for k, v in report.checks.items())
        lines.append(f"Checks   : {checks_s}")

    if report.findings:
        lines.append("\nContract Findings:")
        for f in report.findings:
            lines.append(
                f"  - [{f.category} / {f.severity.upper()}] {f.finding_id} {f.method} {f.path} ({f.location}): {f.summary}"
            )
            if verbose:
                lines.append(f"      Detail: {f.detail}")
                if f.mitigation:
                    lines.append(f"      Prenup Fix: {f.mitigation}")

    if report.client_impacts:
        lines.append("\nClient Call-Site Receipts:")
        for c in report.client_impacts:
            fids = ", ".join(c.finding_ids) if c.finding_ids else "none"
            lines.append(
                f"  - [{c.confidence}] {c.file}:{c.line} ({c.language}/{c.client_kind}) -> {c.matched_route} | findings={fids}"
            )
            if verbose and c.snippet:
                lines.append(f"      Code: {c.snippet}")

    if report.repairs:
        lines.append("\nProposed Backward-Compatible Repairs:")
        for r in report.repairs:
            lines.append(f"  - {r.repair_id} [{r.kind}] {r.method} {r.path}: {r.patch_summary}")

    if report.verifications:
        lines.append("\nOld-Client Fixture Verifications:")
        for v in report.verifications:
            badge = "PASS" if v.passed else "FAIL"
            lines.append(f"  - [{badge}] {v.fixture_id} {v.method} {v.path}: {v.detail}")

    if report.notes:
        lines.append("\nNotes:")
        for n in report.notes:
            lines.append(f"  * {n}")

    return "\n".join(lines) + "\n"


def render_json(report: PrenupReport) -> str:
    return json.dumps(report.to_dict(), indent=2) + "\n"


def render_markdown(report: PrenupReport) -> str:
    d = report.to_dict()
    s = d["summary"]
    lines = [
        f"# {PROJECT_NAME} ({ALIAS}) — Contract Settlement Receipt",
        "",
        f"> *{report.quip}*",
        "",
        f"- **Status**: `{report.status}` ({report.verdict})",
        f"- **Command**: `{report.command}`",
        f"- **Baseline**: `{report.old_source or 'n/a'}`",
        f"- **Candidate**: `{report.new_source or 'n/a'}`",
    ]
    if report.clients_dir:
        lines.append(f"- **Clients scanned**: `{report.clients_dir}`")
    lines.extend(
        [
            "",
            "## Summary",
            "",
            "| Metric | Count |",
            "| --- | ---: |",
            f"| Confirmed Breaking | {s['confirmed_breaking']} |",
            f"| Conditionally Breaking | {s['conditionally_breaking']} |",
            f"| Additive Safe | {s['additive_safe']} |",
            f"| Confirmed Static Client Sites | {s['confirmed_static_clients']} |",
            f"| Suspected Dynamic Client Sites | {s['suspected_dynamic_clients']} |",
            f"| Additive Repairs Generated | {s['repairs_generated']} |",
            f"| Regression Fixtures Passed | {s['verifications_passed']} / {s['verifications_run']} |",
            "",
        ]
    )

    if report.findings:
        lines.extend(
            [
                "## Route & Schema Diff Matrix",
                "",
                "| ID | Category | Severity | Endpoint | Location | Summary |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for f in report.findings:
            lines.append(
                f"| `{f.finding_id}` | `{f.category}` | `{f.severity}` | `{f.method} {f.path}` | `{f.location}` | {f.summary} |"
            )
        lines.append("")

    if report.client_impacts:
        lines.extend(
            [
                "## Client Call-Site Receipts",
                "",
                "| File:Line | Client | Confidence | Route | Findings |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for c in report.client_impacts:
            fids = ", ".join(c.finding_ids) if c.finding_ids else "-"
            lines.append(
                f"| `{c.file}:{c.line}` | `{c.language}/{c.client_kind}` | `{c.confidence}` | `{c.matched_route}` | `{fids}` |"
            )
        lines.append("")

    if report.repairs:
        lines.extend(["## Backward-Compatible Repairs", ""])
        for r in report.repairs:
            lines.append(f"- **`{r.repair_id}` ({r.method} {r.path})**: {r.patch_summary}")
        lines.append("")

    if report.verifications:
        lines.extend(
            [
                "## Old-Client Fixture Verification",
                "",
                "| Fixture | Endpoint | Expected | Actual | Result | Detail |",
                "| --- | --- | ---: | ---: | --- | --- |",
            ]
        )
        for v in report.verifications:
            res = "PASS" if v.passed else "FAIL"
            act = str(v.actual_status) if v.actual_status is not None else "ERR"
            lines.append(
                f"| `{v.fixture_id}` | `{v.method} {v.path}` | {v.expected_status} | {act} | `{res}` | {v.detail} |"
            )
        lines.append("")

    return "\n".join(lines)


def render_html(report: PrenupReport) -> str:
    """Render a self-contained offline dark-mode HTML Contract Settlement Ledger."""
    d = report.to_dict()
    s = d["summary"]

    status_colors = {
        "PASS": ("#10B981", "#064E3B"),
        "FAIL": ("#F87171", "#7F1D1D"),
        "WARNING": ("#FBBF24", "#78350F"),
        "NOT_RUN": ("#94A3B8", "#1E293B"),
        "UNKNOWN": ("#C084FC", "#4C1D95"),
    }
    fg_col, bg_col = status_colors.get(report.status, ("#94A3B8", "#1E293B"))

    finding_rows = []
    for f in report.findings:
        finding_rows.append(
            f"<tr class='finding-row' data-severity='{html.escape(f.severity)}' data-category='{html.escape(f.category)}'>"
            f"<td><code>{html.escape(f.finding_id)}</code></td>"
            f"<td><span class='pill pill-{html.escape(f.category)}'>{html.escape(f.category)}</span></td>"
            f"<td><span class='sev sev-{html.escape(f.severity)}'>{html.escape(f.severity.upper())}</span></td>"
            f"<td><code>{html.escape(f.method)} {html.escape(f.path)}</code></td>"
            f"<td><code>{html.escape(f.location)}</code></td>"
            f"<td><div>{html.escape(f.summary)}</div>"
            f"<div class='muted'>{html.escape(f.mitigation or f.detail)}</div></td>"
            f"</tr>"
        )

    client_rows = []
    for c in report.client_impacts:
        fids = ", ".join(c.finding_ids) if c.finding_ids else "none"
        client_rows.append(
            f"<tr class='client-row' data-confidence='{html.escape(c.confidence)}'>"
            f"<td><code>{html.escape(c.file)}:{c.line}</code></td>"
            f"<td>{html.escape(c.language)} / {html.escape(c.client_kind)}</td>"
            f"<td><span class='pill pill-{html.escape(c.confidence)}'>{html.escape(c.confidence)}</span></td>"
            f"<td><code>{html.escape(c.matched_route)}</code></td>"
            f"<td><code>{html.escape(fids)}</code></td>"
            f"<td><code>{html.escape(c.snippet)}</code></td>"
            f"</tr>"
        )

    verify_rows = []
    for v in report.verifications:
        badge_cls = "pill-PASS" if v.passed else "pill-FAIL"
        badge_txt = "PASS" if v.passed else "FAIL"
        act = str(v.actual_status) if v.actual_status is not None else "ERR"
        verify_rows.append(
            f"<tr>"
            f"<td><code>{html.escape(v.fixture_id)}</code></td>"
            f"<td><code>{html.escape(v.method)} {html.escape(v.path)}</code></td>"
            f"<td>{v.expected_status}</td>"
            f"<td>{html.escape(act)}</td>"
            f"<td><span class='pill {badge_cls}'>{badge_txt}</span></td>"
            f"<td>{html.escape(v.detail)}</td>"
            f"</tr>"
        )

    repair_rows = []
    for r in report.repairs:
        repair_rows.append(
            f"<tr>"
            f"<td><code>{html.escape(r.repair_id)}</code></td>"
            f"<td><code>{html.escape(r.kind)}</code></td>"
            f"<td><code>{html.escape(r.method)} {html.escape(r.path)}</code></td>"
            f"<td>{html.escape(r.patch_summary)}</td>"
            f"</tr>"
        )

    checks_html = "".join(
        f"<div class='check-card'><div class='check-name'>{html.escape(k)}</div>"
        f"<div class='check-val pill pill-{html.escape(v)}'>{html.escape(v)}</div></div>"
        for k, v in report.checks.items()
    )

    notes_html = "".join(f"<li>{html.escape(n)}</li>" for n in report.notes)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(PROJECT_NAME)} — Contract Settlement Ledger</title>
<style>
  :root {{
    --bg: #0B101B;
    --panel: #131B2E;
    --panel-2: #19233B;
    --border: #263354;
    --text: #E2E8F0;
    --muted: #94A3B8;
    --teal: #39B8A5;
    --coral: #E76F65;
    --amber: #FBBF24;
    --blue: #60A5FA;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 28px;
    background: var(--bg); color: var(--text);
    font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    line-height: 1.5;
  }}
  .wrap {{ max-width: 1240px; margin: 0 auto; }}
  header {{
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 16px; padding: 22px 26px; border-radius: 14px;
    background: linear-gradient(135deg, #131B2E 0%, #1B2540 100%);
    border: 1px solid var(--border);
  }}
  .brand h1 {{ margin: 0; font-size: 1.65rem; letter-spacing: -0.02em; }}
  .brand .sub {{ color: var(--teal); font-size: 0.92rem; margin-top: 2px; }}
  .quip {{ margin-top: 8px; color: #CBD5E1; font-style: italic; font-size: 0.95rem; }}
  .status-badge {{
    padding: 10px 18px; border-radius: 10px; font-weight: 700; font-size: 0.95rem;
    color: {fg_col}; background: {bg_col}; border: 1px solid {fg_col};
    text-align: right;
  }}
  .meta-bar {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 12px; margin-top: 16px;
  }}
  .stat-card {{
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 10px; padding: 14px 16px;
  }}
  .stat-label {{ font-size: 0.78rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.05em; }}
  .stat-num {{ font-size: 1.55rem; font-weight: 700; margin-top: 4px; }}
  .checks-row {{ display: flex; flex-wrap: wrap; gap: 10px; margin-top: 16px; }}
  .check-card {{
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 8px; padding: 10px 14px; display: flex; align-items: center; gap: 10px;
  }}
  .check-name {{ font-size: 0.85rem; color: var(--muted); font-family: ui-monospace, monospace; }}
  section {{
    margin-top: 24px; background: var(--panel); border: 1px solid var(--border);
    border-radius: 12px; padding: 20px;
  }}
  h2 {{ margin: 0 0 14px 0; font-size: 1.15rem; color: #F8FAFC; }}
  .controls {{
    display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; align-items: center;
  }}
  .filter-btn {{
    background: var(--panel-2); color: var(--text); border: 1px solid var(--border);
    padding: 6px 12px; border-radius: 999px; cursor: pointer; font-size: 0.82rem;
  }}
  .filter-btn.active {{ background: var(--teal); color: #071318; border-color: var(--teal); font-weight: 700; }}
  .search-box {{
    margin-left: auto; background: #0B101B; color: var(--text);
    border: 1px solid var(--border); border-radius: 8px; padding: 7px 12px; min-width: 220px;
  }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
  th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); vertical-align: top; }}
  th {{ color: var(--muted); font-weight: 600; font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; }}
  code {{ font-family: ui-monospace, Consolas, monospace; font-size: 0.84rem; color: #93C5FD; }}
  .muted {{ color: var(--muted); font-size: 0.82rem; margin-top: 3px; }}
  .pill {{
    display: inline-block; padding: 2px 9px; border-radius: 999px;
    font-size: 0.75rem; font-weight: 700; letter-spacing: 0.02em;
  }}
  .pill-CONFIRMED_BREAKING, .pill-FAIL {{ background: #7F1D1D; color: #FECACA; }}
  .pill-CONDITIONALLY_BREAKING, .pill-WARNING, .pill-SUSPECTED_DYNAMIC {{ background: #78350F; color: #FDE68A; }}
  .pill-ADDITIVE_SAFE, .pill-PASS, .pill-CONFIRMED_STATIC {{ background: #064E3B; color: #A7F3D0; }}
  .pill-NOT_RUN {{ background: #1E293B; color: #94A3B8; }}
  .pill-UNKNOWN {{ background: #4C1D95; color: #E9D5FF; }}
  .sev {{ font-weight: 700; font-size: 0.78rem; }}
  .sev-high {{ color: var(--coral); }}
  .sev-medium {{ color: var(--amber); }}
  .sev-low, .sev-info {{ color: var(--teal); }}
  pre {{
    background: #080C15; border: 1px solid var(--border); border-radius: 8px;
    padding: 14px; overflow-x: auto; font-size: 0.82rem; color: #CBD5E1;
  }}
  .empty {{ color: var(--muted); font-style: italic; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <h1>{html.escape(PROJECT_NAME)} &mdash; Contract Settlement Ledger</h1>
      <div class="sub">{html.escape(TAGLINE)} &bull; v{html.escape(VERSION)} &bull; command: <code>{html.escape(report.command)}</code></div>
      <div class="quip">&ldquo;{html.escape(report.quip)}&rdquo;</div>
    </div>
    <div class="status-badge">{html.escape(report.status)}<br><small>{html.escape(report.verdict)}</small></div>
  </header>

  <div class="meta-bar">
    <div class="stat-card"><div class="stat-label">Confirmed Breaking</div><div class="stat-num" style="color:var(--coral)">{s['confirmed_breaking']}</div></div>
    <div class="stat-card"><div class="stat-label">Conditionally Breaking</div><div class="stat-num" style="color:var(--amber)">{s['conditionally_breaking']}</div></div>
    <div class="stat-card"><div class="stat-label">Additive Safe</div><div class="stat-num" style="color:var(--teal)">{s['additive_safe']}</div></div>
    <div class="stat-card"><div class="stat-label">Client Call Sites</div><div class="stat-num" style="color:var(--blue)">{s['confirmed_static_clients']} static / {s['suspected_dynamic_clients']} dyn</div></div>
    <div class="stat-card"><div class="stat-label">Fixture Verification</div><div class="stat-num">{s['verifications_passed']} / {s['verifications_run']}</div></div>
  </div>

  <div class="checks-row">{checks_html}</div>

  <section>
    <h2>Route &amp; Schema Diff Matrix</h2>
    <div class="controls">
      <button class="filter-btn active" onclick="filterFindings('ALL', this)">All ({len(report.findings)})</button>
      <button class="filter-btn" onclick="filterFindings('CONFIRMED_BREAKING', this)">Confirmed Breaking</button>
      <button class="filter-btn" onclick="filterFindings('CONDITIONALLY_BREAKING', this)">Conditional</button>
      <button class="filter-btn" onclick="filterFindings('ADDITIVE_SAFE', this)">Additive Safe</button>
      <button class="filter-btn" onclick="filterFindings('SEV_HIGH', this)">High Severity</button>
      <input class="search-box" id="searchInput" type="search" placeholder="Filter routes, fields, files..." oninput="applySearch()">
    </div>
    {"<table><thead><tr><th>ID</th><th>Category</th><th>Severity</th><th>Endpoint</th><th>Location</th><th>Finding &amp; Mitigation</th></tr></thead><tbody id='findingsBody'>" + "".join(finding_rows) + "</tbody></table>" if finding_rows else "<p class='empty'>No contract differences recorded.</p>"}
  </section>

  <section>
    <h2>Client Call-Site Receipts</h2>
    <div class="controls">
      <button class="filter-btn active" onclick="filterClients('ALL', this)">All Clients ({len(report.client_impacts)})</button>
      <button class="filter-btn" onclick="filterClients('CONFIRMED_STATIC', this)">Confirmed Static</button>
      <button class="filter-btn" onclick="filterClients('SUSPECTED_DYNAMIC', this)">Suspected Dynamic</button>
    </div>
    {"<table><thead><tr><th>Call Site</th><th>Runtime</th><th>Confidence</th><th>Matched Route</th><th>Findings</th><th>Snippet</th></tr></thead><tbody id='clientsBody'>" + "".join(client_rows) + "</tbody></table>" if client_rows else "<p class='empty'>No client code scanned or no matching API calls found.</p>"}
  </section>

  <section>
    <h2>Additive Repairs &amp; Old-Client Verification</h2>
    {"<h3>Proposed Compatibility Shims</h3><table><thead><tr><th>ID</th><th>Kind</th><th>Endpoint</th><th>Patch Summary</th></tr></thead><tbody>" + "".join(repair_rows) + "</tbody></table>" if repair_rows else "<p class='empty'>No compatibility repairs generated.</p>"}
    <h3 style="margin-top:18px;">Regression Fixture Runs</h3>
    {"<table><thead><tr><th>Fixture</th><th>Endpoint</th><th>Expected</th><th>Actual</th><th>Status</th><th>Detail</th></tr></thead><tbody>" + "".join(verify_rows) + "</tbody></table>" if verify_rows else "<p class='empty'>No live/ephemeral server verifications executed.</p>"}
  </section>

  <section>
    <h2>CI Workflow Preview (.github/workflows/prenup.yml)</h2>
    <pre>{html.escape(report.ci_workflow_yaml)}</pre>
    {"<h3>Audit Notes</h3><ul>" + notes_html + "</ul>" if notes_html else ""}
  </section>
</div>

<script>
let activeFindingFilter = 'ALL';
let activeClientFilter = 'ALL';

function applySearch() {{
  const q = (document.getElementById('searchInput').value || '').toLowerCase();
  document.querySelectorAll('.finding-row').forEach(tr => {{
    const cat = tr.getAttribute('data-category');
    const sev = tr.getAttribute('data-severity');
    const matchFilter =
      activeFindingFilter === 'ALL' ||
      (activeFindingFilter === 'SEV_HIGH' && sev === 'high') ||
      cat === activeFindingFilter;
    const matchText = !q || tr.innerText.toLowerCase().includes(q);
    tr.style.display = (matchFilter && matchText) ? '' : 'none';
  }});
  document.querySelectorAll('.client-row').forEach(tr => {{
    const conf = tr.getAttribute('data-confidence');
    const matchFilter = activeClientFilter === 'ALL' || conf === activeClientFilter;
    const matchText = !q || tr.innerText.toLowerCase().includes(q);
    tr.style.display = (matchFilter && matchText) ? '' : 'none';
  }});
}}

function filterFindings(mode, btn) {{
  activeFindingFilter = mode;
  btn.parentElement.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  applySearch();
}}

function filterClients(mode, btn) {{
  activeClientFilter = mode;
  btn.parentElement.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  applySearch();
}}
</script>
</body>
</html>
"""
