#!/usr/bin/env python3
"""API Prenup (`prenup`) — OpenAPI contract diffing, client impact analysis, reconciliation, and verification CLI."""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

# Ensure sibling `engine` package is importable whether invoked directly or via launcher
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from engine.client_impact import scan_clients
from engine.contract_diff import diff_specs, run_optional_oasdiff
from engine.models import ALIAS, PRENUP_QUIPS, PROJECT_NAME, TAGLINE, VERSION, PrenupReport
from engine.reconciler import generate_regression_fixtures, generate_repairs, verify_fixtures
from engine.reporters import (
    compute_summary_status,
    render_html,
    render_json,
    render_markdown,
    render_terminal,
)
from engine.spec_loader import AmbiguousBaselineError, SpecLoadError, detect_yaml_and_oasdiff, load_spec


def _find_examples_dir() -> Path | None:
    candidates = [
        SCRIPT_DIR.parent / "examples" / "broken-v2-checkout",
        SCRIPT_DIR.parent.parent / "examples" / "broken-v2-checkout",
        SCRIPT_DIR.parent.parent.parent / "examples" / "broken-v2-checkout",
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return None


def _find_skill_source_dir() -> Path:
    candidates = [
        SCRIPT_DIR.parent / "skill",
        SCRIPT_DIR.parent,
    ]
    for cand in candidates:
        if (cand / "SKILL.md").is_file():
            return cand
    return SCRIPT_DIR.parent


def _load_config(config_path: str | None) -> dict[str, Any]:
    if not config_path:
        return {}
    p = Path(config_path)
    if not p.is_file():
        raise FileNotFoundError(f"Config file not found: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Config file must contain a JSON object: {p}")
    return data


def _write_or_print(text: str, output_path: str | None, *, dry_run: bool = False) -> None:
    if output_path:
        if dry_run:
            sys.stdout.write(f"[dry-run] Would write {len(text)} bytes to {output_path}\n")
            return
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        sys.stdout.write(f"Wrote report to {out}\n")
    else:
        sys.stdout.write(text)


def _format_report(report: PrenupReport, fmt: str, *, verbose: bool = False, quiet: bool = False) -> str:
    fmt = fmt.lower()
    if fmt == "json":
        return render_json(report)
    if fmt == "markdown":
        return render_markdown(report)
    if fmt == "html":
        return render_html(report)
    return render_terminal(report, verbose=verbose, quiet=quiet)


def _add_common_flags(p: argparse.ArgumentParser, *, is_subparser: bool = False) -> None:
    def d(val: Any) -> Any:
        return argparse.SUPPRESS if is_subparser else val

    p.add_argument("--old", metavar="SPEC", default=d(None), help="Baseline/older OpenAPI JSON/YAML or Python app file.")
    p.add_argument("--new", metavar="SPEC", default=d(None), help="Candidate/newer OpenAPI JSON/YAML or Python app file.")
    p.add_argument("--git-base", metavar="REF", default=d(None), help="Git ref (branch/tag/commit) for loading the baseline spec.")
    p.add_argument("--clients", metavar="DIR", default=d(None), help="Directory or file of Python/TS/JS clients to scan.")
    p.add_argument(
        "--fail-on-breaking",
        action="store_true",
        default=d(False),
        help="Exit non-zero when CONFIRMED_BREAKING findings or broken static clients are detected.",
    )
    p.add_argument("--config", metavar="FILE", default=d(None), help="Load default options from a JSON config file.")
    p.add_argument("--output", "-o", metavar="FILE", default=d(None), help="Write output report or patched spec to FILE.")
    p.add_argument(
        "--format",
        "-f",
        choices=["terminal", "json", "markdown", "html"],
        default=d(None),
        help="Output format (default: terminal).",
    )
    p.add_argument("--verbose", "-v", action="store_true", default=d(False), help="Include full diagnostics and mitigations.")
    p.add_argument("--quiet", "-q", action="store_true", default=d(False), help="Emit single-line summary status.")
    p.add_argument("--dry-run", action="store_true", default=d(False), help="Preview patches and reports without writing files.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=ALIAS,
        description=f"{PROJECT_NAME} ({ALIAS}) v{VERSION} — {TAGLINE}",
    )
    parser.add_argument("--version", action="version", version=f"{PROJECT_NAME} ({ALIAS}) {VERSION}")
    _add_common_flags(parser, is_subparser=False)

    sub_common = argparse.ArgumentParser(add_help=False)
    _add_common_flags(sub_common, is_subparser=True)

    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", parents=[sub_common], help="Inspect an OpenAPI spec or Python FastAPI/Flask file, with optional diff & client scan.")
    p_scan.add_argument("target", nargs="?", default=None, help="Spec or Python app path (alias for --new).")

    p_diff = sub.add_parser("diff", parents=[sub_common], help="Compare baseline (--old or --git-base) against candidate (--new) spec.")
    p_diff.add_argument("pos_old", nargs="?", default=None, help="Optional positional baseline spec path.")
    p_diff.add_argument("pos_new", nargs="?", default=None, help="Optional positional candidate spec path.")

    p_imp = sub.add_parser("impact", parents=[sub_common], help="Map changed endpoints and fields to Python and TS/JS client call sites.")
    p_imp.add_argument("target_clients", nargs="?", default=None, help="Optional positional client directory or file.")

    p_fix = sub.add_parser("fix", parents=[sub_common], help="Generate backward-compatible additive repairs and old-client regression fixtures.")
    p_fix.add_argument("--spec-out", metavar="FILE", default=None, help="Write repaired OpenAPI spec JSON to FILE.")
    p_fix.add_argument("--fixtures-out", metavar="FILE", default=None, help="Write old-client regression fixtures JSON to FILE.")

    p_ver = sub.add_parser("verify", parents=[sub_common], help="Run old-client regression fixtures against a local/ephemeral HTTP server.")
    p_ver.add_argument("--server", metavar="URL", default=None, help="Base URL of running server to verify (e.g. http://127.0.0.1:8080).")
    p_ver.add_argument("--cmd", metavar="COMMAND", default=None, help="Optional shell command to start an ephemeral server during verification.")
    p_ver.add_argument("--fixtures", metavar="FILE", default=None, help="Pre-generated regression fixtures JSON file.")
    p_ver.add_argument("--timeout", type=float, default=5.0, help="HTTP request timeout in seconds (default: 5.0).")

    sub.add_parser("report", parents=[sub_common], help="Render full Contract Settlement Ledger (diff + client impact + repairs).")
    sub.add_parser("demo", parents=[sub_common], help="Run bundled broken-v2-checkout walkthrough: detect breakage, verify broken vs repaired server.")

    p_inst = sub.add_parser("install-host", parents=[sub_common], help="Install portable /prenup skill into a host workspace.")
    p_inst.add_argument("host", choices=["claude", "antigravity", "codex", "cursor"], help="Target host platform.")
    p_inst.add_argument("--workspace", default=".", help="Workspace directory where the skill folder is installed (default: .).")

    sub.add_parser("doctor", parents=[sub_common], help="Check Python runtime, built-in YAML parser, optional PyYAML/oasdiff, git, and demo suite.")

    return parser


def _resolve_old_new(
    *,
    old_arg: str | None,
    new_arg: str | None,
    git_base: str | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str, str]:
    if not new_arg and not old_arg:
        raise SpecLoadError("Provide --new SPEC (and --old SPEC or --git-base REF for comparison).")

    new_source = str(new_arg or old_arg)
    new_spec = load_spec(new_source)

    if git_base is not None:
        base_target = old_arg or new_arg
        assert base_target is not None
        old_spec = load_spec(base_target, git_base=git_base)
        return old_spec, new_spec, f"{git_base}:{base_target}", new_source

    if old_arg and new_arg:
        old_spec = load_spec(old_arg)
        return old_spec, new_spec, str(old_arg), str(new_arg)

    return None, new_spec, "", new_source


def _run_demo() -> PrenupReport:
    demo_dir = _find_examples_dir()
    if not demo_dir:
        raise FileNotFoundError("Bundled demo suite 'examples/broken-v2-checkout' not found.")

    v1_path = demo_dir / "openapi_v1.json"
    v2_broken_path = demo_dir / "openapi_v2_breaking.json"
    clients_dir = demo_dir / "clients"

    old_spec = load_spec(v1_path)
    new_spec = load_spec(v2_broken_path)
    findings = diff_specs(old_spec, new_spec)
    impacts = scan_clients(clients_dir, old_spec, findings)
    repaired_spec, repairs = generate_repairs(old_spec, new_spec, findings)
    fixtures = generate_regression_fixtures(old_spec)

    if str(demo_dir) not in sys.path:
        sys.path.insert(0, str(demo_dir))
    from server_v2 import EphemeralCheckoutServer  # type: ignore[import-not-found]

    notes: list[str] = []
    # Stage A: Verify against broken v2 server to confirm fixtures catch the breakage
    with EphemeralCheckoutServer(mode="broken") as broken_srv:
        broken_results = verify_fixtures(broken_srv.base_url, fixtures)
    broken_fails = [r for r in broken_results if not r.passed]
    notes.append(
        f"Broken v2 server check caught {len(broken_fails)}/{len(broken_results)} failing v1 fixture(s) before repair."
    )
    for bf in broken_fails:
        notes.append(f"  Broken pre-fix catch [{bf.fixture_id} {bf.method} {bf.path}]: {bf.detail}")

    # Stage B: Verify against repaired v2 server to prove backward-compatible shims pass
    with EphemeralCheckoutServer(mode="repaired") as repaired_srv:
        repaired_results = verify_fixtures(repaired_srv.base_url, fixtures)
    notes.append(
        f"Repaired v2 server passed {sum(1 for r in repaired_results if r.passed)}/{len(repaired_results)} v1 fixture(s) with backward-compatible shims."
    )

    status, checks, verdict = compute_summary_status(
        findings=findings,
        client_impacts=impacts,
        repairs=repairs,
        verifications=repaired_results,
        diff_ran=True,
        impact_ran=True,
        repair_ran=True,
        verify_ran=True,
    )
    return PrenupReport(
        command="demo",
        old_source="examples/broken-v2-checkout/openapi_v1.json",
        new_source="examples/broken-v2-checkout/openapi_v2_breaking.json",
        clients_dir="examples/broken-v2-checkout/clients",
        status=status,
        verdict=verdict,
        quip=PRENUP_QUIPS[status],
        checks=checks,
        findings=findings,
        client_impacts=impacts,
        repairs=repairs,
        verifications=repaired_results,
        repaired_spec=repaired_spec,
        fixtures=fixtures,
        notes=notes,
        metadata={
            "broken_pre_fix_failures": len(broken_fails),
            "repaired_post_fix_passes": sum(1 for r in repaired_results if r.passed),
        },
    )


def _should_fail(report: PrenupReport, fail_on_breaking: bool) -> bool:
    if not fail_on_breaking:
        return False
    has_breaking = any(f.category == "CONFIRMED_BREAKING" for f in report.findings)
    has_failed_verify = any(not v.passed for v in report.verifications)
    return has_breaking or has_failed_verify


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        cfg = _load_config(args.config)
    except (FileNotFoundError, json.JSONDecodeError, ValueError) as err:
        sys.stderr.write(f"Configuration error: {err}\n")
        return 2

    old_arg = args.old or cfg.get("old")
    new_arg = args.new or cfg.get("new")
    git_base = args.git_base or cfg.get("git_base")
    clients_arg = args.clients or cfg.get("clients")
    fail_on_breaking = bool(args.fail_on_breaking) or bool(cfg.get("fail_on_breaking", False))
    fmt = args.format or cfg.get("format", "terminal")
    verbose = bool(args.verbose)
    quiet = bool(args.quiet)
    dry_run = bool(args.dry_run)

    if args.command == "doctor":
        demo_dir = _find_examples_dir()
        env_info = detect_yaml_and_oasdiff()
        loopback_ok = False
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                loopback_ok = True
        except OSError:
            loopback_ok = False
        info = {
            "tool": PROJECT_NAME,
            "alias": ALIAS,
            "version": VERSION,
            "python": platform.python_version(),
            "platform": platform.platform(),
            "yaml_parser": "built-in pure-Python YAML subset + PyYAML" if env_info["pyyaml"]["installed"] else "built-in pure-Python YAML subset (zero deps)",
            "optional_pyyaml": env_info["pyyaml"]["version"] or "not installed",
            "optional_oasdiff": env_info["oasdiff"]["version"] or ("installed" if env_info["oasdiff"]["installed"] else "not installed"),
            "git_available": env_info["git"],
            "loopback_socket": "ready" if loopback_ok else "unavailable",
            "demo_suite": str(demo_dir) if demo_dir else "missing",
        }
        if fmt == "json":
            _write_or_print(json.dumps(info, indent=2) + "\n", args.output, dry_run=dry_run)
        else:
            lines = [f"{PROJECT_NAME} ({ALIAS}) doctor:"] + [f"  {k}: {v}" for k, v in info.items()]
            _write_or_print("\n".join(lines) + "\n", args.output, dry_run=dry_run)
        return 0 if loopback_ok and demo_dir else 1

    if args.command == "install-host":
        host_dirs = {
            "claude": Path(args.workspace) / ".claude" / "skills" / "prenup",
            "antigravity": Path(args.workspace) / ".agents" / "skills" / "prenup",
            "codex": Path(args.workspace) / ".codex" / "skills" / "prenup",
            "cursor": Path(args.workspace) / ".cursor" / "skills" / "prenup",
        }
        dest = host_dirs[args.host]
        src_skill = _find_skill_source_dir()
        if dry_run:
            sys.stdout.write(f"[dry-run] Would install /prenup skill from '{src_skill}' into '{dest}'\n")
            return 0
        dest.mkdir(parents=True, exist_ok=True)
        if (src_skill / "SKILL.md").is_file():
            shutil.copy2(src_skill / "SKILL.md", dest / "SKILL.md")
        for sub_name in ("references", "assets"):
            s_dir = src_skill / sub_name
            if s_dir.is_dir():
                t_dir = dest / sub_name
                if t_dir.exists():
                    shutil.rmtree(t_dir)
                shutil.copytree(s_dir, t_dir)
        t_scripts = dest / "scripts"
        if t_scripts.exists():
            shutil.rmtree(t_scripts)
        shutil.copytree(SCRIPT_DIR, t_scripts, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        sys.stdout.write(f"Installed /prenup skill for {args.host} into {dest}\n")
        return 0

    if args.command == "demo":
        report = _run_demo()
        _write_or_print(_format_report(report, fmt, verbose=verbose, quiet=quiet), args.output, dry_run=dry_run)
        return 1 if _should_fail(report, fail_on_breaking) else 0

    if args.command == "diff":
        eff_old = old_arg or getattr(args, "pos_old", None)
        eff_new = new_arg or getattr(args, "pos_new", None)
        if not eff_new and eff_old and git_base:
            eff_new = eff_old
            eff_old = None
        try:
            old_spec, new_spec, old_src, new_src = _resolve_old_new(
                old_arg=eff_old, new_arg=eff_new, git_base=git_base
            )
            if old_spec is None or new_spec is None:
                raise SpecLoadError("'diff' requires both a baseline (--old or --git-base) and candidate (--new) spec.")
        except (AmbiguousBaselineError, SpecLoadError) as err:
            report = PrenupReport(
                command="diff",
                old_source=str(eff_old or git_base or ""),
                new_source=str(eff_new or ""),
                status="UNKNOWN",
                verdict="Contract State Unverified",
                quip=PRENUP_QUIPS["UNKNOWN"],
                checks={"contract_diff": "UNKNOWN"},
                notes=[str(err)],
            )
            _write_or_print(_format_report(report, fmt, verbose=verbose, quiet=quiet), args.output, dry_run=dry_run)
            return 2

        findings = diff_specs(old_spec, new_spec)
        impacts = scan_clients(clients_arg, old_spec, findings) if clients_arg else []
        oas_info = (
            run_optional_oasdiff(Path(eff_old), Path(eff_new))
            if eff_old and eff_new and git_base is None
            else None
        )
        notes = [f"Compared {len(old_spec.get('paths') or {})} baseline path(s) vs {len(new_spec.get('paths') or {})} candidate path(s)."]
        if oas_info:
            notes.append(f"Optional oasdiff cross-check exited {oas_info['returncode']} ({oas_info['count']} item(s)).")
        status, checks, verdict = compute_summary_status(
            findings=findings,
            client_impacts=impacts,
            repairs=[],
            verifications=[],
            diff_ran=True,
            impact_ran=bool(clients_arg),
        )
        report = PrenupReport(
            command="diff",
            old_source=old_src,
            new_source=new_src,
            clients_dir=str(clients_arg or ""),
            status=status,
            verdict=verdict,
            quip=PRENUP_QUIPS[status],
            checks=checks,
            findings=findings,
            client_impacts=impacts,
            notes=notes,
        )
        _write_or_print(_format_report(report, fmt, verbose=verbose, quiet=quiet), args.output, dry_run=dry_run)
        return 1 if _should_fail(report, fail_on_breaking) else 0

    if args.command == "scan":
        eff_new = new_arg or getattr(args, "target", None)
        try:
            old_spec, new_spec, old_src, new_src = _resolve_old_new(
                old_arg=old_arg, new_arg=eff_new, git_base=git_base
            )
        except (AmbiguousBaselineError, SpecLoadError) as err:
            sys.stderr.write(f"Spec load error: {err}\n")
            return 2
        assert new_spec is not None
        findings = diff_specs(old_spec, new_spec) if old_spec is not None else []
        target_for_clients = old_spec if old_spec is not None else new_spec
        impacts = scan_clients(clients_arg, target_for_clients, findings) if clients_arg else []
        path_count = len(new_spec.get("paths") or {})
        notes = [f"Loaded spec '{new_src}' with {path_count} path(s) (source={new_spec.get('x-prenup-source', 'openapi')})."]
        status, checks, verdict = compute_summary_status(
            findings=findings,
            client_impacts=impacts,
            repairs=[],
            verifications=[],
            diff_ran=old_spec is not None,
            impact_ran=bool(clients_arg),
        )
        report = PrenupReport(
            command="scan",
            old_source=old_src,
            new_source=new_src,
            clients_dir=str(clients_arg or ""),
            status=status,
            verdict=verdict,
            quip=PRENUP_QUIPS[status],
            checks=checks,
            findings=findings,
            client_impacts=impacts,
            notes=notes,
        )
        _write_or_print(_format_report(report, fmt, verbose=verbose, quiet=quiet), args.output, dry_run=dry_run)
        return 1 if _should_fail(report, fail_on_breaking) else 0

    if args.command == "impact":
        eff_clients = clients_arg or getattr(args, "target_clients", None)
        if not eff_clients:
            sys.stderr.write("Argument error: --clients DIR is required for 'impact'.\n")
            return 2
        try:
            old_spec, new_spec, old_src, new_src = _resolve_old_new(
                old_arg=old_arg, new_arg=new_arg, git_base=git_base
            )
        except (AmbiguousBaselineError, SpecLoadError) as err:
            sys.stderr.write(f"Spec load error: {err}\n")
            return 2
        assert new_spec is not None
        findings = diff_specs(old_spec, new_spec) if old_spec is not None else []
        ref_spec = old_spec if old_spec is not None else new_spec
        impacts = scan_clients(eff_clients, ref_spec, findings)
        status, checks, verdict = compute_summary_status(
            findings=findings,
            client_impacts=impacts,
            repairs=[],
            verifications=[],
            diff_ran=old_spec is not None,
            impact_ran=True,
        )
        report = PrenupReport(
            command="impact",
            old_source=old_src,
            new_source=new_src,
            clients_dir=str(eff_clients),
            status=status,
            verdict=verdict,
            quip=PRENUP_QUIPS[status],
            checks=checks,
            findings=findings,
            client_impacts=impacts,
            notes=[f"Scanned client call sites under '{eff_clients}'."],
        )
        _write_or_print(_format_report(report, fmt, verbose=verbose, quiet=quiet), args.output, dry_run=dry_run)
        return 1 if _should_fail(report, fail_on_breaking) else 0

    if args.command == "fix":
        try:
            old_spec, new_spec, old_src, new_src = _resolve_old_new(
                old_arg=old_arg, new_arg=new_arg, git_base=git_base
            )
            if old_spec is None or new_spec is None:
                raise SpecLoadError("'fix' requires both --old (or --git-base) and --new.")
        except (AmbiguousBaselineError, SpecLoadError) as err:
            sys.stderr.write(f"Spec load error: {err}\n")
            return 2

        findings = diff_specs(old_spec, new_spec)
        impacts = scan_clients(clients_arg, old_spec, findings) if clients_arg else []
        repaired_spec, repairs = generate_repairs(old_spec, new_spec, findings)
        fixtures = generate_regression_fixtures(old_spec)

        notes: list[str] = []
        spec_out = getattr(args, "spec_out", None)
        fixtures_out = getattr(args, "fixtures_out", None)

        if spec_out:
            if dry_run:
                notes.append(f"[dry-run] Would write repaired OpenAPI spec ({len(repairs)} patch(es)) to {spec_out}")
            else:
                sp = Path(spec_out)
                sp.parent.mkdir(parents=True, exist_ok=True)
                sp.write_text(json.dumps(repaired_spec, indent=2) + "\n", encoding="utf-8")
                notes.append(f"Wrote repaired OpenAPI spec to {sp}")
        if fixtures_out:
            if dry_run:
                notes.append(f"[dry-run] Would write {len(fixtures)} old-client fixture(s) to {fixtures_out}")
            else:
                fp = Path(fixtures_out)
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(json.dumps(fixtures, indent=2) + "\n", encoding="utf-8")
                notes.append(f"Wrote {len(fixtures)} regression fixture(s) to {fp}")
        if dry_run and not spec_out and not fixtures_out:
            notes.append(f"[dry-run] Previewed {len(repairs)} additive repair(s) and {len(fixtures)} regression fixture(s) without disk writes.")

        status, checks, verdict = compute_summary_status(
            findings=findings,
            client_impacts=impacts,
            repairs=repairs,
            verifications=[],
            diff_ran=True,
            impact_ran=bool(clients_arg),
            repair_ran=True,
        )
        report = PrenupReport(
            command="fix",
            old_source=old_src,
            new_source=new_src,
            clients_dir=str(clients_arg or ""),
            status=status,
            verdict=verdict,
            quip=PRENUP_QUIPS[status],
            checks=checks,
            findings=findings,
            client_impacts=impacts,
            repairs=repairs,
            repaired_spec=repaired_spec,
            fixtures=fixtures,
            notes=notes,
        )
        _write_or_print(_format_report(report, fmt, verbose=verbose, quiet=quiet), args.output, dry_run=dry_run)
        return 0

    if args.command == "verify":
        fixtures_arg = getattr(args, "fixtures", None)
        fixtures: list[dict[str, Any]] = []
        old_src = ""
        findings = []
        old_spec = None

        if fixtures_arg:
            fp = Path(fixtures_arg)
            if not fp.is_file():
                sys.stderr.write(f"Fixtures file not found: {fp}\n")
                return 2
            fixtures = json.loads(fp.read_text(encoding="utf-8"))
            old_src = str(fp)
        else:
            src = old_arg or new_arg
            if not src:
                sys.stderr.write("Argument error: provide --old SPEC or --fixtures FILE for 'verify'.\n")
                return 2
            try:
                old_spec = load_spec(src, git_base=git_base)
            except (AmbiguousBaselineError, SpecLoadError) as err:
                sys.stderr.write(f"Spec load error: {err}\n")
                return 2
            old_src = f"{git_base}:{src}" if git_base else str(src)
            fixtures = generate_regression_fixtures(old_spec)
            if new_arg and old_arg:
                new_spec = load_spec(new_arg)
                findings = diff_specs(old_spec, new_spec)

        server_url = getattr(args, "server", None)
        cmd_str = getattr(args, "cmd", None)
        timeout = float(getattr(args, "timeout", 5.0))
        if not server_url and not cmd_str:
            sys.stderr.write("Argument error: provide --server URL or --cmd COMMAND for 'verify'.\n")
            return 2

        if dry_run:
            sys.stdout.write(
                f"[dry-run] Would verify {len(fixtures)} old-client fixture(s) against {server_url or cmd_str}\n"
            )
            return 0

        proc: subprocess.Popen[str] | None = None
        try:
            if cmd_str and not server_url:
                raise ValueError("Pass --server URL alongside --cmd COMMAND so prenup knows which port to probe.")
            if cmd_str:
                proc = subprocess.Popen(cmd_str, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                time.sleep(0.8)
            assert server_url is not None
            results = verify_fixtures(server_url, fixtures, timeout=timeout)
        finally:
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()

        status, checks, verdict = compute_summary_status(
            findings=findings,
            client_impacts=[],
            repairs=[],
            verifications=results,
            diff_ran=bool(findings),
            impact_ran=False,
            verify_ran=True,
        )
        report = PrenupReport(
            command="verify",
            old_source=old_src,
            new_source=str(new_arg or server_url),
            status=status,
            verdict=verdict,
            quip=PRENUP_QUIPS[status],
            checks=checks,
            findings=findings,
            verifications=results,
            fixtures=fixtures,
            notes=[f"Verified {len(results)} old-client regression fixture(s) against {server_url}."],
        )
        _write_or_print(_format_report(report, fmt, verbose=verbose, quiet=quiet), args.output, dry_run=dry_run)
        return 0 if all(v.passed for v in results) else 1

    if args.command == "report":
        try:
            old_spec, new_spec, old_src, new_src = _resolve_old_new(
                old_arg=old_arg, new_arg=new_arg, git_base=git_base
            )
        except (AmbiguousBaselineError, SpecLoadError) as err:
            sys.stderr.write(f"Spec load error: {err}\n")
            return 2
        assert new_spec is not None
        findings = diff_specs(old_spec, new_spec) if old_spec is not None else []
        ref_spec = old_spec if old_spec is not None else new_spec
        impacts = scan_clients(clients_arg, ref_spec, findings) if clients_arg else []
        repaired_spec, repairs = (
            generate_repairs(old_spec, new_spec, findings) if old_spec is not None else (None, [])
        )
        status, checks, verdict = compute_summary_status(
            findings=findings,
            client_impacts=impacts,
            repairs=repairs,
            verifications=[],
            diff_ran=old_spec is not None,
            impact_ran=bool(clients_arg),
            repair_ran=old_spec is not None,
        )
        report = PrenupReport(
            command="report",
            old_source=old_src,
            new_source=new_src,
            clients_dir=str(clients_arg or ""),
            status=status,
            verdict=verdict,
            quip=PRENUP_QUIPS[status],
            checks=checks,
            findings=findings,
            client_impacts=impacts,
            repairs=repairs,
            repaired_spec=repaired_spec,
            notes=["Generated Contract Settlement Ledger report."],
        )
        _write_or_print(_format_report(report, fmt, verbose=verbose, quiet=quiet), args.output, dry_run=dry_run)
        return 1 if _should_fail(report, fail_on_breaking) else 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
