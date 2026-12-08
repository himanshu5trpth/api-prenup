"""OpenAPI 3.0/3.1 contract diff engine with optional oasdiff CLI enrichment."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .models import BreakageFinding

HTTP_METHODS = ("get", "post", "put", "patch", "delete", "options", "head", "trace")


def _norm_type(schema: dict[str, Any]) -> tuple[str | None, bool]:
    """Normalize OpenAPI 3.0 type+nullable and OpenAPI 3.1 type list into (base_type, nullable)."""
    raw_type = schema.get("type")
    nullable = bool(schema.get("nullable", False))
    if isinstance(raw_type, list):
        non_null = [t for t in raw_type if t != "null"]
        if "null" in raw_type:
            nullable = True
        return (non_null[0] if len(non_null) == 1 else ("|".join(sorted(non_null)) if non_null else None)), nullable
    return (str(raw_type) if raw_type is not None else None), nullable


def _compatible_type_change(old_t: str | None, new_t: str | None, *, direction: str) -> bool:
    if old_t is None or new_t is None or old_t == new_t:
        return True
    # integer -> number in request is widening (safe for request), narrowing in response
    if direction == "request" and old_t == "integer" and new_t == "number":
        return True
    return False


def _merge_parameters(path_item: dict[str, Any], op: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for source in (path_item.get("parameters") or [], op.get("parameters") or []):
        if not isinstance(source, list):
            continue
        for p in source:
            if isinstance(p, dict) and p.get("name") and p.get("in"):
                merged[(str(p["in"]), str(p["name"]))] = p
    return merged


def _make_id(counter: list[int]) -> str:
    counter[0] += 1
    return f"PRN-{counter[0]:03d}"


def _compare_schema_constraints(
    old_schema: dict[str, Any],
    new_schema: dict[str, Any],
    *,
    method: str,
    path: str,
    location: str,
    direction: str,
    counter: list[int],
    findings: list[BreakageFinding],
) -> None:
    """Compare primitive type, format, enum, nullability, and numeric/string bounds."""
    old_t, old_null = _norm_type(old_schema)
    new_t, new_null = _norm_type(new_schema)

    if not _compatible_type_change(old_t, new_t, direction=direction):
        findings.append(
            BreakageFinding(
                finding_id=_make_id(counter),
                rule=f"{direction}.type_changed",
                category="CONFIRMED_BREAKING",
                severity="high",
                method=method,
                path=path,
                location=location,
                summary=f"Type changed from '{old_t}' to '{new_t}' at {location}",
                detail=f"Existing clients serialize or parse '{old_t}', which breaks against '{new_t}'.",
                old_value=old_t,
                new_value=new_t,
                mitigation=f"Accept '{old_t}' via oneOf or restore '{old_t}' at {location}.",
            )
        )

    old_fmt = old_schema.get("format")
    new_fmt = new_schema.get("format")
    if direction == "request" and new_fmt and old_fmt != new_fmt:
        findings.append(
            BreakageFinding(
                finding_id=_make_id(counter),
                rule="request.format_narrowed",
                category="CONDITIONALLY_BREAKING",
                severity="medium",
                method=method,
                path=path,
                location=location,
                summary=f"Request format tightened from {old_fmt!r} to {new_fmt!r} at {location}",
                detail="Old client payloads that were valid previously may fail stricter format validation.",
                old_value=old_fmt,
                new_value=new_fmt,
                mitigation=f"Allow legacy format alongside '{new_fmt}' or document fallback parsing.",
            )
        )

    if direction == "request" and old_null and not new_null:
        findings.append(
            BreakageFinding(
                finding_id=_make_id(counter),
                rule="request.nullable_removed",
                category="CONFIRMED_BREAKING",
                severity="high",
                method=method,
                path=path,
                location=location,
                summary=f"Field at {location} is no longer nullable",
                detail="Clients sending null will now fail validation.",
                old_value=True,
                new_value=False,
                mitigation="Keep nullable: true and coerce null to a server default.",
            )
        )
    elif direction == "response" and not old_null and new_null:
        findings.append(
            BreakageFinding(
                finding_id=_make_id(counter),
                rule="response.became_nullable",
                category="CONDITIONALLY_BREAKING",
                severity="medium",
                method=method,
                path=path,
                location=location,
                summary=f"Response field at {location} became nullable",
                detail="Typed clients expecting a non-null value may throw null-pointer/type errors.",
                old_value=False,
                new_value=True,
                mitigation="Backfill a non-null default for v1 clients.",
            )
        )

    old_enum = old_schema.get("enum")
    new_enum = new_schema.get("enum")
    if isinstance(old_enum, list) and isinstance(new_enum, list):
        removed_vals = [v for v in old_enum if v not in new_enum]
        added_vals = [v for v in new_enum if v not in old_enum]
        if direction == "request" and removed_vals:
            findings.append(
                BreakageFinding(
                    finding_id=_make_id(counter),
                    rule="request.enum_removed",
                    category="CONFIRMED_BREAKING",
                    severity="high",
                    method=method,
                    path=path,
                    location=location,
                    summary=f"Request enum value(s) removed at {location}: {removed_vals}",
                    detail="Old clients sending removed enum values will receive 400/422 errors.",
                    old_value=old_enum,
                    new_value=new_enum,
                    mitigation=f"Restore deprecated enum values {removed_vals} and map them server-side.",
                )
            )
        if direction == "response" and added_vals:
            findings.append(
                BreakageFinding(
                    finding_id=_make_id(counter),
                    rule="response.enum_expanded",
                    category="CONDITIONALLY_BREAKING",
                    severity="medium",
                    method=method,
                    path=path,
                    location=location,
                    summary=f"Response enum expanded at {location}: added {added_vals}",
                    detail="Exhaustive switch/enum decoders in old clients can fail on unexpected values.",
                    old_value=old_enum,
                    new_value=new_enum,
                    mitigation="Restrict new enum variants behind an opt-in header or API version.",
                )
            )
    elif direction == "request" and old_enum is None and isinstance(new_enum, list):
        findings.append(
            BreakageFinding(
                finding_id=_make_id(counter),
                rule="request.enum_added",
                category="CONFIRMED_BREAKING",
                severity="high",
                method=method,
                path=path,
                location=location,
                summary=f"Unrestricted field narrowed to enum {new_enum} at {location}",
                detail="Values outside the newly introduced enum will be rejected.",
                old_value=None,
                new_value=new_enum,
                mitigation="Keep arbitrary strings accepted or normalize legacy values.",
            )
        )

    if direction == "request":
        for bound_key in ("minimum", "minLength", "minItems"):
            ov = old_schema.get(bound_key)
            nv = new_schema.get(bound_key)
            if isinstance(nv, (int, float)) and (ov is None or nv > ov):
                findings.append(
                    BreakageFinding(
                        finding_id=_make_id(counter),
                        rule=f"request.{bound_key}_tightened",
                        category="CONDITIONALLY_BREAKING",
                        severity="medium",
                        method=method,
                        path=path,
                        location=location,
                        summary=f"Constraint {bound_key} tightened ({ov} -> {nv}) at {location}",
                        detail="Previously valid edge values may now fail validation.",
                        old_value=ov,
                        new_value=nv,
                        mitigation=f"Keep {bound_key} <= {ov if ov is not None else nv} for existing clients.",
                    )
                )
        for bound_key in ("maximum", "maxLength", "maxItems"):
            ov = old_schema.get(bound_key)
            nv = new_schema.get(bound_key)
            if isinstance(nv, (int, float)) and (ov is None or nv < ov):
                findings.append(
                    BreakageFinding(
                        finding_id=_make_id(counter),
                        rule=f"request.{bound_key}_tightened",
                        category="CONDITIONALLY_BREAKING",
                        severity="medium",
                        method=method,
                        path=path,
                        location=location,
                        summary=f"Constraint {bound_key} lowered ({ov} -> {nv}) at {location}",
                        detail="Previously accepted larger payloads may now fail validation.",
                        old_value=ov,
                        new_value=nv,
                        mitigation=f"Restore {bound_key} >= {ov if ov is not None else nv}.",
                    )
                )


def _compare_object_schemas(
    old_schema: dict[str, Any],
    new_schema: dict[str, Any],
    *,
    method: str,
    path: str,
    prefix: str,
    direction: str,
    counter: list[int],
    findings: list[BreakageFinding],
    depth: int = 0,
) -> None:
    if depth > 6:
        return

    _compare_schema_constraints(
        old_schema,
        new_schema,
        method=method,
        path=path,
        location=prefix,
        direction=direction,
        counter=counter,
        findings=findings,
    )

    old_props = old_schema.get("properties") if isinstance(old_schema.get("properties"), dict) else {}
    new_props = new_schema.get("properties") if isinstance(new_schema.get("properties"), dict) else {}
    old_req = set(old_schema.get("required") or [])
    new_req = set(new_schema.get("required") or [])

    if old_props or new_props:
        for prop, old_p_schema in old_props.items():
            loc = f"{prefix}.{prop}"
            if prop not in new_props:
                if direction == "response":
                    findings.append(
                        BreakageFinding(
                            finding_id=_make_id(counter),
                            rule="response.field_removed",
                            category="CONFIRMED_BREAKING",
                            severity="high",
                            method=method,
                            path=path,
                            location=loc,
                            summary=f"Response field '{prop}' removed from {prefix}",
                            detail="Existing clients reading this field from the response JSON will crash or read undefined.",
                            old_value=old_p_schema,
                            new_value=None,
                            mitigation=f"Restore response field '{prop}' (backfilled or deprecated) for v1 clients.",
                        )
                    )
                else:
                    strict_add = new_schema.get("additionalProperties") is False
                    findings.append(
                        BreakageFinding(
                            finding_id=_make_id(counter),
                            rule="request.field_removed",
                            category="CONFIRMED_BREAKING" if strict_add else "CONDITIONALLY_BREAKING",
                            severity="high" if strict_add else "medium",
                            method=method,
                            path=path,
                            location=loc,
                            summary=f"Request field '{prop}' removed from {prefix}",
                            detail=(
                                "additionalProperties=false will reject old payloads containing this field."
                                if strict_add
                                else "Old clients still send this field; server ignores or rejects it if strict."
                            ),
                            old_value=old_p_schema,
                            new_value=None,
                            mitigation=f"Accept '{prop}' as a deprecated optional alias.",
                        )
                    )
                continue

            new_p_schema = new_props[prop]
            if direction == "request" and prop not in old_req and prop in new_req:
                has_default = isinstance(new_p_schema, dict) and "default" in new_p_schema
                findings.append(
                    BreakageFinding(
                        finding_id=_make_id(counter),
                        rule="request.field_became_required",
                        category="CONDITIONALLY_BREAKING" if has_default else "CONFIRMED_BREAKING",
                        severity="medium" if has_default else "high",
                        method=method,
                        path=path,
                        location=loc,
                        summary=f"Optional request field '{prop}' became required",
                        detail="Old clients omitting this field will fail request validation.",
                        old_value="optional",
                        new_value="required",
                        mitigation=f"Keep '{prop}' optional with a server-side default.",
                    )
                )
            elif direction == "response" and prop in old_req and prop not in new_req:
                findings.append(
                    BreakageFinding(
                        finding_id=_make_id(counter),
                        rule="response.field_became_optional",
                        category="CONDITIONALLY_BREAKING",
                        severity="medium",
                        method=method,
                        path=path,
                        location=loc,
                        summary=f"Guaranteed response field '{prop}' became optional",
                        detail="Old clients assuming this field is always present may fail when omitted.",
                        old_value="required",
                        new_value="optional",
                        mitigation=f"Always populate '{prop}' in responses for legacy clients.",
                    )
                )

            if isinstance(old_p_schema, dict) and isinstance(new_p_schema, dict):
                _compare_object_schemas(
                    old_p_schema,
                    new_p_schema,
                    method=method,
                    path=path,
                    prefix=loc,
                    direction=direction,
                    counter=counter,
                    findings=findings,
                    depth=depth + 1,
                )

        for prop, new_p_schema in new_props.items():
            if prop in old_props:
                continue
            loc = f"{prefix}.{prop}"
            if direction == "request":
                if prop in new_req:
                    has_default = isinstance(new_p_schema, dict) and "default" in new_p_schema
                    findings.append(
                        BreakageFinding(
                            finding_id=_make_id(counter),
                            rule="request.required_field_added",
                            category="CONDITIONALLY_BREAKING" if has_default else "CONFIRMED_BREAKING",
                            severity="medium" if has_default else "high",
                            method=method,
                            path=path,
                            location=loc,
                            summary=f"New required request field '{prop}' added to {prefix}",
                            detail="Old clients do not send this field and will get HTTP 400/422.",
                            old_value=None,
                            new_value=new_p_schema,
                            mitigation=f"Make '{prop}' optional with a default value in v2.",
                        )
                    )
                else:
                    findings.append(
                        BreakageFinding(
                            finding_id=_make_id(counter),
                            rule="request.optional_field_added",
                            category="ADDITIVE_SAFE",
                            severity="info",
                            method=method,
                            path=path,
                            location=loc,
                            summary=f"New optional request field '{prop}' added",
                            detail="Backward-compatible additive request field.",
                            old_value=None,
                            new_value=new_p_schema,
                        )
                    )
            else:
                findings.append(
                    BreakageFinding(
                        finding_id=_make_id(counter),
                        rule="response.field_added",
                        category="ADDITIVE_SAFE",
                        severity="info",
                        method=method,
                        path=path,
                        location=loc,
                        summary=f"New additive response field '{prop}' added",
                        detail="Additive response field; safe unless client forbids extra properties.",
                        old_value=None,
                        new_value=new_p_schema,
                    )
                )

    old_items = old_schema.get("items")
    new_items = new_schema.get("items")
    if isinstance(old_items, dict) and isinstance(new_items, dict):
        _compare_object_schemas(
            old_items,
            new_items,
            method=method,
            path=path,
            prefix=f"{prefix}[]",
            direction=direction,
            counter=counter,
            findings=findings,
            depth=depth + 1,
        )


def diff_specs(old_spec: dict[str, Any], new_spec: dict[str, Any]) -> list[BreakageFinding]:
    """Compare baseline old_spec against candidate new_spec and return ordered findings."""
    findings: list[BreakageFinding] = []
    counter = [0]

    old_paths = old_spec.get("paths") or {}
    new_paths = new_spec.get("paths") or {}

    for path, old_path_item in old_paths.items():
        if not isinstance(old_path_item, dict):
            continue
        if path not in new_paths:
            for m in HTTP_METHODS:
                if m in old_path_item:
                    findings.append(
                        BreakageFinding(
                            finding_id=_make_id(counter),
                            rule="route.removed",
                            category="CONFIRMED_BREAKING",
                            severity="high",
                            method=m.upper(),
                            path=path,
                            location=f"paths.{path}.{m}",
                            summary=f"Endpoint {m.upper()} {path} was removed",
                            detail="All existing callers hitting this route will receive 404 Not Found.",
                            old_value=path,
                            new_value=None,
                            mitigation=f"Keep {m.upper()} {path} as a deprecated compatibility route alias.",
                        )
                    )
            continue

        new_path_item = new_paths[path]
        if not isinstance(new_path_item, dict):
            continue

        for m in HTTP_METHODS:
            if m not in old_path_item:
                continue
            method = m.upper()
            old_op = old_path_item[m]
            if m not in new_path_item:
                findings.append(
                    BreakageFinding(
                        finding_id=_make_id(counter),
                        rule="method.removed",
                        category="CONFIRMED_BREAKING",
                        severity="high",
                        method=method,
                        path=path,
                        location=f"paths.{path}.{m}",
                        summary=f"Method {method} removed on {path}",
                        detail="Callers using this HTTP method will receive 405 Method Not Allowed.",
                        old_value=method,
                        new_value=None,
                        mitigation=f"Restore {method} handler on {path} marked deprecated: true.",
                    )
                )
                continue

            new_op = new_path_item[m]
            if not isinstance(old_op, dict) or not isinstance(new_op, dict):
                continue

            # 1. Parameters
            old_params = _merge_parameters(old_path_item, old_op)
            new_params = _merge_parameters(new_path_item, new_op)

            removed_keys = [k for k in old_params if k not in new_params]
            added_keys = [k for k in new_params if k not in old_params]

            for in_loc, pname in removed_keys:
                same_in_added = [ak for ak in added_keys if ak[0] == in_loc and new_params[ak].get("required", False)]
                rename_hint = f" (possibly renamed to '{same_in_added[0][1]}')" if same_in_added else ""
                findings.append(
                    BreakageFinding(
                        finding_id=_make_id(counter),
                        rule="parameter.removed",
                        category="CONFIRMED_BREAKING",
                        severity="high",
                        method=method,
                        path=path,
                        location=f"parameters.{in_loc}.{pname}",
                        summary=f"{in_loc.title()} parameter '{pname}' removed{rename_hint}",
                        detail=f"Clients sending {in_loc} parameter '{pname}' will fail or lose behavior.",
                        old_value=old_params[(in_loc, pname)],
                        new_value=None,
                        mitigation=f"Accept deprecated {in_loc} parameter '{pname}' as an alias.",
                    )
                )

            for (in_loc, pname), new_p in new_params.items():
                if (in_loc, pname) not in old_params:
                    is_req = bool(new_p.get("required", False)) or in_loc == "path"
                    has_default = isinstance(new_p.get("schema"), dict) and "default" in new_p["schema"]
                    if is_req:
                        findings.append(
                            BreakageFinding(
                                finding_id=_make_id(counter),
                                rule="parameter.required_added",
                                category="CONDITIONALLY_BREAKING" if has_default else "CONFIRMED_BREAKING",
                                severity="medium" if has_default else "high",
                                method=method,
                                path=path,
                                location=f"parameters.{in_loc}.{pname}",
                                summary=f"New required {in_loc} parameter '{pname}' added",
                                detail=f"Old clients omit {in_loc} parameter '{pname}' and will be rejected.",
                                old_value=None,
                                new_value=new_p,
                                mitigation=f"Make '{pname}' optional with a server default.",
                            )
                        )
                    else:
                        findings.append(
                            BreakageFinding(
                                finding_id=_make_id(counter),
                                rule="parameter.optional_added",
                                category="ADDITIVE_SAFE",
                                severity="info",
                                method=method,
                                path=path,
                                location=f"parameters.{in_loc}.{pname}",
                                summary=f"Optional {in_loc} parameter '{pname}' added",
                                detail="Backward-compatible additive parameter.",
                                old_value=None,
                                new_value=new_p,
                            )
                        )
                    continue

                old_p = old_params[(in_loc, pname)]
                if not old_p.get("required", False) and new_p.get("required", False):
                    findings.append(
                        BreakageFinding(
                            finding_id=_make_id(counter),
                            rule="parameter.became_required",
                            category="CONFIRMED_BREAKING",
                            severity="high",
                            method=method,
                            path=path,
                            location=f"parameters.{in_loc}.{pname}",
                            summary=f"Optional {in_loc} parameter '{pname}' became required",
                            detail="Existing clients that omit this parameter will now fail.",
                            old_value=False,
                            new_value=True,
                            mitigation=f"Restore required: false on '{pname}'.",
                        )
                    )
                _compare_schema_constraints(
                    old_p.get("schema") or {},
                    new_p.get("schema") or {},
                    method=method,
                    path=path,
                    location=f"parameters.{in_loc}.{pname}",
                    direction="request",
                    counter=counter,
                    findings=findings,
                )

            # 2. RequestBody
            old_rb = old_op.get("requestBody") or {}
            new_rb = new_op.get("requestBody") or {}
            if not old_rb and new_rb and new_rb.get("required", False):
                findings.append(
                    BreakageFinding(
                        finding_id=_make_id(counter),
                        rule="requestBody.required_added",
                        category="CONFIRMED_BREAKING",
                        severity="high",
                        method=method,
                        path=path,
                        location="requestBody",
                        summary="New required requestBody added where none existed",
                        detail="Old callers send no request body and will fail validation.",
                        old_value=None,
                        new_value="required",
                        mitigation="Make requestBody optional with defaults.",
                    )
                )
            elif old_rb and new_rb:
                if not old_rb.get("required", False) and new_rb.get("required", False):
                    findings.append(
                        BreakageFinding(
                            finding_id=_make_id(counter),
                            rule="requestBody.became_required",
                            category="CONFIRMED_BREAKING",
                            severity="high",
                            method=method,
                            path=path,
                            location="requestBody.required",
                            summary="Optional requestBody became required",
                            detail="Old clients sending empty bodies will be rejected.",
                            old_value=False,
                            new_value=True,
                            mitigation="Keep requestBody optional.",
                        )
                    )
                old_content = old_rb.get("content") or {}
                new_content = new_rb.get("content") or {}
                for ctype, old_media in old_content.items():
                    if ctype not in new_content:
                        findings.append(
                            BreakageFinding(
                                finding_id=_make_id(counter),
                                rule="requestBody.content_type_removed",
                                category="CONFIRMED_BREAKING",
                                severity="high",
                                method=method,
                                path=path,
                                location=f"requestBody.{ctype}",
                                summary=f"Request content-type '{ctype}' removed",
                                detail="Clients sending this Content-Type will receive 415 Unsupported Media Type.",
                                old_value=ctype,
                                new_value=list(new_content.keys()),
                                mitigation=f"Continue accepting '{ctype}'.",
                            )
                        )
                        continue
                    old_s = (old_media or {}).get("schema") or {}
                    new_s = (new_content[ctype] or {}).get("schema") or {}
                    _compare_object_schemas(
                        old_s,
                        new_s,
                        method=method,
                        path=path,
                        prefix="requestBody",
                        direction="request",
                        counter=counter,
                        findings=findings,
                    )

            # 3. Responses
            old_resps = old_op.get("responses") or {}
            new_resps = new_op.get("responses") or {}
            for code, old_r in old_resps.items():
                code_s = str(code)
                if code_s not in new_resps:
                    is_success = code_s.startswith("2")
                    findings.append(
                        BreakageFinding(
                            finding_id=_make_id(counter),
                            rule="response.status_removed",
                            category="CONFIRMED_BREAKING" if is_success else "CONDITIONALLY_BREAKING",
                            severity="high" if is_success else "medium",
                            method=method,
                            path=path,
                            location=f"responses.{code_s}",
                            summary=f"Response status {code_s} removed",
                            detail=f"Clients checking `resp.status == {code_s}` will fail.",
                            old_value=code_s,
                            new_value=list(new_resps.keys()),
                            mitigation=f"Restore status {code_s} for v1 callers or document compatibility mapping.",
                        )
                    )
                    continue
                new_r = new_resps[code_s]
                old_rc = (old_r or {}).get("content") or {}
                new_rc = (new_r or {}).get("content") or {}
                for ctype, old_media in old_rc.items():
                    if ctype not in new_rc:
                        findings.append(
                            BreakageFinding(
                                finding_id=_make_id(counter),
                                rule="response.content_type_removed",
                                category="CONFIRMED_BREAKING",
                                severity="high",
                                method=method,
                                path=path,
                                location=f"responses.{code_s}.{ctype}",
                                summary=f"Response content-type '{ctype}' removed on status {code_s}",
                                detail="Clients decoding this media type will fail.",
                                old_value=ctype,
                                new_value=list(new_rc.keys()),
                                mitigation=f"Continue returning '{ctype}' on status {code_s}.",
                            )
                        )
                        continue
                    old_s = (old_media or {}).get("schema") or {}
                    new_s = (new_rc[ctype] or {}).get("schema") or {}
                    _compare_object_schemas(
                        old_s,
                        new_s,
                        method=method,
                        path=path,
                        prefix=f"responses.{code_s}",
                        direction="response",
                        counter=counter,
                        findings=findings,
                    )

    # Check newly added routes/methods
    for path, new_path_item in new_paths.items():
        if not isinstance(new_path_item, dict):
            continue
        old_path_item = old_paths.get(path) if isinstance(old_paths.get(path), dict) else {}
        for m in HTTP_METHODS:
            if m in new_path_item and m not in old_path_item:
                findings.append(
                    BreakageFinding(
                        finding_id=_make_id(counter),
                        rule="route.added",
                        category="ADDITIVE_SAFE",
                        severity="info",
                        method=m.upper(),
                        path=path,
                        location=f"paths.{path}.{m}",
                        summary=f"New endpoint {m.upper()} {path} added",
                        detail="Additive route; existing callers are unaffected.",
                        old_value=None,
                        new_value=path,
                    )
                )

    return findings


def run_optional_oasdiff(old_file: Path, new_file: Path) -> dict[str, Any] | None:
    """Optionally invoke `oasdiff` CLI when installed on PATH for cross-check metadata."""
    oasdiff_bin = shutil.which("oasdiff")
    if not oasdiff_bin or not old_file.is_file() or not new_file.is_file():
        return None
    if old_file.suffix.lower() == ".py" or new_file.suffix.lower() == ".py":
        return None
    try:
        proc = subprocess.run(
            [oasdiff_bin, "breaking", str(old_file), str(new_file), "--format", "json"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        parsed = None
        if proc.stdout.strip().startswith(("[", "{")):
            try:
                parsed = json.loads(proc.stdout)
            except json.JSONDecodeError:
                parsed = None
        return {
            "installed": True,
            "returncode": proc.returncode,
            "count": len(parsed) if isinstance(parsed, list) else (len(parsed.get("changes", [])) if isinstance(parsed, dict) else 0),
        }
    except (OSError, subprocess.SubprocessError):
        return None
