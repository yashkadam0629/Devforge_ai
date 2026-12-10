"""Static validation of generated source files.

Nothing here executes generated code. Python is parsed with `ast`, JavaScript with
`node --check` (parse only, when Node is installed), HTML with the stdlib parser.
"""
from __future__ import annotations

import ast
import re
import shutil
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path

FORBIDDEN_FRONTEND = [
    (re.compile(r"""(?:from\s+['"]react|require\(\s*['"]react|\bReactDOM\b|import\s+React\b|react(?:\.production)?(?:\.min)?\.js)""", re.I), "React"),
    (re.compile(r"""(?:from\s+['"]vue['"]|\bcreateApp\s*\(|vue(?:\.global)?(?:\.prod)?(?:\.min)?\.js)""", re.I), "Vue"),
    (re.compile(r"""(?:@angular/|angular(?:\.min)?\.js|\bng-app\b)""", re.I), "Angular"),
    (re.compile(r"""(?:from\s+['"]svelte|svelte(?:\.min)?\.js)""", re.I), "Svelte"),
    (re.compile(r"""(?:\bnext/|from\s+['"]next['"])""", re.I), "Next.js"),
]

STDLIB = set(getattr(sys, "stdlib_module_names", ()))


def validate_python(source: str) -> list[str]:
    try:
        ast.parse(source)
    except SyntaxError as exc:
        return [f"SyntaxError line {exc.lineno}: {exc.msg}"]
    return []


def python_imports(source: str) -> set[str]:
    """Top-level module names imported by a Python file (relative imports excluded)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def third_party_imports(source: str, local_packages: set[str]) -> set[str]:
    return {n for n in python_imports(source) if n not in STDLIB and n not in local_packages}


def fastapi_routes(source: str) -> set[str]:
    """Return {"GET /path", ...} declared with @app.get / @router.post style decorators.

    Router prefixes declared as APIRouter(prefix="/api/x") in the same file are applied.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    prefixes: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            func = node.value.func
            if getattr(func, "id", None) == "APIRouter" or getattr(func, "attr", None) == "APIRouter":
                for kw in node.value.keywords:
                    if kw.arg == "prefix" and isinstance(kw.value, ast.Constant):
                        for t in node.targets:
                            if isinstance(t, ast.Name):
                                prefixes[t.id] = kw.value.value
    routes: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                        and dec.func.attr in {"get", "post", "put", "patch", "delete"}
                        and dec.args and isinstance(dec.args[0], ast.Constant)):
                    owner = dec.func.value.id if isinstance(dec.func.value, ast.Name) else ""
                    path = prefixes.get(owner, "") + str(dec.args[0].value)
                    routes.add(f"{dec.func.attr.upper()} {normalize_path(path)}")
    return routes


def normalize_path(path: str) -> str:
    path = re.sub(r"\{[^}]+\}", "{}", path)  # parameter names don't matter for coverage
    return path.rstrip("/") or "/"


class _HTMLChecker(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
    IMPLICIT = {"p", "li", "td", "tr", "th", "option", "dt", "dd", "thead", "tbody", "tfoot", "html", "body", "head"}

    def __init__(self):
        super().__init__()
        self.stack: list[str] = []
        self.issues: list[str] = []
        self.saw_html = False

    def handle_starttag(self, tag, attrs):
        if tag == "html":
            self.saw_html = True
        if tag not in self.VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        if tag in self.stack:
            while self.stack and self.stack[-1] != tag:  # tolerate implicitly closed tags like <p>, <li>
                dropped = self.stack.pop()
                if dropped not in self.IMPLICIT:
                    self.issues.append(f"<{dropped}> is never closed before </{tag}>")
            self.stack.pop()
        else:
            self.issues.append(f"Unexpected closing tag </{tag}>")


def validate_html(source: str) -> list[str]:
    checker = _HTMLChecker()
    try:
        checker.feed(source)
        checker.close()
    except Exception as exc:  # pragma: no cover
        return [f"HTML parse error: {exc}"]
    issues = list(checker.issues[:5])
    if not checker.saw_html:
        issues.append("Missing <html> element")
    unclosed = [t for t in checker.stack if t not in _HTMLChecker.IMPLICIT]
    if unclosed:
        issues.append(f"Unclosed tags: {', '.join(unclosed[:5])}")
    return issues


def validate_css(source: str) -> list[str]:
    stripped = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    stripped = re.sub(r"(['\"]).*?\1", "", stripped)
    depth = 0
    for ch in stripped:
        depth += ch == "{"
        depth -= ch == "}"
        if depth < 0:
            return ["Unbalanced '}' in CSS"]
    return ["Unbalanced '{' in CSS"] if depth else []


def validate_js(source: str, *, timeout: float = 10.0) -> list[str]:
    node = shutil.which("node")
    if not node:
        return []  # parser unavailable; Phase 5 browser tests cover runtime behaviour
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "check.js"
        f.write_text(source, encoding="utf-8")
        try:
            proc = subprocess.run([node, "--check", str(f)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            return ["JavaScript syntax check timed out"]
    if proc.returncode != 0:
        lines = [l for l in proc.stderr.splitlines() if "SyntaxError" in l or l.strip().startswith("^")]
        return ["JS " + (lines[-1] if lines else proc.stderr.strip()[:300]).strip()]
    return []


_FRAMEWORK_WORDS = re.compile(r"\b(react|vue(?:\.js)?|angular|svelte|next\.?js|nuxt)\b", re.I)


def mentions_js_framework(text: str) -> list[str]:
    """Framework names mentioned in prose (design specs, recommendations)."""
    return sorted({m.group(1).lower() for m in _FRAMEWORK_WORDS.finditer(text)})


def forbidden_frameworks(source: str) -> list[str]:
    return sorted({name for pattern, name in FORBIDDEN_FRONTEND if pattern.search(source)})


def validate_file(path: str, content: str) -> list[str]:
    suffix = Path(path).suffix.lower()
    issues: list[str] = []
    if not content.strip():
        return [] if Path(path).name == "__init__.py" else ["File is empty"]
    if suffix == ".py":
        issues += validate_python(content)
    elif suffix == ".html":
        issues += validate_html(content)
    elif suffix == ".css":
        issues += validate_css(content)
    elif suffix in {".js", ".mjs"}:
        issues += validate_js(content)
    if suffix in {".html", ".js", ".mjs"}:
        issues += [f"Uses forbidden frontend framework: {n}" for n in forbidden_frameworks(content)]
    return issues


_FENCE = re.compile(r"^\s*```[\w+\-.]*\s*\n(.*?)\n```\s*$", re.S)


def strip_code_fences(text: str) -> str:
    """Models often wrap a whole file in ``` fences; remove one outer fence if present."""
    m = _FENCE.match(text)
    if m:
        return m.group(1).rstrip() + "\n"
    blocks = re.findall(r"```[\w+\-.]*[ \t]*\n(.*?)\n[ \t]*```", text, re.S)
    if len(blocks) == 1:  # one fenced file surrounded by chatter
        return blocks[0].rstrip() + "\n"
    return text.rstrip() + "\n"
