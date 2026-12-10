from app.agents.database_agent import check_design, class_name
from app.agents.contracts import DatabaseDesign
from app.agents.project_manager_agent import find_cycle
from app.agents.uiux_agent import contrast_ratio
from app.config.settings import BASE_DIR
from app.rag.document_chunker import chunk_document
from app.rag.document_loader import Document, load_documents
from app.rag.retriever import BM25Retriever
from app.services.code_generator import dependency_levels
from app.agents.contracts import PlannedFile
from app.utils.validators import (fastapi_routes, forbidden_frameworks, mentions_js_framework, strip_code_fences,
                                  third_party_imports, validate_css, validate_file, validate_html, validate_js)


def test_fastapi_routes_apply_router_prefix():
    src = 'from fastapi import APIRouter\nrouter = APIRouter(prefix="/api/items")\n' \
          '@router.get("")\ndef a(): ...\n@router.delete("/{item_id}")\ndef b(): ...\n'
    assert fastapi_routes(src) == {"GET /api/items", "DELETE /api/items/{}"}


def test_html_css_js_validation():
    assert validate_html("<html><body><div><p>x</div></body></html>") == []
    assert any("never closed" in i for i in validate_html("<html><body><section><div></body></html>"))
    assert any("Unclosed" in i for i in validate_html("<html><body><main>"))
    assert validate_css("a { color: red; }") == [] and validate_css("a { color: red;") != []
    assert validate_js("const a = 1;") == []
    assert validate_js("const = ;")[0].startswith("JS ")
    assert validate_file("pkg/__init__.py", "") == [] and validate_file("x.py", "  ") == ["File is empty"]


def test_framework_detection():
    assert forbidden_frameworks("import React from 'react'") == ["React"]
    assert forbidden_frameworks('<script src="https://unpkg.com/vue@3/dist/vue.global.js"></script>') == ["Vue"]
    assert forbidden_frameworks("const reaction = 1; document.createElement('div')") == []
    assert mentions_js_framework("We will use Next.js and React") == ["next.js", "react"]


def test_strip_code_fences():
    assert strip_code_fences("```python\nx = 1\n```") == "x = 1\n"
    assert strip_code_fences("Here you go:\n```js\nconst a = 1;\nconst b = 2;\n```\n") == "const a = 1;\nconst b = 2;\n"
    assert strip_code_fences("plain") == "plain\n"


def test_third_party_imports():
    src = "import os\nimport fastapi\nfrom app.models import X\nfrom .x import y\nimport jwt"
    assert third_party_imports(src, {"app"}) == {"fastapi", "jwt"}


def test_dependency_levels_and_cycles():
    plan = [PlannedFile(path="c", purpose="", depends_on=["b"]), PlannedFile(path="b", purpose="", depends_on=["a"]),
            PlannedFile(path="a", purpose="")]
    assert [[f.path for f in lvl] for lvl in dependency_levels(plan)] == [["a"], ["b"], ["c"]]
    cyc = [PlannedFile(path="x", purpose="", depends_on=["y"]), PlannedFile(path="y", purpose="", depends_on=["x"])]
    assert sum(len(lvl) for lvl in dependency_levels(cyc)) == 2
    assert find_cycle({"a": ["b"], "b": ["c"], "c": ["a"]}) is not None and find_cycle({"a": ["b"], "b": []}) is None


def test_contrast_ratio():
    assert contrast_ratio("#000000", "#ffffff") == 21.0
    assert contrast_ratio("#777777", "#888888") < 1.5


def test_database_design_checks():
    d = DatabaseDesign.model_validate({"tables": [
        {"name": "orders", "description": "", "columns": [
            {"name": "id", "type": "integer", "primary_key": True},
            {"name": "user_id", "type": "string", "foreign_key": "users.id"},
            {"name": "password", "type": "string"}]},
        {"name": "users", "description": "", "columns": [{"name": "id", "type": "integer"}]}]})
    issues = " | ".join(check_design(d, ["Order", "User", "Product"]))
    assert "users must have exactly one primary key" in issues
    assert "types must match" in issues and "password_hash" in issues and "'Product' has no table" in issues
    assert class_name("categories") == "Category" and class_name("order_items") == "OrderItem"


def test_knowledge_base_loads_and_retrieves_relevant_chunks():
    docs = load_documents(BASE_DIR / "knowledge_base")
    assert {d.metadata["title"] for d in docs} >= {"FastAPI backend essentials", "SQLAlchemy 2 ORM essentials"}
    retriever = BM25Retriever.from_directory(BASE_DIR / "knowledge_base")
    hits = retriever.search("hash passwords securely for login", top_k=3)
    assert hits and hits[0].metadata["path"] == "core/auth_security.md"
    assert retriever.search("zzzz qqqq") == []


def test_chunker_respects_size_and_headings():
    doc = Document(id="d", text="# A\n\n" + ("word " * 400) + "\n\n# B\n\nshort", metadata={"title": "T"})
    chunks = chunk_document(doc, max_chars=500, overlap=50)
    assert all(len(c.text) <= 760 for c in chunks)
    assert {c.metadata["section"] for c in chunks} == {"A", "B"}
