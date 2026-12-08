"""Comprehensive unittest suite for API Prenup (prenup)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
# Support running tests both from raw folder (src/) and gh/ (api-prenup/scripts/)
SRC_CANDIDATES = [
    ROOT_DIR / "src",
    ROOT_DIR / "api-prenup" / "scripts",
]
SRC_DIR = next((p for p in SRC_CANDIDATES if (p / "prenup.py").is_file()), SRC_CANDIDATES[0])
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

EXAMPLES_DIR = ROOT_DIR / "examples" / "broken-v2-checkout"
if str(EXAMPLES_DIR) not in sys.path:
    sys.path.insert(0, str(EXAMPLES_DIR))

import prenup  # noqa: E402
from engine.client_impact import scan_clients  # noqa: E402
from engine.contract_diff import diff_specs  # noqa: E402
from engine.reconciler import generate_regression_fixtures, generate_repairs, verify_fixtures  # noqa: E402
from engine.reporters import render_html, render_markdown  # noqa: E402
from engine.spec_loader import (  # noqa: E402
    AmbiguousBaselineError,
    SpecLoadError,
    inspect_python_app,
    load_spec,
    parse_yaml_subset,
    resolve_refs,
)
from server_v2 import EphemeralCheckoutServer  # type: ignore[import-not-found] # noqa: E402


class SpecLoaderTests(unittest.TestCase):
    def test_builtin_yaml_subset_parser_and_ref_resolution(self) -> None:
        yaml_text = """
openapi: "3.0.3"
info:
  title: Billing API # inline comment
  version: 1.0.0
paths:
  /v1/items:
    get:
      parameters:
        - name: limit
          in: query
          required: false
          schema:
            type: integer
            default: 20
      responses:
        "200":
          description: OK
          content:
            application/json:
              schema:
                $ref: "#/components/schemas/ItemList"
components:
  schemas:
    ItemList:
      type: object
      required: [items]
      properties:
        items:
          type: array
          items:
            $ref: "#/components/schemas/Item"
    Item:
      type: object
      properties:
        id:
          type: string
"""
        parsed = parse_yaml_subset(yaml_text)
        self.assertEqual(parsed["openapi"], "3.0.3")
        self.assertEqual(parsed["info"]["title"], "Billing API")
        resolved = resolve_refs(parsed)
        resp_schema = resolved["paths"]["/v1/items"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        self.assertEqual(resp_schema["type"], "object")
        self.assertEqual(resp_schema["properties"]["items"]["items"]["properties"]["id"]["type"], "string")

    def test_cyclic_and_missing_ref_handling(self) -> None:
        cyclic = {
            "openapi": "3.0.3",
            "paths": {},
            "components": {
                "schemas": {
                    "Node": {
                        "type": "object",
                        "properties": {"next": {"$ref": "#/components/schemas/Node"}},
                    }
                }
            },
        }
        resolved = resolve_refs(cyclic)
        self.assertEqual(
            resolved["components"]["schemas"]["Node"]["properties"]["next"]["properties"]["next"]["$circular_ref"],
            "#/components/schemas/Node",
        )
        broken = {"openapi": "3.0.3", "paths": {"/x": {"$ref": "#/components/schemas/DoesNotExist"}}}
        with self.assertRaises(SpecLoadError):
            resolve_refs(broken)

    def test_ast_python_app_inspection_does_not_execute_code(self) -> None:
        py_src = """
from fastapi import APIRouter
from pydantic import BaseModel

raise RuntimeError("AST inspector must never execute this!")

class ChargeIn(BaseModel):
    amount: int
    note: str | None = None

router = APIRouter(prefix="/v1")

@router.post("/charges")
def create_charge(payload: ChargeIn, dry_run: bool = False):
    return {"ok": True}
"""
        with tempfile.TemporaryDirectory() as tmp:
            app_file = Path(tmp) / "untrusted_app.py"
            app_file.write_text(py_src, encoding="utf-8")
            spec = load_spec(app_file)
        self.assertIn("/v1/charges", spec["paths"])
        post_op = spec["paths"]["/v1/charges"]["post"]
        body_schema = post_op["requestBody"]["content"]["application/json"]["schema"]
        self.assertIn("amount", body_schema["properties"])
        self.assertEqual(body_schema["required"], ["amount"])
        self.assertEqual(post_op["parameters"][0]["name"], "dry_run")

    def test_git_base_valid_and_fail_closed_ambiguous(self) -> None:
        if not shutil.which("git"):
            self.skipTest("git not installed")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
            subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)
            spec_p = repo / "openapi.json"
            v1 = json.loads((EXAMPLES_DIR / "openapi_v1.json").read_text(encoding="utf-8"))
            v2 = json.loads((EXAMPLES_DIR / "openapi_v2_breaking.json").read_text(encoding="utf-8"))
            spec_p.write_text(json.dumps(v1, indent=2), encoding="utf-8")
            subprocess.run(["git", "add", "openapi.json"], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-m", "v1"], cwd=str(repo), capture_output=True, check=True)

            spec_p.write_text(json.dumps(v2, indent=2), encoding="utf-8")
            subprocess.run(["git", "add", "openapi.json"], cwd=str(repo), check=True)
            subprocess.run(["git", "commit", "-m", "v2"], cwd=str(repo), capture_output=True, check=True)

            loaded_base = load_spec(spec_p, git_base="HEAD~1", repo_root=repo)
            self.assertEqual(loaded_base["info"]["version"], "1.0.0")

            for bad_ref in ("", "HEAD~1..HEAD", "--all", "refs/heads/*", "nonexistent-branch-xyz"):
                with self.assertRaises(AmbiguousBaselineError):
                    load_spec(spec_p, git_base=bad_ref, repo_root=repo)


class ContractDiffAndClientImpactTests(unittest.TestCase):
    def test_breaking_vs_additive_classification(self) -> None:
        v1 = load_spec(EXAMPLES_DIR / "openapi_v1.json")
        v2 = load_spec(EXAMPLES_DIR / "openapi_v2_breaking.json")
        findings = diff_specs(v1, v2)
        rules = {f.rule for f in findings}
        self.assertIn("request.required_field_added", rules)
        self.assertIn("request.enum_removed", rules)
        self.assertIn("response.field_removed", rules)
        self.assertIn("parameter.became_required", rules)
        confirmed = [f for f in findings if f.category == "CONFIRMED_BREAKING"]
        self.assertEqual(len(confirmed), 5)

        # Additive-only change must classify as ADDITIVE_SAFE
        v1_add = json.loads((EXAMPLES_DIR / "openapi_v1.json").read_text(encoding="utf-8"))
        v1_add["paths"]["/v1/health"] = {"get": {"responses": {"200": {"description": "OK"}}}}
        v1_add["components"]["schemas"]["CheckoutRequestV1"]["properties"]["metadata"] = {"type": "object"}
        v1_add_resolved = resolve_refs(v1_add)
        add_findings = diff_specs(v1, v1_add_resolved)
        self.assertTrue(add_findings)
        self.assertTrue(all(f.category == "ADDITIVE_SAFE" for f in add_findings))

    def test_removed_route_and_status_change(self) -> None:
        old_s = {
            "openapi": "3.0.3",
            "paths": {
                "/v1/ping": {"get": {"responses": {"200": {"description": "ok"}}}},
                "/v1/pay": {"post": {"responses": {"200": {"description": "paid"}}}},
            },
        }
        new_s = {
            "openapi": "3.0.3",
            "paths": {
                "/v1/pay": {"post": {"responses": {"201": {"description": "created"}}}},
            },
        }
        findings = diff_specs(old_s, new_s)
        rules = {(f.rule, f.category) for f in findings}
        self.assertIn(("route.removed", "CONFIRMED_BREAKING"), rules)
        self.assertIn(("response.status_removed", "CONFIRMED_BREAKING"), rules)

    def test_client_impact_static_vs_dynamic_python_and_ts(self) -> None:
        v1 = load_spec(EXAMPLES_DIR / "openapi_v1.json")
        v2 = load_spec(EXAMPLES_DIR / "openapi_v2_breaking.json")
        findings = diff_specs(v1, v2)
        impacts = scan_clients(EXAMPLES_DIR / "clients", v1, findings)

        py_static = [c for c in impacts if c.file == "billing_client.py" and c.confidence == "CONFIRMED_STATIC"]
        py_dyn = [c for c in impacts if c.file == "billing_client.py" and c.confidence == "SUSPECTED_DYNAMIC"]
        ts_static = [c for c in impacts if c.file == "web_checkout.ts" and c.confidence == "CONFIRMED_STATIC"]
        ts_dyn = [c for c in impacts if c.file == "web_checkout.ts" and c.confidence == "SUSPECTED_DYNAMIC"]

        self.assertEqual(len(py_static), 2)
        self.assertEqual(len(py_dyn), 1)
        self.assertEqual(len(ts_static), 2)
        self.assertEqual(len(ts_dyn), 1)
        self.assertTrue(all(c.line > 0 and c.finding_ids for c in py_static + ts_static))


class ReconcilerAndVerifyTests(unittest.TestCase):
    def test_reconciler_eliminates_confirmed_breakage_and_verify_distinguishes_broken_vs_repaired(self) -> None:
        v1 = load_spec(EXAMPLES_DIR / "openapi_v1.json")
        v2 = load_spec(EXAMPLES_DIR / "openapi_v2_breaking.json")
        findings = diff_specs(v1, v2)
        repaired_spec, repairs = generate_repairs(v1, v2, findings)
        self.assertGreaterEqual(len(repairs), 5)

        post_fix_findings = diff_specs(v1, repaired_spec)
        confirmed = [f for f in post_fix_findings if f.category == "CONFIRMED_BREAKING"]
        self.assertEqual(confirmed, [], f"Expected zero confirmed breaking diffs after repair, got: {confirmed}")

        fixtures = generate_regression_fixtures(v1)
        self.assertEqual(len(fixtures), 2)

        with EphemeralCheckoutServer(mode="broken") as broken_srv:
            broken_res = verify_fixtures(broken_srv.base_url, fixtures)
        self.assertTrue(any(not r.passed for r in broken_res))

        with EphemeralCheckoutServer(mode="repaired") as rep_srv:
            rep_res = verify_fixtures(rep_srv.base_url, fixtures)
        self.assertTrue(all(r.passed for r in rep_res), f"Repaired server failed: {rep_res}")


class CLITests(unittest.TestCase):
    def test_cli_demo_diff_fix_dry_run_formats_and_install_host(self) -> None:
        # 1. demo in JSON
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            json_out = tmp_dir / "demo.json"
            rc = prenup.main(["demo", "--format", "json", "--output", str(json_out)])
            self.assertEqual(rc, 0)
            data = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["confirmed_breaking"], 5)
            self.assertEqual(data["summary"]["verifications_passed"], 2)

            # 2. diff with --fail-on-breaking exits 1
            rc_fail = prenup.main([
                "diff",
                "--old", str(EXAMPLES_DIR / "openapi_v1.json"),
                "--new", str(EXAMPLES_DIR / "openapi_v2_breaking.json"),
                "--clients", str(EXAMPLES_DIR / "clients"),
                "--fail-on-breaking",
                "--quiet",
            ])
            self.assertEqual(rc_fail, 1)

            # 3. diff v1 vs repaired passes with 0 breaking
            rc_ok = prenup.main([
                "diff",
                "--old", str(EXAMPLES_DIR / "openapi_v1.json"),
                "--new", str(EXAMPLES_DIR / "openapi_v2_repaired.json"),
                "--fail-on-breaking",
                "--quiet",
            ])
            self.assertEqual(rc_ok, 0)

            # 4. fix --dry-run must NOT write files
            dry_spec = tmp_dir / "should_not_exist.json"
            dry_fix = tmp_dir / "fixtures_not_exist.json"
            rc_dry = prenup.main([
                "fix",
                "--old", str(EXAMPLES_DIR / "openapi_v1.json"),
                "--new", str(EXAMPLES_DIR / "openapi_v2_breaking.json"),
                "--spec-out", str(dry_spec),
                "--fixtures-out", str(dry_fix),
                "--dry-run",
            ])
            self.assertEqual(rc_dry, 0)
            self.assertFalse(dry_spec.exists())
            self.assertFalse(dry_fix.exists())

            # 5. HTML & Markdown outputs
            html_out = tmp_dir / "ledger.html"
            md_out = tmp_dir / "receipt.md"
            self.assertEqual(prenup.main(["demo", "--format", "html", "--output", str(html_out)]), 0)
            self.assertEqual(prenup.main(["demo", "--format", "markdown", "--output", str(md_out)]), 0)
            html_txt = html_out.read_text(encoding="utf-8")
            self.assertIn("Contract Settlement Ledger", html_txt)
            self.assertIn("CONFIRMED_STATIC", html_txt)
            self.assertIn("Contract Settlement Receipt", md_out.read_text(encoding="utf-8"))

            # 6. install-host
            ws = tmp_dir / "ws"
            ws.mkdir()
            self.assertEqual(prenup.main(["install-host", "claude", "--workspace", str(ws)]), 0)
            self.assertTrue((ws / ".claude" / "skills" / "prenup" / "SKILL.md").is_file())
            self.assertTrue((ws / ".claude" / "skills" / "prenup" / "scripts" / "prenup.py").is_file())

            # 7. doctor & error handling
            self.assertEqual(prenup.main(["doctor", "--format", "json"]), 0)
            self.assertEqual(prenup.main(["diff", "--old", str(tmp_dir / "missing.json"), "--new", str(EXAMPLES_DIR / "openapi_v1.json")]), 2)


if __name__ == "__main__":
    unittest.main()
