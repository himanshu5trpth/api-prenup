"""Static and heuristic client call-site scanner for Python (requests/httpx/urllib) and TS/JS (fetch/axios)."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .models import BreakageFinding, ClientImpact

HTTP_VERBS = {"get", "post", "put", "patch", "delete", "head", "options"}


def _normalize_url_to_path(raw_url: str) -> tuple[str, bool]:
    """Extract normalized route path from URL/template and flag whether route segments are dynamic."""
    s = raw_url.strip()
    is_dynamic = False

    # Collapse base URL placeholders like ${BASE_URL}/v1/checkout or {base_url}/v1/checkout
    s_clean = re.sub(r"^(?:\$\{[A-Za-z0-9_.]+\}|\{[A-Za-z0-9_.]+\})", "", s)
    if s_clean != s and not s_clean.startswith("/"):
        # e.g. ${endpointVar} alone
        return s, True

    if s_clean.startswith(("http://", "https://")):
        parsed = urlparse(s_clean)
        path = parsed.path or "/"
    else:
        path = s_clean.split("?", 1)[0]

    if not path.startswith("/"):
        if "/" in path:
            path = "/" + path.split("/", 1)[1]
        else:
            return path, True

    # Detect dynamic interpolation in path segments
    # Note: ${id} or {order_id} as a single parameter segment matching OpenAPI {param} can still match,
    # whereas multi-segment / leading-segment variables like /{resource}/... or non-matching template vars are dynamic.
    if re.search(r"\$\{[^}]+\}|\{[A-Za-z0-9_]+\}", path):
        # Convert ${var} -> {var}
        path = re.sub(r"\$\{([^}]+)\}", r"{\1}", path)
        # If the first non-empty segment itself is a variable or contains function calls, mark dynamic
        parts = [p for p in path.split("/") if p]
        if any("(" in p or "[" in p or " " in p or "?" in p for p in parts):
            is_dynamic = True
        elif parts and parts[0].startswith("{") and parts[0].endswith("}"):
            is_dynamic = True
        elif len(parts) >= 2 and parts[-1].startswith("{") and parts[-2].startswith("{"):
            is_dynamic = True

    return path, is_dynamic


def _match_route(
    raw_url: str,
    method: str,
    routes: list[tuple[str, str]],
    *,
    force_dynamic: bool = False,
) -> tuple[str, str]:
    """Match a client URL + HTTP method against OpenAPI routes and return (matched_route, confidence)."""
    norm_path, has_dynamic = _normalize_url_to_path(raw_url)
    method_u = method.upper()
    is_dyn = force_dynamic or has_dynamic

    # Exact path match first
    for r_method, r_path in routes:
        if r_path == norm_path and (method_u == "ANY" or r_method == method_u):
            return f"{r_method} {r_path}", ("SUSPECTED_DYNAMIC" if force_dynamic else "CONFIRMED_STATIC")

    # Template segment match (e.g., /v1/orders/{orderId} vs /v1/orders/{id})
    norm_parts = [p for p in norm_path.split("/") if p]
    for r_method, r_path in routes:
        if method_u != "ANY" and r_method != method_u:
            continue
        r_parts = [p for p in r_path.split("/") if p]
        if len(norm_parts) != len(r_parts):
            continue
        matched = True
        used_template_wildcard = False
        for np, rp in zip(norm_parts, r_parts):
            if np == rp:
                continue
            if rp.startswith("{") and rp.endswith("}"):
                continue
            if np.startswith("{") and np.endswith("}"):
                # Client plugged a variable into a literal OpenAPI path segment (e.g. /v1/{kind})
                used_template_wildcard = True
                continue
            matched = False
            break
        if matched:
            conf = "SUSPECTED_DYNAMIC" if (is_dyn or used_template_wildcard) else "CONFIRMED_STATIC"
            return f"{r_method} {r_path}", conf

    # Fallback partial prefix match for dynamic URLs (e.g. /v1/${endpoint})
    literal_prefix = norm_path.split("{", 1)[0].rstrip("/")
    if literal_prefix and literal_prefix != "/":
        for r_method, r_path in routes:
            if (method_u == "ANY" or r_method == method_u) and r_path.startswith(literal_prefix):
                return f"{r_method} {r_path}", "SUSPECTED_DYNAMIC"

    # Match any route on same method when completely dynamic expression
    if is_dyn:
        return f"{method_u} {norm_path}", "SUSPECTED_DYNAMIC"
    return "", "CONFIRMED_STATIC"


def _eval_py_expr(node: ast.AST | None, env: dict[str, str]) -> tuple[str, bool]:
    """Evaluate a Python AST string/f-string expression into (template_str, is_dynamic)."""
    if node is None:
        return "", True
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, False
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id], False
        return f"{{{node.id}}}", True
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for val in node.values:
            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                parts.append(val.value)
            elif isinstance(val, ast.FormattedValue):
                sub, _ = _eval_py_expr(val.value, env)
                if isinstance(val.value, ast.Name) and val.value.id in env:
                    parts.append(sub)
                else:
                    parts.append(sub if sub.startswith("{") else f"{{{sub}}}")
        return "".join(parts), False
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left_s, l_dyn = _eval_py_expr(node.left, env)
        right_s, r_dyn = _eval_py_expr(node.right, env)
        return left_s + right_s, (l_dyn and not right_s.startswith("/")) or r_dyn
    return "{dynamic_url}", True


def _extract_dict_keys(node: ast.AST | None) -> list[str]:
    if isinstance(node, ast.Dict):
        keys: list[str] = []
        for k in node.keys:
            if isinstance(k, ast.Constant) and isinstance(k.value, str):
                keys.append(k.value)
        return keys
    return []


def _scan_python_file(
    file_path: Path,
    rel_name: str,
    routes: list[tuple[str, str]],
) -> list[ClientImpact]:
    text = file_path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(text, filename=rel_name)
    except SyntaxError:
        return []

    lines = text.splitlines()
    env: dict[str, str] = {}
    for stmt in ast.walk(tree):
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            val, is_dyn = _eval_py_expr(stmt.value, env)
            if not is_dyn:
                env[stmt.targets[0].id] = val

    impacts: list[ClientImpact] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue

        client_kind = ""
        method = ""
        url_node: ast.AST | None = None
        payload_keys: list[str] = []

        if isinstance(node.func, ast.Attribute):
            attr = node.func.attr.lower()
            recv = node.func.value
            recv_name = recv.id if isinstance(recv, ast.Name) else ""
            if recv_name in ("requests", "httpx") or attr in HTTP_VERBS or attr == "request":
                if recv_name == "requests":
                    client_kind = "requests"
                elif recv_name == "httpx":
                    client_kind = "httpx"
                elif recv_name in ("client", "session", "http", "api"):
                    client_kind = "httpx"
                elif attr == "urlopen" or (isinstance(recv, ast.Attribute) and recv.attr == "request"):
                    client_kind = "urllib"
                else:
                    continue

                if attr in HTTP_VERBS and node.args:
                    method = attr.upper()
                    url_node = node.args[0]
                elif attr == "request" and len(node.args) >= 2:
                    m_val, m_dyn = _eval_py_expr(node.args[0], env)
                    method = "ANY" if m_dyn else m_val.upper()
                    url_node = node.args[1]
                elif attr == "urlopen" and node.args:
                    url_node = node.args[0]
                    method = "GET"
                elif attr == "request" and node.keywords:
                    for kw in node.keywords:
                        if kw.arg == "url":
                            url_node = kw.value
                        elif kw.arg == "method":
                            mv, md = _eval_py_expr(kw.value, env)
                            method = "ANY" if md else mv.upper()
                else:
                    continue
        elif isinstance(node.func, ast.Attribute) and node.func.attr == "Request":
            client_kind = "urllib"
            url_node = node.args[0] if node.args else None
            method = "GET"
        elif isinstance(node.func, ast.Name) and node.func.id == "Request":
            client_kind = "urllib"
            url_node = node.args[0] if node.args else None
            method = "GET"

        if not client_kind or url_node is None:
            continue

        # Handle urllib.request.urlopen(urllib.request.Request(url, method="POST"))
        if isinstance(url_node, ast.Call):
            if (isinstance(url_node.func, ast.Attribute) and url_node.func.attr == "Request") or (
                isinstance(url_node.func, ast.Name) and url_node.func.id == "Request"
            ):
                for kw in url_node.keywords:
                    if kw.arg == "method":
                        mv, md = _eval_py_expr(kw.value, env)
                        method = "ANY" if md else mv.upper()
                url_node = url_node.args[0] if url_node.args else None

        if url_node is None:
            continue

        for kw in node.keywords:
            if kw.arg in ("json", "data", "params"):
                payload_keys.extend(_extract_dict_keys(kw.value))
            elif kw.arg == "url" and url_node is None:
                url_node = kw.value

        raw_url, expr_dyn = _eval_py_expr(url_node, env)
        matched_route, confidence = _match_route(raw_url, method or "GET", routes, force_dynamic=expr_dyn)
        if not matched_route and confidence != "SUSPECTED_DYNAMIC":
            continue

        lineno = getattr(node, "lineno", 1)
        snippet = lines[lineno - 1].strip() if 0 < lineno <= len(lines) else ""
        impacts.append(
            ClientImpact(
                file=rel_name,
                line=lineno,
                language="python",
                client_kind=client_kind,
                method=method or "GET",
                raw_url=raw_url,
                matched_route=matched_route,
                confidence=confidence,
                snippet=snippet,
                affected_fields=sorted(set(payload_keys)),
            )
        )

    return impacts


_TS_FETCH_RE = re.compile(r"\bfetch\s*\(\s*([`\"'])(.*?)\1(?:\s*,\s*\{([^;]{0,400}?)\})?", re.DOTALL)
_TS_FETCH_VAR_RE = re.compile(r"\bfetch\s*\(\s*([A-Za-z_][A-Za-z0-9_.\(\)]*)\s*(?:,\s*\{([^;]{0,300}?)\})?", re.DOTALL)
_TS_AXIOS_METHOD_RE = re.compile(
    r"\baxios\s*\.\s*(get|post|put|patch|delete|head|options)\s*(?:<[^>]+>)?\s*\(\s*([`\"'])(.*?)\2",
    re.DOTALL,
)
_TS_AXIOS_DYN_RE = re.compile(
    r"\baxios\s*\.\s*(get|post|put|patch|delete|head|options)\s*(?:<[^>]+>)?\s*\(\s*([A-Za-z_][A-Za-z0-9_.\(\)]*)",
    re.DOTALL,
)
_TS_AXIOS_CFG_RE = re.compile(r"\baxios\s*\(\s*\{([^;]{0,400}?)\}\s*\)", re.DOTALL)


def _line_for_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _extract_ts_keys(blob: str) -> list[str]:
    if not blob:
        return []
    keys = re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\s*:", blob)
    skip = {"method", "headers", "body", "params", "url", "data", "Content"}
    return sorted({k for k in keys if k not in skip})


def _scan_ts_js_file(
    file_path: Path,
    rel_name: str,
    routes: list[tuple[str, str]],
) -> list[ClientImpact]:
    text = file_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    lang = "typescript" if file_path.suffix.lower() in (".ts", ".tsx") else "javascript"
    impacts: list[ClientImpact] = []
    seen_lines: set[tuple[int, str]] = set()

    def _add(lineno: int, client_kind: str, method: str, raw_url: str, body_blob: str, force_dyn: bool = False) -> None:
        matched_route, confidence = _match_route(raw_url, method, routes, force_dynamic=force_dyn)
        if not matched_route:
            return
        key = (lineno, raw_url)
        if key in seen_lines:
            return
        seen_lines.add(key)
        snippet = lines[lineno - 1].strip() if 0 < lineno <= len(lines) else ""
        impacts.append(
            ClientImpact(
                file=rel_name,
                line=lineno,
                language=lang,
                client_kind=client_kind,
                method=method,
                raw_url=raw_url,
                matched_route=matched_route,
                confidence=confidence,
                snippet=snippet,
                affected_fields=_extract_ts_keys(body_blob),
            )
        )

    for m in _TS_FETCH_RE.finditer(text):
        raw_url = m.group(2)
        opts = m.group(3) or ""
        mm = re.search(r"method\s*:\s*['\"]([A-Za-z]+)['\"]", opts)
        method = mm.group(1).upper() if mm else "GET"
        _add(_line_for_offset(text, m.start()), "fetch", method, raw_url, opts)

    for m in _TS_FETCH_VAR_RE.finditer(text):
        var_expr = m.group(1)
        opts = m.group(2) or ""
        mm = re.search(r"method\s*:\s*['\"]([A-Za-z]+)['\"]", opts)
        method = mm.group(1).upper() if mm else "ANY"
        _add(_line_for_offset(text, m.start()), "fetch", method, f"{{{var_expr}}}", opts, force_dyn=True)

    for m in _TS_AXIOS_METHOD_RE.finditer(text):
        method = m.group(1).upper()
        raw_url = m.group(3)
        tail = text[m.end() : m.end() + 260]
        _add(_line_for_offset(text, m.start()), "axios", method, raw_url, tail)

    for m in _TS_AXIOS_DYN_RE.finditer(text):
        method = m.group(1).upper()
        var_expr = m.group(2)
        tail = text[m.end() : m.end() + 200]
        _add(_line_for_offset(text, m.start()), "axios", method, f"{{{var_expr}}}", tail, force_dyn=True)

    for m in _TS_AXIOS_CFG_RE.finditer(text):
        cfg_blob = m.group(1)
        um = re.search(r"url\s*:\s*([`\"'])(.*?)\1", cfg_blob)
        mm = re.search(r"method\s*:\s*['\"]([A-Za-z]+)['\"]", cfg_blob)
        if um:
            method = mm.group(1).upper() if mm else "GET"
            _add(_line_for_offset(text, m.start()), "axios", method, um.group(2), cfg_blob)

    return impacts


def scan_clients(
    clients_target: str | Path,
    spec: dict[str, Any],
    findings: list[BreakageFinding] | None = None,
) -> list[ClientImpact]:
    """Scan Python and TS/JS client files and map call sites to routes and findings."""
    target = Path(clients_target)
    if not target.exists():
        raise FileNotFoundError(f"Clients path not found: {target}")

    routes: list[tuple[str, str]] = []
    for path, pitem in (spec.get("paths") or {}).items():
        if not isinstance(pitem, dict):
            continue
        for method_l in ("get", "post", "put", "patch", "delete", "options", "head"):
            if method_l in pitem:
                routes.append((method_l.upper(), path))

    files: list[Path]
    base_dir: Path
    if target.is_file():
        files = [target]
        base_dir = target.parent
    else:
        base_dir = target
        files = sorted(
            p
            for p in target.rglob("*")
            if p.is_file()
            and p.suffix.lower() in (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs")
            and "node_modules" not in p.parts
            and "__pycache__" not in p.parts
        )

    impacts: list[ClientImpact] = []
    for fpath in files:
        rel = fpath.relative_to(base_dir).as_posix() if base_dir != fpath.parent or target.is_dir() else fpath.name
        if fpath.suffix.lower() == ".py":
            impacts.extend(_scan_python_file(fpath, rel, routes))
        else:
            impacts.extend(_scan_ts_js_file(fpath, rel, routes))

    # Attach matching BreakageFindings to each ClientImpact
    findings = findings or []
    for imp in impacts:
        matched_ids: list[str] = []
        imp_method, _, imp_path = imp.matched_route.partition(" ")
        for f in findings:
            if f.category == "ADDITIVE_SAFE":
                continue
            if imp.confidence == "CONFIRMED_STATIC":
                if f.path == imp_path and f.method == imp_method:
                    matched_ids.append(f.finding_id)
            else:
                # Dynamic call sites potentially touch any broken route matching method or prefix
                if imp_method in ("ANY", f.method):
                    matched_ids.append(f.finding_id)
        imp.finding_ids = matched_ids

    impacts.sort(key=lambda c: (c.file, c.line))
    return impacts
