"""OpenAPI 3.0/3.1 JSON/YAML loader, local $ref resolver, git-base loader, and safe Python AST inspector."""

from __future__ import annotations

import ast
import copy
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any


class SpecLoadError(Exception):
    """Raised when an OpenAPI specification or baseline cannot be loaded safely."""


class AmbiguousBaselineError(SpecLoadError):
    """Raised fail-closed when --git-base specifies an ambiguous or invalid Git ref."""


_AMBIGUOUS_REF_RE = re.compile(r"(\.\.|[*?\[\]\s@{}\\]|^-)")


def detect_yaml_and_oasdiff() -> dict[str, Any]:
    """Check optional PyYAML and oasdiff availability for doctor and diagnostics."""
    pyyaml_info: dict[str, Any] = {"installed": False, "version": None}
    try:
        import yaml  # type: ignore[import-not-found]

        pyyaml_info = {"installed": True, "version": getattr(yaml, "__version__", "unknown")}
    except ImportError:
        pass

    oasdiff_path = shutil.which("oasdiff")
    oasdiff_info: dict[str, Any] = {"installed": bool(oasdiff_path), "path": oasdiff_path, "version": None}
    if oasdiff_path:
        try:
            proc = subprocess.run(
                [oasdiff_path, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                oasdiff_info["version"] = (proc.stdout or proc.stderr).strip().splitlines()[0]
        except (OSError, subprocess.SubprocessError):
            pass

    git_path = shutil.which("git")
    return {"pyyaml": pyyaml_info, "oasdiff": oasdiff_info, "git": bool(git_path)}


# ---------------------------------------------------------------------------
# Pure-Python YAML subset parser (zero third-party dependencies)
# ---------------------------------------------------------------------------


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def _split_inline_items(text: str) -> list[str]:
    items: list[str] = []
    cur: list[str] = []
    depth = 0
    in_single = False
    in_double = False
    escaped = False
    for ch in text:
        if escaped:
            cur.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_double:
            cur.append(ch)
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth = max(0, depth - 1)
            elif ch == "," and depth == 0:
                piece = "".join(cur).strip()
                if piece:
                    items.append(piece)
                cur = []
                continue
        cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        items.append(tail)
    return items


def _find_colon_split(text: str) -> int:
    in_single = False
    in_double = False
    escaped = False
    depth = 0
    for idx, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth = max(0, depth - 1)
            elif ch == ":" and depth == 0:
                if idx + 1 == len(text) or text[idx + 1].isspace():
                    return idx
    return -1


def _parse_scalar(raw: str) -> Any:
    s = raw.strip()
    if not s:
        return None
    if s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if (s.startswith('"') and s.endswith('"') and len(s) >= 2):
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            return s[1:-1]
    if s.startswith("'") and s.endswith("'") and len(s) >= 2:
        return s[1:-1].replace("''", "'")
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in _split_inline_items(inner)]
    if s.startswith("{") and s.endswith("}"):
        inner = s[1:-1].strip()
        if not inner:
            return {}
        out: dict[str, Any] = {}
        for part in _split_inline_items(inner):
            cidx = _find_colon_split(part)
            if cidx == -1:
                raise SpecLoadError(f"Invalid inline YAML mapping entry: {part!r}")
            k = str(_parse_scalar(part[:cidx]))
            v = _parse_scalar(part[cidx + 1 :])
            out[k] = v
        return out
    if re.fullmatch(r"[+-]?[0-9]+", s):
        return int(s)
    if re.fullmatch(r"[+-]?([0-9]+\.[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?", s):
        return float(s)
    return s


def _preprocess_yaml_lines(text: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for raw_line in text.splitlines():
        if "\t" in raw_line[: len(raw_line) - len(raw_line.lstrip("\t "))]:
            raise SpecLoadError("Tabs are not permitted in YAML indentation.")
        cleaned = _strip_yaml_comment(raw_line)
        stripped = cleaned.strip()
        if not stripped or stripped in ("---", "..."):
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        out.append((indent, stripped))
    return out


def _parse_block_scalar(lines: list[tuple[int, str]], idx: int, parent_indent: int, style: str) -> tuple[str, int]:
    collected: list[str] = []
    base_indent: int | None = None
    i = idx
    while i < len(lines):
        ind, content = lines[i]
        if ind <= parent_indent:
            break
        if base_indent is None:
            base_indent = ind
        pad = " " * max(0, ind - base_indent)
        collected.append(pad + content)
        i += 1
    if style.startswith(">"):
        return " ".join(part.strip() for part in collected), i
    return "\n".join(collected), i


def _parse_yaml_node(lines: list[tuple[int, str]], idx: int, min_indent: int) -> tuple[Any, int]:
    if idx >= len(lines):
        return None, idx
    indent, content = lines[idx]
    if indent < min_indent:
        return None, idx
    if content.startswith("- ") or content == "-":
        return _parse_yaml_seq(lines, idx, indent)
    cidx = _find_colon_split(content)
    if cidx != -1:
        return _parse_yaml_map(lines, idx, indent)
    return _parse_scalar(content), idx + 1


def _parse_yaml_seq(lines: list[tuple[int, str]], idx: int, seq_indent: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    i = idx
    while i < len(lines):
        indent, content = lines[i]
        if indent < seq_indent:
            break
        if indent > seq_indent:
            raise SpecLoadError(f"Unexpected indentation in YAML sequence near: {content!r}")
        if not (content.startswith("- ") or content == "-"):
            break
        rest = content[1:].strip()
        if not rest:
            i += 1
            if i < len(lines) and lines[i][0] > seq_indent:
                val, i = _parse_yaml_node(lines, i, lines[i][0])
            else:
                val = None
            items.append(val)
            continue

        cidx = _find_colon_split(rest)
        if cidx != -1:
            # Inline mapping starting on the '- key: val' line
            item_indent = indent + 2
            synthetic = [(item_indent, rest)]
            j = i + 1
            while j < len(lines) and lines[j][0] >= item_indent:
                synthetic.append(lines[j])
                j += 1
            val, _ = _parse_yaml_map(synthetic, 0, item_indent)
            items.append(val)
            i = j
            continue

        items.append(_parse_scalar(rest))
        i += 1
    return items, i


def _parse_yaml_map(lines: list[tuple[int, str]], idx: int, map_indent: int) -> tuple[dict[str, Any], int]:
    mapping: dict[str, Any] = {}
    i = idx
    while i < len(lines):
        indent, content = lines[i]
        if indent < map_indent:
            break
        if indent > map_indent:
            raise SpecLoadError(f"Unexpected indentation in YAML mapping near: {content!r}")
        if content.startswith("- ") or content == "-":
            break
        cidx = _find_colon_split(content)
        if cidx == -1:
            raise SpecLoadError(f"Expected 'key: value' in YAML mapping near: {content!r}")
        key_raw = content[:cidx].strip()
        key = str(_parse_scalar(key_raw))
        rest = content[cidx + 1 :].strip()
        i += 1

        if rest in ("|", "|-", "|+", ">", ">-", ">+"):
            val, i = _parse_block_scalar(lines, i, map_indent, rest)
            mapping[key] = val
        elif rest:
            mapping[key] = _parse_scalar(rest)
        else:
            if i < len(lines) and (
                lines[i][0] > map_indent
                or (lines[i][0] == map_indent and (lines[i][1].startswith("- ") or lines[i][1] == "-"))
            ):
                val, i = _parse_yaml_node(lines, i, lines[i][0])
            else:
                val = None
            mapping[key] = val
    return mapping, i


def parse_yaml_subset(text: str) -> Any:
    """Parse OpenAPI YAML documents without external dependencies."""
    stripped = text.strip()
    if not stripped:
        raise SpecLoadError("Empty YAML specification.")
    if stripped.startswith("{") or stripped.startswith("["):
        return json.loads(stripped)
    lines = _preprocess_yaml_lines(text)
    if not lines:
        raise SpecLoadError("YAML specification contains no data.")
    node, _ = _parse_yaml_node(lines, 0, 0)
    return node


def parse_spec_text(text: str, *, suffix: str = ".json", use_builtin_yaml: bool = False) -> dict[str, Any]:
    """Parse JSON or YAML text into a validated OpenAPI dictionary."""
    ext = suffix.lower()
    data: Any
    if ext == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as err:
            raise SpecLoadError(f"Invalid JSON spec: {err}") from err
    else:
        if not use_builtin_yaml:
            try:
                import yaml  # type: ignore[import-not-found]

                data = yaml.safe_load(text)
            except ImportError:
                data = parse_yaml_subset(text)
            except Exception as err:
                raise SpecLoadError(f"Invalid YAML spec: {err}") from err
        else:
            data = parse_yaml_subset(text)

    if not isinstance(data, dict):
        raise SpecLoadError("OpenAPI specification root must be a JSON/YAML object.")
    return data


# ---------------------------------------------------------------------------
# Local $ref pointer resolution (#/components/...)
# ---------------------------------------------------------------------------


def _lookup_pointer(root: dict[str, Any], ref: str) -> Any:
    if not ref.startswith("#/"):
        raise SpecLoadError(f"Unsupported external or non-local $ref: {ref!r}")
    parts = ref[2:].split("/")
    cur: Any = root
    for raw_part in parts:
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise SpecLoadError(f"Unresolvable $ref pointer: {ref!r}")
    return cur


def resolve_refs(spec: dict[str, Any]) -> dict[str, Any]:
    """Recursively dereference local `#/...` $ref pointers with cycle protection."""
    root = copy.deepcopy(spec)

    def _walk(node: Any, stack: frozenset[str]) -> Any:
        if isinstance(node, list):
            return [_walk(item, stack) for item in node]
        if not isinstance(node, dict):
            return node

        if "$ref" in node and isinstance(node["$ref"], str):
            ref = node["$ref"]
            if ref in stack:
                return {"$circular_ref": ref}
            target = copy.deepcopy(_lookup_pointer(root, ref))
            resolved_target = _walk(target, stack | {ref})
            if isinstance(resolved_target, dict):
                merged = dict(resolved_target)
                for k, v in node.items():
                    if k != "$ref":
                        merged[k] = _walk(v, stack)
                return merged
            return resolved_target

        return {k: _walk(v, stack) for k, v in node.items()}

    resolved = _walk(root, frozenset())
    assert isinstance(resolved, dict)
    return resolved


# ---------------------------------------------------------------------------
# Safe Python FastAPI / Flask AST inspector (no code execution)
# ---------------------------------------------------------------------------


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _extract_str_list(node: ast.AST | None) -> list[str]:
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        vals: list[str] = []
        for el in node.elts:
            s = _const_str(el)
            if s:
                vals.append(s.upper())
        return vals
    s = _const_str(node)
    return [s.upper()] if s else []


def _annotation_to_schema(ann: ast.AST | None, schemas: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Convert a Python type annotation AST into an OpenAPI schema and optionality flag."""
    if ann is None:
        return {"type": "string"}, False

    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        left_s, left_opt = _annotation_to_schema(ann.left, schemas)
        right_s, right_opt = _annotation_to_schema(ann.right, schemas)
        if _is_none_node(ann.right):
            return {**left_s, "nullable": True}, True
        if _is_none_node(ann.left):
            return {**right_s, "nullable": True}, True
        return {"oneOf": [left_s, right_s]}, left_opt or right_opt

    if isinstance(ann, ast.Subscript):
        base_name = _attr_tail(ann.value)
        if base_name == "Optional":
            inner, _ = _annotation_to_schema(ann.slice, schemas)
            return {**inner, "nullable": True}, True
        if base_name in ("list", "List", "Sequence"):
            inner, _ = _annotation_to_schema(ann.slice, schemas)
            return {"type": "array", "items": inner}, False
        if base_name in ("dict", "Dict", "Mapping"):
            return {"type": "object"}, False
        if base_name == "Literal":
            elts = ann.slice.elts if isinstance(ann.slice, ast.Tuple) else [ann.slice]
            vals = [e.value for e in elts if isinstance(e, ast.Constant)]
            return {"type": "string", "enum": vals}, False

    name = _attr_tail(ann)
    primitive_map: dict[str, dict[str, Any]] = {
        "str": {"type": "string"},
        "int": {"type": "integer"},
        "float": {"type": "number"},
        "bool": {"type": "boolean"},
        "dict": {"type": "object"},
        "list": {"type": "array"},
        "Any": {},
    }
    if name in primitive_map:
        return dict(primitive_map[name]), False
    if name and name in schemas:
        return {"$ref": f"#/components/schemas/{name}"}, False
    if name:
        return {"type": "object", "title": name}, False
    return {"type": "string"}, False


def _is_none_node(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _attr_tail(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _extract_pydantic_schemas(tree: ast.AST) -> dict[str, Any]:
    schemas: dict[str, Any] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        bases = {_attr_tail(b) for b in node.bases}
        is_dc = any(_attr_tail(d) == "dataclass" for d in node.decorator_list)
        if not (bases & {"BaseModel", "TypedDict"} or is_dc):
            continue
        props: dict[str, Any] = {}
        required: list[str] = []
        for stmt in node.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                fname = stmt.target.id
                fschema, is_opt = _annotation_to_schema(stmt.annotation, schemas)
                has_default = stmt.value is not None
                if isinstance(stmt.value, ast.Call) and _attr_tail(stmt.value.func) == "Field":
                    # Field(...) without default means required in Pydantic
                    has_default = False
                    for kw in stmt.value.keywords:
                        if kw.arg == "default" and not (isinstance(kw.value, ast.Constant) and kw.value.value is Ellipsis):
                            has_default = True
                    if stmt.value.args and not (isinstance(stmt.value.args[0], ast.Constant) and stmt.value.args[0].value is Ellipsis):
                        has_default = True
                if not is_opt and not has_default:
                    required.append(fname)
                props[fname] = fschema
        schema_obj: dict[str, Any] = {"type": "object", "properties": props}
        if required:
            schema_obj["required"] = required
        schemas[node.name] = schema_obj
    return schemas


def inspect_python_app(source_text: str, filename: str = "app.py") -> dict[str, Any]:
    """Build an OpenAPI 3.0.3 dict from FastAPI/Flask decorators via Python AST without executing code."""
    try:
        tree = ast.parse(source_text, filename=filename)
    except SyntaxError as err:
        raise SpecLoadError(f"Cannot parse Python app {filename}: {err}") from err

    schemas = _extract_pydantic_schemas(tree)
    router_prefixes: dict[str, str] = {}
    for stmt in ast.walk(tree):
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            var_name = stmt.targets[0].id
            if isinstance(stmt.value, ast.Call):
                cname = _attr_tail(stmt.value.func)
                if cname in ("APIRouter", "Blueprint"):
                    for kw in stmt.value.keywords:
                        if kw.arg in ("prefix", "url_prefix"):
                            pref = _const_str(kw.value)
                            if pref:
                                router_prefixes[var_name] = pref.rstrip("/")

    paths: dict[str, Any] = {}
    http_methods = {"get", "post", "put", "patch", "delete", "options", "head"}

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
                continue
            attr = dec.func.attr.lower()
            target_obj = _attr_tail(dec.func.value)
            prefix = router_prefixes.get(target_obj, "")

            route_path: str | None = None
            methods: list[str] = []
            if attr in http_methods:
                route_path = _const_str(dec.args[0]) if dec.args else None
                for kw in dec.keywords:
                    if kw.arg == "path":
                        route_path = _const_str(kw.value)
                methods = [attr]
            elif attr == "route":
                route_path = _const_str(dec.args[0]) if dec.args else None
                methods = ["get"]
                for kw in dec.keywords:
                    if kw.arg == "methods":
                        parsed_m = [m.lower() for m in _extract_str_list(kw.value)]
                        if parsed_m:
                            methods = parsed_m

            if not route_path:
                continue

            full_path = f"{prefix}/{route_path.lstrip('/')}" if prefix else route_path
            if not full_path.startswith("/"):
                full_path = "/" + full_path
            path_params = set(re.findall(r"\{([A-Za-z0-9_]+)(?::[^}]+)?\}", full_path))
            # Normalize Flask <int:id> to {id}
            full_path = re.sub(r"<(?:[A-Za-z_]+:)?([A-Za-z0-9_]+)>", lambda m: "{" + m.group(1) + "}", full_path)
            path_params |= set(re.findall(r"\{([A-Za-z0-9_]+)\}", full_path))

            response_model: str | None = None
            status_code = "200"
            for kw in dec.keywords:
                if kw.arg == "response_model":
                    response_model = _attr_tail(kw.value) or None
                elif kw.arg == "status_code" and isinstance(kw.value, ast.Constant):
                    status_code = str(kw.value.value)

            params: list[dict[str, Any]] = []
            request_body: dict[str, Any] | None = None
            all_args = list(node.args.args)
            defaults_pad = [None] * (len(all_args) - len(node.args.defaults)) + list(node.args.defaults)
            for arg, default_node in zip(all_args, defaults_pad):
                if arg.arg in ("self", "cls", "request", "db", "session"):
                    continue
                schema_obj, is_opt = _annotation_to_schema(arg.annotation, schemas)
                if "$ref" in schema_obj:
                    request_body = {
                        "required": not is_opt and default_node is None,
                        "content": {"application/json": {"schema": schema_obj}},
                    }
                    continue
                in_loc = "path" if arg.arg in path_params else "query"
                if isinstance(default_node, ast.Call):
                    call_name = _attr_tail(default_node.func)
                    if call_name == "Header":
                        in_loc = "header"
                    elif call_name == "Path":
                        in_loc = "path"
                    elif call_name == "Body":
                        request_body = {
                            "required": True,
                            "content": {"application/json": {"schema": schema_obj}},
                        }
                        continue
                required_param = in_loc == "path" or (default_node is None and not is_opt)
                params.append(
                    {
                        "name": arg.arg,
                        "in": in_loc,
                        "required": required_param,
                        "schema": schema_obj,
                    }
                )

            resp_schema: dict[str, Any] = {"type": "object"}
            if response_model and response_model in schemas:
                resp_schema = {"$ref": f"#/components/schemas/{response_model}"}
            elif node.returns:
                ret_s, _ = _annotation_to_schema(node.returns, schemas)
                if ret_s:
                    resp_schema = ret_s

            op: dict[str, Any] = {
                "operationId": node.name,
                "responses": {
                    status_code: {
                        "description": "Response extracted from Python AST",
                        "content": {"application/json": {"schema": resp_schema}},
                    }
                },
            }
            if params:
                op["parameters"] = params
            if request_body:
                op["requestBody"] = request_body

            path_entry = paths.setdefault(full_path, {})
            for m in methods:
                path_entry[m] = copy.deepcopy(op)

    return {
        "openapi": "3.0.3",
        "info": {"title": Path(filename).stem, "version": "0.0.0-ast"},
        "paths": paths,
        "components": {"schemas": schemas},
        "x-prenup-source": "ast-python",
    }


# ---------------------------------------------------------------------------
# Git-base baseline resolution (fail-closed on ambiguous refs)
# ---------------------------------------------------------------------------


def validate_git_ref(git_base: str, repo_dir: Path) -> str:
    """Validate and resolve a single unambiguous Git commit SHA, failing closed on ambiguity."""
    ref = git_base.strip()
    if not ref:
        raise AmbiguousBaselineError("Empty --git-base ref is not allowed.")
    if _AMBIGUOUS_REF_RE.search(ref):
        raise AmbiguousBaselineError(
            f"Ambiguous or unsafe --git-base ref '{git_base}'. Pass an exact branch, tag, or commit SHA."
        )

    proc_top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc_top.returncode != 0:
        raise AmbiguousBaselineError(f"Not inside a Git repository for --git-base={git_base!r}.")

    # Check if ref matches multiple refs (e.g., short name or tag/branch collision)
    proc_refs = subprocess.run(
        ["git", "show-ref", ref],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    ref_lines = [ln for ln in proc_refs.stdout.splitlines() if ln.strip()]
    unique_shas = {ln.split()[0] for ln in ref_lines}
    if len(unique_shas) > 1:
        raise AmbiguousBaselineError(
            f"Ambiguous --git-base ref '{git_base}' matches multiple distinct commits: {sorted(unique_shas)}."
        )

    proc_ver = subprocess.run(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc_ver.returncode != 0:
        err = (proc_ver.stderr or proc_ver.stdout).strip()
        raise AmbiguousBaselineError(f"Cannot resolve --git-base ref '{git_base}': {err}")
    return proc_ver.stdout.strip()


def load_spec_from_git(
    target_path: Path,
    git_base: str,
    *,
    repo_root: Path | None = None,
    resolve: bool = True,
) -> dict[str, Any]:
    """Load an OpenAPI JSON/YAML or Python AST spec from an exact Git commit via `git show`."""
    resolved_target = target_path.resolve()
    cwd = (repo_root or resolved_target.parent).resolve()
    commit_sha = validate_git_ref(git_base, cwd)

    proc_top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    top_dir = Path(proc_top.stdout.strip()).resolve()
    try:
        rel_path = resolved_target.relative_to(top_dir).as_posix()
    except ValueError as err:
        raise SpecLoadError(f"Target '{target_path}' is outside Git repository '{top_dir}'.") from err

    proc_show = subprocess.run(
        ["git", "show", f"{commit_sha}:{rel_path}"],
        cwd=str(top_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc_show.returncode != 0:
        raise SpecLoadError(f"Cannot read '{rel_path}' at git baseline '{git_base}' ({commit_sha[:8]}): {proc_show.stderr.strip()}")

    if resolved_target.suffix.lower() == ".py":
        raw = inspect_python_app(proc_show.stdout, filename=rel_path)
    else:
        raw = parse_spec_text(proc_show.stdout, suffix=resolved_target.suffix or ".json")
    return resolve_refs(raw) if resolve else raw


def load_spec(
    source: str | Path,
    *,
    git_base: str | None = None,
    repo_root: Path | None = None,
    resolve: bool = True,
    use_builtin_yaml: bool = False,
) -> dict[str, Any]:
    """Load an OpenAPI 3.0/3.1 JSON/YAML spec or Python FastAPI/Flask AST file."""
    path = Path(source)
    if git_base is not None:
        return load_spec_from_git(path, git_base, repo_root=repo_root, resolve=resolve)

    if not path.is_file():
        raise SpecLoadError(f"Specification file not found: {path}")

    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".py":
        raw = inspect_python_app(text, filename=path.name)
    else:
        raw = parse_spec_text(text, suffix=path.suffix or ".json", use_builtin_yaml=use_builtin_yaml)

    if "openapi" not in raw and "swagger" not in raw and "paths" not in raw:
        raise SpecLoadError(f"File '{path}' does not look like an OpenAPI 3.0/3.1 document (missing 'openapi' or 'paths').")

    return resolve_refs(raw) if resolve else raw
