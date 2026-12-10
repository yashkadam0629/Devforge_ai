"""Deterministic static analysis used by the quality agents (no code is executed).

Every finding carries a file and, where possible, a line number, so reports are verifiable.
"""
from __future__ import annotations

import ast
import hashlib
import re
from collections import defaultdict

from app.agents.contracts import Finding
from app.utils.validators import normalize_path

# ------------------------------------------------------------------ frontend API calls
_API_HELPER = re.compile(r"""\bapi\.(get|post|put|patch|del|delete)\(\s*(["'`])(/api/[^"'`]*)\2""")
_API_REQUEST = re.compile(r"""\bapi\.request\(\s*["'](GET|POST|PUT|PATCH|DELETE)["']\s*,\s*(["'`])(/api/[^"'`]*)\2""", re.I)
_FETCH = re.compile(r"""\bfetch\(\s*(["'`])(/api/[^"'`]*)\1\s*(?:,\s*\{([^}]*)\})?""", re.S)
_METHOD_OPT = re.compile(r"""method\s*:\s*["'](\w+)["']""", re.I)


def _norm_url(url: str) -> str:
    url = url.split("?")[0]
    url = re.sub(r"\$\{[^}]+\}", "{}", url)
    return normalize_path(url)


def frontend_api_calls(source: str) -> list[tuple[str, str, int]]:
    """(METHOD, normalised path, line) for each API call in a JS file.
    String concatenation like "/api/tasks/" + id is recorded as the prefix with a trailing {}."""
    calls = []

    def line_of(pos: int) -> int:
        return source.count("\n", 0, pos) + 1

    def fix_concat(url: str, end: int) -> str:
        rest = source[end:end + 3].lstrip()
        return url + "{}" if url.endswith("/") and rest.startswith("+") else url

    for m in _API_HELPER.finditer(source):
        method = {"del": "DELETE"}.get(m.group(1), m.group(1).upper())
        calls.append((method, _norm_url(fix_concat(m.group(3), m.end(3) + 1)), line_of(m.start())))
    for m in _API_REQUEST.finditer(source):
        calls.append((m.group(1).upper(), _norm_url(fix_concat(m.group(3), m.end(3) + 1)), line_of(m.start())))
    for m in _FETCH.finditer(source):
        opt = _METHOD_OPT.search(m.group(3) or "")
        calls.append(((opt.group(1) if opt else "GET").upper(), _norm_url(fix_concat(m.group(2), m.end(2) + 1)),
                      line_of(m.start())))
    return calls


# ------------------------------------------------------------------ python helpers
def _parse(source: str):
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def relationship_names(models_source: str) -> set[str]:
    tree = _parse(models_source)
    names = set()
    if tree:
        for node in ast.walk(tree):
            if isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Call) and \
                    getattr(node.value.func, "id", "") == "relationship" and isinstance(node.target, ast.Name):
                names.add(node.target.id)
    return names


SECRET_PATTERNS = [
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AWS access key"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"), "Private key"),
    (re.compile(r"\b(?:sk|gsk|ghp|xox[bap])[-_][A-Za-z0-9_\-]{20,}"), "API token"),
    (re.compile(r"""(?i)\b(api[_-]?key|secret(?:_key)?|token|passw(?:or)?d)\b\s*[:=]\s*["']([^"'\s]{12,})["']"""), "Credential"),
]
PLACEHOLDER = re.compile(r"(?i)change[-_ ]?me|example|placeholder|your[-_]|xxx|dummy|sandbox|test|dev[-_]only|<.*>")


def find_secrets(path: str, source: str) -> list[Finding]:
    out = []
    for i, line in enumerate(source.splitlines(), 1):
        if "os.getenv" in line or "os.environ" in line:
            continue
        for pattern, label in SECRET_PATTERNS:
            m = pattern.search(line)
            if m and not PLACEHOLDER.search(m.group(0)):
                out.append(Finding(file=path, line=i, severity="critical", category="secret",
                                   message=f"{label} appears to be hardcoded",
                                   suggestion="Move it to an environment variable and rotate the exposed value"))
                break
    return out


def python_findings(path: str, source: str, *, relationships: set[str] = frozenset()) -> list[Finding]:
    tree = _parse(source)
    if tree is None:
        return [Finding(file=path, severity="critical", category="syntax", message="File does not parse")]
    out: list[Finding] = []
    lines = source.splitlines()
    imported: dict[str, int] = {}
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name != "*":
                    imported[(a.asname or a.name).split(".")[0]] = node.lineno
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | \
           {n.value.id for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
    exported = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "__all__" for t in node.targets):
            exported = {getattr(e, "value", "") for e in getattr(node.value, "elts", [])}
    if not path.endswith("__init__.py"):
        for name, line in imported.items():
            if name not in used and name not in exported and name != "annotations":
                out.append(Finding(file=path, line=line, severity="low", category="unused-import",
                                   message=f"'{name}' is imported but never used", suggestion="Remove the import"))

    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.type is None:
            out.append(Finding(file=path, line=node.lineno, severity="medium", category="error-handling",
                               message="Bare 'except:' hides real errors", suggestion="Catch specific exceptions"))
        if isinstance(node, ast.Call):
            fn = node.func
            fname = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
            if fname in ("eval", "exec") and isinstance(fn, ast.Name):
                out.append(Finding(file=path, line=node.lineno, severity="critical", category="injection",
                                   message=f"Use of {fname}() on dynamic input", suggestion="Remove eval/exec"))
            if fname in ("run", "Popen", "call", "check_output") and any(
                    k.arg == "shell" and getattr(k.value, "value", False) is True for k in node.keywords):
                out.append(Finding(file=path, line=node.lineno, severity="high", category="injection",
                                   message="subprocess with shell=True", suggestion="Pass an argument list"))
            if fname in ("loads", "load") and isinstance(fn, ast.Attribute) and getattr(fn.value, "id", "") == "pickle":
                out.append(Finding(file=path, line=node.lineno, severity="high", category="deserialization",
                                   message="pickle on untrusted data allows code execution", suggestion="Use JSON"))
            if fname in ("execute", "text") and node.args and isinstance(node.args[0], (ast.JoinedStr, ast.BinOp)):
                out.append(Finding(file=path, line=node.lineno, severity="high", category="sql-injection",
                                   message="SQL built with string formatting", suggestion="Use bound parameters"))
            if fname == "print" and isinstance(fn, ast.Name) and "/tests/" not in f"/{path}":
                out.append(Finding(file=path, line=node.lineno, severity="info", category="logging",
                                   message="print() in application code", suggestion="Use the logging module"))
            if fname == "add_middleware" and node.args and getattr(node.args[0], "id", "") == "CORSMiddleware":
                kw = {k.arg: k.value for k in node.keywords}
                origins = kw.get("allow_origins")
                wildcard = isinstance(origins, ast.List) and any(getattr(e, "value", None) == "*" for e in origins.elts)
                if wildcard and getattr(kw.get("allow_credentials"), "value", False) is True:
                    out.append(Finding(file=path, line=node.lineno, severity="high", category="cors",
                                       message="CORS allows any origin together with credentials",
                                       suggestion="List explicit origins"))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            length = (node.end_lineno or node.lineno) - node.lineno + 1
            if length > 80:
                out.append(Finding(file=path, line=node.lineno, severity="low", category="complexity",
                                   message=f"Function '{node.name}' is {length} lines long",
                                   suggestion="Split it into smaller functions"))
            for d in node.args.defaults + node.args.kw_defaults:
                if isinstance(d, (ast.List, ast.Dict, ast.Set)):
                    out.append(Finding(file=path, line=node.lineno, severity="medium", category="bug-risk",
                                       message=f"Mutable default argument in '{node.name}'", suggestion="Default to None"))
            if isinstance(node, ast.AsyncFunctionDef):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and \
                            getattr(sub.func.value, "id", "") in ("time", "requests") and sub.func.attr in ("sleep", "get", "post"):
                        out.append(Finding(file=path, line=sub.lineno, severity="medium", category="blocking-io",
                                           message=f"Blocking {sub.func.value.id}.{sub.func.attr} inside async def",
                                           suggestion="Use a sync def endpoint or an async client"))
        if isinstance(node, ast.For) and relationships:
            iter_src = ast.unparse(node.iter)
            if ".all()" in iter_src or "query(" in iter_src or "scalars(" in iter_src:
                target = getattr(node.target, "id", None)
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Attribute) and getattr(sub.value, "id", None) == target and sub.attr in relationships:
                        out.append(Finding(file=path, line=sub.lineno, severity="medium", category="n-plus-one",
                                           message=f"Relationship '{sub.attr}' loaded inside a loop (one query per row)",
                                           suggestion="Use selectinload()/joinedload() on the query"))
                        break
    for i, line in enumerate(lines, 1):
        if re.search(r"\b(TODO|FIXME|XXX)\b", line):
            out.append(Finding(file=path, line=i, severity="low", category="incomplete", message=line.strip()[:160]))
    return out + find_secrets(path, source)


def unpaginated_list_endpoints(path: str, source: str) -> list[Finding]:
    tree = _parse(source)
    out = []
    if not tree:
        return out
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            is_get_collection = any(
                isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "get" and d.args
                and isinstance(d.args[0], ast.Constant) and "{" not in str(d.args[0].value) for d in node.decorator_list)
            body = ast.unparse(node)
            if is_get_collection and ".all()" in body and ".limit(" not in body and "limit" not in [a.arg for a in node.args.args]:
                out.append(Finding(file=path, line=node.lineno, severity="low", category="pagination",
                                   message=f"'{node.name}' returns every row without a limit",
                                   suggestion="Add limit/offset query parameters"))
    return out


def route_auth_gaps(path: str, source: str, auth_routes: set[str]) -> list[Finding]:
    """Routes the API contract marks auth_required whose handler has no user/auth dependency."""
    tree = _parse(source)
    out = []
    if not tree or not auth_routes:
        return out
    prefix = ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and getattr(node.value.func, "id", "") == "APIRouter":
            for kw in node.value.keywords:
                if kw.arg == "prefix" and isinstance(kw.value, ast.Constant):
                    prefix = kw.value.value
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for d in node.decorator_list:
            if isinstance(d, ast.Call) and getattr(d.func, "attr", "") in ("get", "post", "put", "patch", "delete") \
                    and d.args and isinstance(d.args[0], ast.Constant):
                key = f"{d.func.attr.upper()} {normalize_path(prefix + str(d.args[0].value))}"
                if key not in auth_routes:
                    continue
                deps = ast.unparse(node.args) + " " + " ".join(ast.unparse(k) for k in d.keywords)
                if not re.search(r"Depends\(\s*\w*(current|user|auth|token|require)\w*", deps, re.I):
                    out.append(Finding(file=path, line=node.lineno, severity="high", category="authorization",
                                       message=f"{key} requires authentication in the API contract but the handler "
                                               "has no authentication dependency",
                                       suggestion="Add `current_user = Depends(get_current_user)`"))
    return out


# ------------------------------------------------------------------ frontend checks
def js_findings(path: str, source: str) -> list[Finding]:
    out = []
    for i, line in enumerate(source.splitlines(), 1):
        if re.search(r"\.innerHTML\s*[+]?=\s*`[^`]*\$\{(?![^}]*escapeHtml)", line):
            out.append(Finding(file=path, line=i, severity="high", category="xss",
                               message="Template literal with interpolated data assigned to innerHTML",
                               suggestion="Escape values with app.escapeHtml() or use textContent"))
        if re.search(r"\beval\s*\(|new Function\s*\(|document\.write\s*\(", line):
            out.append(Finding(file=path, line=i, severity="high", category="injection", message="eval/document.write"))
        if "console.log" in line:
            out.append(Finding(file=path, line=i, severity="info", category="logging", message="console.log left in code"))
    return out + find_secrets(path, source)


def html_findings(path: str, source: str) -> list[Finding]:
    out = []
    for m in re.finditer(r"<img\b(?![^>]*\balt=)[^>]*>", source, re.I):
        out.append(Finding(file=path, line=source.count("\n", 0, m.start()) + 1, severity="low",
                           category="accessibility", message="<img> without alt text"))
    label_for = set(re.findall(r"""<label[^>]*\bfor=["']([^"']+)""", source, re.I))
    for m in re.finditer(r"<(input|select|textarea)\b([^>]*)>", source, re.I):
        attrs = m.group(2)
        if re.search(r"type=[\"'](hidden|submit|button)", attrs, re.I):
            continue
        id_m = re.search(r"""\bid=["']([^"']+)""", attrs)
        if not (id_m and id_m.group(1) in label_for) and "aria-label" not in attrs:
            out.append(Finding(file=path, line=source.count("\n", 0, m.start()) + 1, severity="low",
                               category="accessibility", message=f"<{m.group(1)}> has no associated <label>"))
    return out


# ------------------------------------------------------------------ duplicates
def duplicate_blocks(sources: dict[str, str], window: int = 8) -> list[Finding]:
    seen: dict[str, tuple[str, int]] = {}
    out, reported = [], set()
    for path, src in sources.items():
        lines = [l.strip() for l in src.splitlines()]
        for i in range(len(lines) - window + 1):
            block = [l for l in lines[i:i + window]]
            if sum(1 for l in block if len(l) > 3) < window - 1 or any(l.startswith(("import", "from", "#", "//")) for l in block):
                continue
            h = hashlib.sha1("\n".join(block).encode()).hexdigest()
            if h in seen and seen[h][0] != path and (path, seen[h][0]) not in reported:
                first = seen[h]
                out.append(Finding(file=path, line=i + 1, severity="low", category="duplication",
                                   message=f"{window}+ lines duplicated from {first[0]}:{first[1]}",
                                   suggestion="Extract a shared helper"))
                reported.add((path, first[0]))
            seen.setdefault(h, (path, i + 1))
    return out


def collect_sources(files, *, prefixes=("backend/", "frontend/", "tests/")) -> dict[str, str]:
    out = {}
    for rel in files.list_files():
        if rel.startswith(prefixes) and rel.endswith((".py", ".js", ".html", ".css")):
            out[rel] = files.read(rel)
    return out


def group_by_file(findings: list[Finding]) -> dict[str, list[Finding]]:
    g: dict[str, list[Finding]] = defaultdict(list)
    for f in findings:
        g[f.file].append(f)
    return g
