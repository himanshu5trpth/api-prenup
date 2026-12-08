"""Backward-compatible contract reconciliation, old-client fixture synthesis, and HTTP verification."""

from __future__ import annotations

import copy
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .models import BreakageFinding, RepairSuggestion, VerificationResult


def _sample_value(schema: dict[str, Any], name: str = "value") -> Any:
    if "example" in schema:
        return schema["example"]
    if "default" in schema:
        return schema["default"]
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]

    raw_t = schema.get("type")
    if isinstance(raw_t, list):
        non_null = [t for t in raw_t if t != "null"]
        t = non_null[0] if non_null else "string"
    else:
        t = raw_t

    if t == "integer":
        return schema.get("minimum", 1)
    if t == "number":
        return float(schema.get("minimum", 19.99))
    if t == "boolean":
        return True
    if t == "array":
        items = schema.get("items") or {"type": "string"}
        return [_sample_value(items, f"{name}_item")]
    if t == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        req = set(schema.get("required") or props.keys())
        obj: dict[str, Any] = {}
        for k, ps in props.items():
            if k in req and isinstance(ps, dict):
                obj[k] = _sample_value(ps, k)
        return obj

    fmt = schema.get("format")
    if fmt == "uuid":
        return "00000000-0000-4000-8000-000000000001"
    if fmt == "email":
        return "client@example.com"
    if fmt == "date-time":
        return "2026-01-15T12:00:00Z"
    if fmt == "date":
        return "2026-01-15"
    return f"sample_{name}"


def _default_for_schema(schema: dict[str, Any]) -> Any:
    if "default" in schema:
        return schema["default"]
    if "example" in schema:
        return schema["example"]
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "string")
    return {
        "string": "compat-default",
        "integer": 0,
        "number": 0.0,
        "boolean": False,
        "array": [],
        "object": {},
    }.get(str(t), "compat-default")


def _get_json_schema_node(op: dict[str, Any], *, direction: str, status: str = "200") -> dict[str, Any] | None:
    if direction == "request":
        rb = op.get("requestBody")
        if not isinstance(rb, dict):
            return None
        content = rb.get("content") or {}
        media = content.get("application/json") or next(iter(content.values()), None)
        if isinstance(media, dict) and isinstance(media.get("schema"), dict):
            return media["schema"]
        return None
    resps = op.get("responses") or {}
    r = resps.get(status)
    if not isinstance(r, dict):
        return None
    content = r.get("content") or {}
    media = content.get("application/json") or next(iter(content.values()), None)
    if isinstance(media, dict) and isinstance(media.get("schema"), dict):
        return media["schema"]
    return None


def _navigate_schema_parent(root_schema: dict[str, Any], parts: list[str]) -> dict[str, Any] | None:
    cur = root_schema
    for part in parts:
        props = cur.get("properties")
        if not isinstance(props, dict) or part not in props or not isinstance(props[part], dict):
            return None
        cur = props[part]
    return cur


def generate_repairs(
    old_spec: dict[str, Any],
    new_spec: dict[str, Any],
    findings: list[BreakageFinding],
) -> tuple[dict[str, Any], list[RepairSuggestion]]:
    """Generate an additive, backward-compatible OpenAPI spec and list of concrete repair patches."""
    repaired = copy.deepcopy(new_spec)
    paths = repaired.setdefault("paths", {})
    old_paths = old_spec.get("paths") or {}
    repairs: list[RepairSuggestion] = []
    rcount = 0

    for f in findings:
        if f.category == "ADDITIVE_SAFE":
            continue
        m_l = f.method.lower()
        old_op = (old_paths.get(f.path) or {}).get(m_l) or {}

        if f.rule in ("route.removed", "method.removed"):
            path_entry = paths.setdefault(f.path, {})
            if m_l not in path_entry and isinstance(old_op, dict) and old_op:
                shim_op = copy.deepcopy(old_op)
                shim_op["deprecated"] = True
                shim_op["x-prenup-shim"] = "Restored deprecated v1 compatibility route"
                path_entry[m_l] = shim_op
                rcount += 1
                repairs.append(
                    RepairSuggestion(
                        repair_id=f"REP-{rcount:03d}",
                        kind="restore_deprecated_route",
                        method=f.method,
                        path=f.path,
                        finding_id=f.finding_id,
                        description=f"Restore {f.method} {f.path} as a deprecated compatibility alias.",
                        patch_summary=f"Added deprecated operation {f.method} {f.path} with v1 schema.",
                        spec_patch={"path": f.path, "method": m_l, "deprecated": True},
                    )
                )
            continue

        new_path_item = paths.get(f.path)
        if not isinstance(new_path_item, dict):
            continue
        new_op = new_path_item.get(m_l)
        if not isinstance(new_op, dict):
            continue

        if f.rule == "parameter.removed":
            # location: parameters.<in>.<name>
            _, in_loc, pname = (f.location.split(".", 2) + ["", ""])[:3]
            old_p = copy.deepcopy(f.old_value) if isinstance(f.old_value, dict) else {"name": pname, "in": in_loc, "schema": {"type": "string"}}
            old_p["required"] = False
            old_p["deprecated"] = True
            old_p["x-prenup-shim"] = f"Deprecated alias for v1 {in_loc} parameter '{pname}'"
            params = new_op.setdefault("parameters", [])
            if not any(isinstance(p, dict) and p.get("name") == pname and p.get("in") == in_loc for p in params):
                params.append(old_p)
                rcount += 1
                repairs.append(
                    RepairSuggestion(
                        repair_id=f"REP-{rcount:03d}",
                        kind="restore_parameter_alias",
                        method=f.method,
                        path=f.path,
                        finding_id=f.finding_id,
                        description=f"Restore removed {in_loc} parameter '{pname}' as optional deprecated alias.",
                        patch_summary=f"Added optional deprecated parameter {in_loc}:{pname}.",
                        spec_patch={"parameter": pname, "in": in_loc, "required": False, "deprecated": True},
                    )
                )

        elif f.rule in ("parameter.required_added", "parameter.became_required"):
            _, in_loc, pname = (f.location.split(".", 2) + ["", ""])[:3]
            for p in new_op.get("parameters") or []:
                if isinstance(p, dict) and p.get("name") == pname and p.get("in") == in_loc:
                    p["required"] = False
                    sch = p.setdefault("schema", {"type": "string"})
                    if isinstance(sch, dict) and "default" not in sch:
                        sch["default"] = _default_for_schema(sch)
                    p["x-prenup-shim"] = "Relaxed to optional with backward-compatible default"
                    rcount += 1
                    repairs.append(
                        RepairSuggestion(
                            repair_id=f"REP-{rcount:03d}",
                            kind="relax_parameter_default",
                            method=f.method,
                            path=f.path,
                            finding_id=f.finding_id,
                            description=f"Make {in_loc} parameter '{pname}' optional with default {sch.get('default')!r}.",
                            patch_summary=f"Set parameters.{in_loc}.{pname}.required=false with default.",
                            spec_patch={"parameter": pname, "required": False, "default": sch.get("default")},
                        )
                    )

        elif f.rule in ("requestBody.required_added", "requestBody.became_required"):
            rb = new_op.get("requestBody")
            if isinstance(rb, dict):
                rb["required"] = False
                rb["x-prenup-shim"] = "Relaxed requestBody.required to false for v1 compatibility"
                rcount += 1
                repairs.append(
                    RepairSuggestion(
                        repair_id=f"REP-{rcount:03d}",
                        kind="relax_request_body",
                        method=f.method,
                        path=f.path,
                        finding_id=f.finding_id,
                        description="Keep requestBody optional for v1 callers.",
                        patch_summary="Set requestBody.required=false.",
                        spec_patch={"requestBody": {"required": False}},
                    )
                )

        elif f.rule in ("request.required_field_added", "request.field_became_required"):
            # location: requestBody.<nested...>.<field>
            parts = f.location.split(".")[1:]
            req_schema = _get_json_schema_node(new_op, direction="request")
            if req_schema and parts:
                parent = _navigate_schema_parent(req_schema, parts[:-1])
                prop = parts[-1]
                if parent:
                    req_list = parent.get("required")
                    if isinstance(req_list, list) and prop in req_list:
                        parent["required"] = [x for x in req_list if x != prop]
                    prop_schema = (parent.get("properties") or {}).get(prop)
                    if isinstance(prop_schema, dict) and "default" not in prop_schema:
                        prop_schema["default"] = _default_for_schema(prop_schema)
                    if isinstance(prop_schema, dict):
                        prop_schema["x-prenup-shim"] = "Optional for v1 callers via default fallback"
                    rcount += 1
                    repairs.append(
                        RepairSuggestion(
                            repair_id=f"REP-{rcount:03d}",
                            kind="optional_request_field_default",
                            method=f.method,
                            path=f.path,
                            finding_id=f.finding_id,
                            description=f"Make request field '{prop}' optional with default {prop_schema.get('default') if isinstance(prop_schema, dict) else None!r}.",
                            patch_summary=f"Removed '{prop}' from required and added compatibility default.",
                            spec_patch={"field": prop, "required": False, "default": prop_schema.get("default") if isinstance(prop_schema, dict) else None},
                        )
                    )

        elif f.rule == "request.field_removed":
            parts = f.location.split(".")[1:]
            req_schema = _get_json_schema_node(new_op, direction="request")
            if req_schema and parts:
                parent = _navigate_schema_parent(req_schema, parts[:-1])
                prop = parts[-1]
                if parent:
                    props = parent.setdefault("properties", {})
                    if prop not in props:
                        restored = copy.deepcopy(f.old_value) if isinstance(f.old_value, dict) else {"type": "string"}
                        restored["deprecated"] = True
                        restored["x-prenup-shim"] = "Accepted deprecated v1 request field alias"
                        props[prop] = restored
                        rcount += 1
                        repairs.append(
                            RepairSuggestion(
                                repair_id=f"REP-{rcount:03d}",
                                kind="accept_deprecated_request_field",
                                method=f.method,
                                path=f.path,
                                finding_id=f.finding_id,
                                description=f"Accept removed request field '{prop}' as deprecated optional alias.",
                                patch_summary=f"Restored '{prop}' in request schema with deprecated: true.",
                                spec_patch={"field": prop, "deprecated": True},
                            )
                        )

        elif f.rule in ("request.type_changed", "request.enum_removed", "request.enum_added", "request.nullable_removed"):
            parts = f.location.split(".")[1:]
            req_schema = _get_json_schema_node(new_op, direction="request")
            if req_schema and parts:
                target = _navigate_schema_parent(req_schema, parts)
                if target is not None:
                    if f.rule == "request.enum_removed" and isinstance(f.old_value, list):
                        cur_enum = list(target.get("enum") or [])
                        for v in f.old_value:
                            if v not in cur_enum:
                                cur_enum.append(v)
                        target["enum"] = cur_enum
                    elif f.rule == "request.enum_added":
                        target.pop("enum", None)
                    elif f.rule == "request.nullable_removed":
                        target["nullable"] = True
                    elif f.rule == "request.type_changed" and isinstance(f.old_value, str):
                        new_t = target.get("type")
                        target.pop("type", None)
                        target["oneOf"] = [{"type": new_t}, {"type": f.old_value}]
                    target["x-prenup-shim"] = "Widened request validation for v1 compatibility"
                    rcount += 1
                    repairs.append(
                        RepairSuggestion(
                            repair_id=f"REP-{rcount:03d}",
                            kind="widen_request_schema",
                            method=f.method,
                            path=f.path,
                            finding_id=f.finding_id,
                            description=f"Widen request constraint at {f.location} to remain backward-compatible.",
                            patch_summary=f"Widened {f.location} schema.",
                            spec_patch={"location": f.location, "rule": f.rule},
                        )
                    )

        elif f.rule == "response.status_removed":
            code = str(f.old_value)
            old_resps = old_op.get("responses") or {}
            new_resps = new_op.setdefault("responses", {})
            if code in old_resps and code not in new_resps:
                restored_resp = copy.deepcopy(old_resps[code])
                if isinstance(restored_resp, dict):
                    restored_resp["x-prenup-shim"] = "Restored v1 status code for compatibility"
                new_resps[code] = restored_resp
                rcount += 1
                repairs.append(
                    RepairSuggestion(
                        repair_id=f"REP-{rcount:03d}",
                        kind="restore_response_status",
                        method=f.method,
                        path=f.path,
                        finding_id=f.finding_id,
                        description=f"Restore response status {code} for v1 callers.",
                        patch_summary=f"Restored responses.{code} schema from v1.",
                        spec_patch={"status": code},
                    )
                )

        elif f.rule in ("response.field_removed", "response.field_became_optional"):
            # location: responses.<code>.<nested...>.<field>
            parts = f.location.split(".")
            if len(parts) >= 3:
                code = parts[1]
                field_parts = parts[2:]
                resp_schema = _get_json_schema_node(new_op, direction="response", status=code)
                if resp_schema and field_parts:
                    parent = _navigate_schema_parent(resp_schema, field_parts[:-1])
                    prop = field_parts[-1]
                    if parent:
                        props = parent.setdefault("properties", {})
                        if prop not in props:
                            restored = copy.deepcopy(f.old_value) if isinstance(f.old_value, dict) else {"type": "string"}
                            restored["deprecated"] = True
                            restored["x-prenup-shim"] = "Backfilled deprecated v1 response field"
                            props[prop] = restored
                        req_list = parent.setdefault("required", [])
                        if isinstance(req_list, list) and prop not in req_list:
                            req_list.append(prop)
                        rcount += 1
                        repairs.append(
                            RepairSuggestion(
                                repair_id=f"REP-{rcount:03d}",
                                kind="backfill_response_field",
                                method=f.method,
                                path=f.path,
                                finding_id=f.finding_id,
                                description=f"Restore & backfill response field '{prop}' on status {code}.",
                                patch_summary=f"Restored '{prop}' in responses.{code} properties & required.",
                                spec_patch={"status": code, "field": prop, "backfill": True},
                            )
                        )

    return repaired, repairs


def generate_regression_fixtures(old_spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Synthesize deterministic v1 client regression fixtures from the baseline OpenAPI spec."""
    fixtures: list[dict[str, Any]] = []
    idx = 0
    for path, pitem in (old_spec.get("paths") or {}).items():
        if not isinstance(pitem, dict):
            continue
        for method_l in ("get", "post", "put", "patch", "delete"):
            if method_l not in pitem:
                continue
            op = pitem[method_l]
            if not isinstance(op, dict):
                continue
            idx += 1
            req_path = path
            query_params: dict[str, str] = {}
            headers: dict[str, str] = {}

            all_params = list(pitem.get("parameters") or []) + list(op.get("parameters") or [])
            for p in all_params:
                if not isinstance(p, dict):
                    continue
                pname = str(p.get("name", ""))
                in_loc = str(p.get("in", "query"))
                val = str(_sample_value(p.get("schema") or {"type": "string"}, pname))
                if in_loc == "path":
                    req_path = req_path.replace("{" + pname + "}", urllib.parse.quote(val, safe=""))
                elif in_loc == "query" and p.get("required", False):
                    query_params[pname] = val
                elif in_loc == "header" and p.get("required", False):
                    headers[pname] = val

            if query_params:
                req_path = f"{req_path}?{urllib.parse.urlencode(query_params)}"

            req_schema = _get_json_schema_node(op, direction="request")
            body = _sample_value(req_schema, "body") if req_schema else None

            resps = op.get("responses") or {}
            expected_code = 200
            for code_str in sorted(str(k) for k in resps.keys()):
                if code_str.startswith("2") and code_str.isdigit():
                    expected_code = int(code_str)
                    break

            resp_schema = _get_json_schema_node(op, direction="response", status=str(expected_code))
            fixtures.append(
                {
                    "fixture_id": f"FIX-{idx:03d}",
                    "method": method_l.upper(),
                    "route": path,
                    "request_path": req_path,
                    "headers": headers,
                    "body": body,
                    "expected_status": expected_code,
                    "expected_response_schema": resp_schema or {},
                }
            )
    return fixtures


def _validate_response_against_schema(payload: Any, schema: dict[str, Any], prefix: str = "$") -> list[str]:
    if not schema:
        return []
    errors: list[str] = []
    expected_t = schema.get("type")
    if isinstance(expected_t, list):
        non_null = [t for t in expected_t if t != "null"]
        nullable = "null" in expected_t
        expected_t = non_null[0] if len(non_null) == 1 else None
    else:
        nullable = bool(schema.get("nullable", False))

    if payload is None:
        if not nullable and expected_t is not None:
            errors.append(f"{prefix}: expected {expected_t}, got null")
        return errors

    type_checks = {
        "string": lambda v: isinstance(v, str),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
        "array": lambda v: isinstance(v, list),
        "object": lambda v: isinstance(v, dict),
    }
    if expected_t in type_checks and not type_checks[expected_t](payload):
        errors.append(f"{prefix}: expected type '{expected_t}', got {type(payload).__name__}")
        return errors

    if isinstance(payload, dict):
        props = schema.get("properties") or {}
        req_fields = set(schema.get("required") or [])
        # For old-client regression, every required field (and documented non-optional v1 field) must exist
        for req_k in sorted(req_fields):
            if req_k not in payload:
                errors.append(f"{prefix}.{req_k}: missing required v1 response field")
        for prop, prop_schema in props.items():
            if prop in payload and isinstance(prop_schema, dict):
                errors.extend(_validate_response_against_schema(payload[prop], prop_schema, f"{prefix}.{prop}"))

    if isinstance(payload, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(payload[:5]):
            errors.extend(_validate_response_against_schema(item, schema["items"], f"{prefix}[{i}]"))

    return errors


def verify_fixtures(
    base_url: str,
    fixtures: list[dict[str, Any]],
    *,
    timeout: float = 5.0,
) -> list[VerificationResult]:
    """Replay old-client regression fixtures against a live/ephemeral HTTP server and verify responses."""
    results: list[VerificationResult] = []
    base = base_url.rstrip("/")

    for fx in fixtures:
        fid = str(fx.get("fixture_id", "FIX-000"))
        method = str(fx.get("method", "GET")).upper()
        req_path = str(fx.get("request_path", "/"))
        route = str(fx.get("route", req_path))
        expected_status = int(fx.get("expected_status", 200))
        headers = dict(fx.get("headers") or {})
        body = fx.get("body")
        resp_schema = fx.get("expected_response_schema") or {}

        data_bytes: bytes | None = None
        if body is not None:
            data_bytes = json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")

        url = f"{base}{req_path}"
        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        parsed_base = urllib.parse.urlparse(base)
        if parsed_base.hostname in ("127.0.0.1", "localhost", "::1"):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        else:
            opener = urllib.request.build_opener()

        actual_status: int | None = None
        raw_resp = ""
        try:
            with opener.open(req, timeout=timeout) as resp:
                actual_status = int(resp.status)
                raw_resp = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as err:
            actual_status = int(err.code)
            raw_resp = err.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, OSError) as err:
            results.append(
                VerificationResult(
                    fixture_id=fid,
                    method=method,
                    path=route,
                    expected_status=expected_status,
                    actual_status=None,
                    passed=False,
                    detail=f"Connection error calling {url}: {err}",
                    response_errors=[str(err)],
                )
            )
            continue

        resp_errors: list[str] = []
        if actual_status != expected_status:
            resp_errors.append(f"Expected HTTP {expected_status}, got {actual_status}")

        if resp_schema and actual_status is not None and 200 <= actual_status < 300:
            try:
                parsed_json = json.loads(raw_resp) if raw_resp.strip() else None
            except json.JSONDecodeError as err:
                resp_errors.append(f"Response body is not valid JSON: {err}")
                parsed_json = None
            if parsed_json is not None:
                resp_errors.extend(_validate_response_against_schema(parsed_json, resp_schema))

        passed = len(resp_errors) == 0
        detail = (
            f"HTTP {actual_status} matched v1 contract"
            if passed
            else f"HTTP {actual_status}: " + "; ".join(resp_errors[:3])
        )
        results.append(
            VerificationResult(
                fixture_id=fid,
                method=method,
                path=route,
                expected_status=expected_status,
                actual_status=actual_status,
                passed=passed,
                detail=detail,
                response_errors=resp_errors,
            )
        )

    return results
