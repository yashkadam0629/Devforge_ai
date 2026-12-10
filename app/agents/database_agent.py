"""Database Engineer Agent.

1. The model designs the schema as structured JSON (tables, typed columns, keys).
2. The design is validated in code (one primary key per table, foreign keys point to
   existing columns of the same type, every architecture entity has a table).
3. SQLAlchemy models and `database.py` are rendered deterministically from the validated
   design — no free-form model code — so they are always syntactically valid.
4. The rendered models are imported in an isolated subprocess, mappers are configured,
   tables are created in an in-memory SQLite database, and SQLAlchemy compiles the
   migration DDL for SQLite and PostgreSQL.
5. Example queries from the model are checked with EXPLAIN against that in-memory schema
   (with ATTACH/PRAGMA/extension loading denied); invalid ones are dropped and reported.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

from pydantic import BaseModel

from app.agents.base_agent import AgentContext, AgentValidationError, BaseAgent
from app.agents.contracts import ArchitectureSpec, Column, DatabaseDesign, DatabaseResult, RequirementsSpec, Table
from app.orchestration.agent_registry import AGENTS_BY_ID
from app.services.code_generator import CodeGenerator

SYSTEM_PROMPT = """You are the Database Engineer agent of DevForge AI. You design normalised relational
schemas that work on both SQLite and PostgreSQL through SQLAlchemy. Use snake_case plural table names,
an integer primary key named id on every table, explicit foreign keys ("table.column"), sensible
NOT NULL / UNIQUE / INDEX constraints and created_at/updated_at timestamps where useful. Never store
plaintext passwords: use a password_hash column."""

PROMPT = """Design the database for this application.

{request}

Entities from the architecture:
{entities}

API endpoints that will read/write the data:
{endpoints}

Column types allowed: integer, string (give length), text, boolean, float, numeric, datetime, date, json.
For a timestamp defaulting to the current time use default "now".
Provide 3–8 example_queries in standard SQL (SELECT/INSERT/UPDATE/DELETE only) that the backend will need."""

SA_TYPES = {"integer": "Integer", "string": "String({length})", "text": "Text", "boolean": "Boolean",
            "float": "Float", "numeric": "Numeric(12, 2)", "datetime": "DateTime(timezone=True)",
            "date": "Date", "json": "JSON"}
PY_TYPES = {"integer": "int", "string": "str", "text": "str", "boolean": "bool", "float": "float",
            "numeric": "Decimal", "datetime": "datetime", "date": "date", "json": "dict"}
NOW_DEFAULTS = {"now", "current_timestamp", "now()", "func.now()", "utcnow"}
SAFE_SQL = re.compile(r"^\s*(select|insert|update|delete|with)\b", re.I)
UNSAFE_SQL = re.compile(r"\b(attach|detach|pragma|load_extension|vacuum)\b", re.I)


# ----------------------------------------------------------------------------- validation
def _singular(name: str) -> str:
    if name.endswith("ies"):
        return name[:-3] + "y"
    if name.endswith(("sses", "xes", "ches", "shes")):
        return name[:-2]
    if name.endswith("s") and not name.endswith(("ss", "us", "is")):
        return name[:-1]
    return name


def class_name(table: str) -> str:
    return "".join(p.capitalize() for p in _singular(table).split("_"))


def _norm_entity(name: str) -> str:
    return _singular(re.sub(r"(?<!^)(?=[A-Z])", "_", name.strip()).lower().replace(" ", "_"))


def check_design(design: DatabaseDesign, entities: list[str]) -> list[str]:
    issues: list[str] = []
    tables = {t.name: t for t in design.tables}
    if len(tables) != len(design.tables):
        issues.append("Table names must be unique")
    classes = [class_name(t.name) for t in design.tables]
    if len(set(classes)) != len(classes):
        issues.append("Two tables map to the same model class name; rename one")
    for t in design.tables:
        cols = [c.name for c in t.columns]
        if len(set(cols)) != len(cols):
            issues.append(f"Table {t.name} has duplicate column names")
        pks = [c for c in t.columns if c.primary_key]
        if len(pks) != 1:
            issues.append(f"Table {t.name} must have exactly one primary key column (has {len(pks)})")
        if any(c in {"metadata", "registry"} for c in cols):
            issues.append(f"Table {t.name} uses a column name reserved by SQLAlchemy (metadata/registry)")
        for c in t.columns:
            if "password" in c.name and "hash" not in c.name:
                issues.append(f"{t.name}.{c.name}: store password hashes in a column named password_hash")
            if c.type == "string" and not c.length:
                c.length = 255  # harmless default instead of a repair round
            if c.foreign_key:
                ref_t, _, ref_c = c.foreign_key.partition(".")
                target = tables.get(ref_t)
                ref_col = next((x for x in target.columns if x.name == ref_c), None) if target else None
                if not ref_col:
                    issues.append(f"{t.name}.{c.name} references missing column {c.foreign_key}")
                elif ref_col.type != c.type:
                    issues.append(f"{t.name}.{c.name} ({c.type}) references {c.foreign_key} ({ref_col.type}); types must match")
    have = {_singular(n) for n in tables}
    for e in entities:
        if _norm_entity(e) not in have:
            issues.append(f"Architecture entity {e!r} has no table")
    return issues


# ----------------------------------------------------------------------------- rendering
def _default_kw(col: Column) -> str | None:
    d = col.default
    if d is None:
        return None
    if col.type in {"datetime", "date"} and isinstance(d, str) and d.strip().lower() in NOW_DEFAULTS:
        return "server_default=func.now()"
    if col.type == "boolean":
        if isinstance(d, str) and d.lower() in {"true", "false", "1", "0"}:
            d = d.lower() in {"true", "1"}
        return f"default={bool(d)!r}" if isinstance(d, (bool, int)) else None
    if col.type in {"integer"} and isinstance(d, (int, float)) and not isinstance(d, bool):
        return f"default={int(d)!r}"
    if col.type in {"float", "numeric"} and isinstance(d, (int, float)) and not isinstance(d, bool):
        return f"default={d!r}"
    if col.type in {"string", "text"} and isinstance(d, (str, int, float)):
        return f"default={str(d)!r}"
    return None


def derive_relationships(design: DatabaseDesign) -> list[dict]:
    """Many-to-one on the child, one-to-many back-reference on the parent, with unique names."""
    rels = []
    used: dict[str, set[str]] = {t.name: {c.name for c in t.columns} for t in design.tables}
    fk_count: dict[tuple[str, str], int] = {}
    for t in design.tables:
        for c in t.columns:
            if c.foreign_key:
                key = (t.name, c.foreign_key.split(".")[0])
                fk_count[key] = fk_count.get(key, 0) + 1

    def unique(table: str, name: str) -> str:
        candidate, n = name, 2
        while candidate in used[table]:
            candidate, n = f"{name}_{n}", n + 1
        used[table].add(candidate)
        return candidate

    for t in design.tables:
        for c in t.columns:
            if not c.foreign_key:
                continue
            parent = c.foreign_key.split(".")[0]
            base = c.name[:-3] if c.name.endswith("_id") else f"{c.name}_ref"
            child_attr = unique(t.name, base)
            parent_base = t.name if fk_count[(t.name, parent)] == 1 else f"{t.name}_as_{base}"
            if parent == t.name:  # self-reference
                parent_base = f"{base}_children"
            parent_attr = unique(parent, parent_base)
            rels.append({"child": t.name, "parent": parent, "fk": c.name,
                         "child_attr": child_attr, "parent_attr": parent_attr, "self": parent == t.name})
    return rels


DATABASE_PY = '''"""Database session setup (generated by DevForge AI Database Engineer agent)."""
import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./app.db")

_connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=_connect_args, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    """FastAPI dependency that yields a session and always closes it."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from app import models  # noqa: F401  (register models)

    Base.metadata.create_all(bind=engine)
'''


def render_models(design: DatabaseDesign, rels: list[dict]) -> str:
    lines = [
        '"""SQLAlchemy models (generated by DevForge AI from the validated schema design)."""',
        "from __future__ import annotations", "",
        "from datetime import date, datetime", "from decimal import Decimal", "",
        "from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, Numeric, String, Text, func",
        "from sqlalchemy.orm import Mapped, mapped_column, relationship", "",
        "from app.database import Base", "",
    ]
    for t in design.tables:
        cls = class_name(t.name)
        lines += ["", f"class {cls}(Base):", f"    {t.description!r}", "", f"    __tablename__ = {t.name!r}", ""]
        for c in t.columns:
            sa_type = SA_TYPES[c.type].format(length=c.length or 255)
            args = [sa_type]
            if c.foreign_key:
                args.append(f"ForeignKey({c.foreign_key!r}, ondelete={'CASCADE' if not c.nullable else 'SET NULL'!r})")
            kw = []
            if c.primary_key:
                kw.append("primary_key=True")
                if c.type == "integer":
                    kw.append("autoincrement=True")
            else:
                kw.append(f"nullable={c.nullable}")
            if c.unique and not c.primary_key:
                kw.append("unique=True")
            if (c.index or c.foreign_key) and not c.primary_key and not c.unique:
                kw.append("index=True")
            if (d := _default_kw(c)):
                kw.append(d)
            py = PY_TYPES[c.type]
            ann = f"{py} | None" if (c.nullable and not c.primary_key) else py
            lines.append(f"    {c.name}: Mapped[{ann}] = mapped_column({', '.join(args + kw)})")
        for r in rels:
            if r["child"] == t.name:
                parent_cls = class_name(r["parent"])
                remote = f", remote_side=[{_pk(t)}]" if r["self"] else ""
                lines.append(f"    {r['child_attr']}: Mapped[{parent_cls} | None] = relationship("
                             f"back_populates={r['parent_attr']!r}, foreign_keys=[{r['fk']}]{remote})")
            if r["parent"] == t.name:
                child_cls = class_name(r["child"])
                fk_ref = f"{child_cls}.{r['fk']}"
                cascade = ', cascade="all, delete-orphan"' if not r["self"] and _fk_not_null(design, r) else ""
                lines.append(f"    {r['parent_attr']}: Mapped[list[{child_cls}]] = relationship("
                             f"back_populates={r['child_attr']!r}, foreign_keys={fk_ref!r}{cascade})")
        lines.append("")
        lines += [f"    def __repr__(self) -> str:", f"        return f\"<{cls} id={{self.{_pk(t)}!r}}>\"", ""]
    return "\n".join(lines).rstrip() + "\n"


def _pk(t: Table) -> str:
    return next(c.name for c in t.columns if c.primary_key)


def _fk_not_null(design: DatabaseDesign, rel: dict) -> bool:
    table = next(t for t in design.tables if t.name == rel["child"])
    return not next(c for c in table.columns if c.name == rel["fk"]).nullable


# The verification script only imports code rendered above from validated identifiers; it
# never executes model-written Python. Example SQL is only EXPLAINed under an authorizer.
VERIFY_SCRIPT = textwrap.dedent('''
    import json, sqlite3, sys
    sys.path.insert(0, sys.argv[1])
    from sqlalchemy import create_engine
    from sqlalchemy.dialects import postgresql, sqlite
    from sqlalchemy.orm import configure_mappers
    from sqlalchemy.schema import CreateColumn, CreateIndex, CreateTable
    from app.database import Base
    import app.models  # noqa
    configure_mappers()
    out = {"ddl": {}, "queries": {}, "tables": {}, "columns": {}, "indexes": {}}
    for name, dialect in (("sqlite", sqlite.dialect()), ("postgresql", postgresql.dialect())):
        stmts, tables, columns, indexes = [], {}, {}, {}
        for table in Base.metadata.sorted_tables:
            create = [str(CreateTable(table).compile(dialect=dialect)).strip() + ";"]
            idx_stmts = {}
            for idx in sorted(table.indexes, key=lambda i: i.name or ""):
                idx_stmts[idx.name] = str(CreateIndex(idx).compile(dialect=dialect)).strip() + ";"
            tables[table.name] = create + list(idx_stmts.values())
            stmts += tables[table.name]
            columns[table.name] = {c.name: str(CreateColumn(c).compile(dialect=dialect)).strip() for c in table.columns}
            indexes[table.name] = idx_stmts
        out["ddl"][name], out["tables"][name], out["columns"][name], out["indexes"][name] = stmts, tables, columns, indexes
    raw = sqlite3.connect(":memory:")
    raw.executescript("\\n".join(out["ddl"]["sqlite"]))
    DENY = {sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH, sqlite3.SQLITE_PRAGMA}
    raw.set_authorizer(lambda action, *a: sqlite3.SQLITE_DENY if action in DENY else sqlite3.SQLITE_OK)
    for name, sql in json.loads(sys.argv[2]).items():
        try:
            raw.execute("EXPLAIN " + sql.rstrip().rstrip(";"))
            out["queries"][name] = None
        except Exception as exc:
            out["queries"][name] = str(exc)
    print(json.dumps(out))
''')


def verify_models(database_py: str, models_py: str, queries: dict[str, str], timeout: int = 60) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "app"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "database.py").write_text(database_py.replace(
            'os.getenv("DATABASE_URL", "sqlite:///./app.db")', '"sqlite://"'), encoding="utf-8")
        (pkg / "models.py").write_text(models_py, encoding="utf-8")
        proc = subprocess.run([sys.executable, "-I", "-c", VERIFY_SCRIPT, tmp, json.dumps(queries)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, cwd=tmp, env={**os.environ, "PYTHONUTF8": "1"})
    if proc.returncode != 0:
        raise AgentValidationError("Generated models failed verification",
                                   details={"stderr": proc.stderr[-2000:]})
    return json.loads(proc.stdout.strip().splitlines()[-1])


class DatabaseAgent(BaseAgent[DatabaseResult]):
    agent_id = "database"
    name = "Database Engineer"
    description = AGENTS_BY_ID["database"].description
    output_model = DatabaseResult
    depends_on = ("project_manager", "architecture")
    dependency_models = {"project_manager": RequirementsSpec, "architecture": ArchitectureSpec}
    system_prompt = SYSTEM_PROMPT

    async def execute(self, ctx: AgentContext, deps: dict[str, BaseModel]) -> DatabaseResult:
        arch: ArchitectureSpec = deps["architecture"]  # type: ignore[assignment]
        entities = [e.name for e in arch.entities]
        prompt = PROMPT.format(
            request=ctx.request_text(),
            entities="\n".join(f"- {e.name}: {e.description} (relationships: {', '.join(e.relationships) or 'none'})"
                               for e in arch.entities) or "- (derive entities from the requirements)",
            endpoints="\n".join(f"- {e.key}: {e.summary}" for e in arch.api_endpoints),
        )
        design = await self.ask_structured(ctx, prompt, DatabaseDesign, check=lambda d: check_design(d, entities),
                                           max_tokens=8000)
        rels = derive_relationships(design)
        models_py = render_models(design, rels)

        queries = {q.name: q.sql for q in design.example_queries}
        unsafe = {n for n, s in queries.items() if not SAFE_SQL.match(s) or UNSAFE_SQL.search(s)}
        verified = verify_models(DATABASE_PY, models_py, {n: s for n, s in queries.items() if n not in unsafe})
        bad_queries = {n: err for n, err in verified["queries"].items() if err} | {n: "statement type not allowed" for n in unsafe}
        if bad_queries:
            design.notes.append("Dropped invalid example queries: " + "; ".join(f"{n} ({e})" for n, e in bad_queries.items()))
            design.example_queries = [q for q in design.example_queries if q.name not in bad_queries]

        files = self._write_files(ctx, design, models_py, verified, migration=(
            "0001_initial", "Initial schema", {d: verified["ddl"][d] for d in ("sqlite", "postgresql")}))
        for f in files:
            await ctx.events.emit("file.generated", f"Database Engineer wrote {f.path}", project_id=ctx.project_id,
                                  agent_id=self.agent_id, data=f.model_dump())
        ctx.remember("database", "tables", [t.name for t in design.tables])
        return DatabaseResult(design=design, relationships=self._describe(rels), files=files)

    @staticmethod
    def _describe(rels: list[dict]) -> list[str]:
        return [f"{class_name(r['child'])}.{r['child_attr']} → {class_name(r['parent'])} "
                f"(back-reference {class_name(r['parent'])}.{r['parent_attr']})" for r in rels]

    def _write_files(self, ctx: AgentContext, design: DatabaseDesign, models_py: str, verified: dict,
                     migration: tuple[str, str, dict[str, list[str]]]) -> list:
        gen = CodeGenerator(ctx.files, agent_id=self.agent_id)
        name, title, stmts = migration
        files = [
            gen.write_template("backend/app/database.py", DATABASE_PY, "Engine, session factory and Base"),
            gen.write_template("backend/app/models.py", models_py, f"{len(design.tables)} SQLAlchemy models"),
            *[gen.write_template(f"database/migrations/{name}.{dialect}.sql",
                                 f"-- {title} ({dialect}), generated from backend/app/models.py\n\n"
                                 + ("\n\n".join(stmts[dialect]) or "-- no changes") + "\n", f"{title} ({dialect})")
              for dialect in ("sqlite", "postgresql")],
            gen.write_template("database/schema.json", json.dumps(design.model_dump(mode="json"), indent=2) + "\n",
                               "Validated schema design"),
            gen.write_template("database/queries.sql", "\n\n".join(
                f"-- {q.name}: {q.description}\n{q.sql.strip().rstrip(';')};" for q in design.example_queries) + "\n",
                "Example queries verified with EXPLAIN"),
        ]
        return files

    # ------------------------------------------------------------------ schema evolution
    async def evolve(self, ctx: AgentContext, change_request: str) -> DatabaseResult:
        """Apply a change request to the existing schema and write an incremental migration.

        Only additive changes are applied automatically (new tables, new columns, new indexes);
        removing or retyping existing columns is rejected so data is never silently lost.
        """
        raw = ctx.get_output(self.agent_id)
        if raw is None:
            raise AgentValidationError("No existing database design to evolve; run the Database Engineer first")
        old = DatabaseResult.model_validate(raw).design
        old_cols = {t.name: {c.name: c for c in t.columns} for t in old.tables}

        def check(new: DatabaseDesign) -> list[str]:
            issues = check_design(new, [])
            new_tables = {t.name: t for t in new.tables}
            for tname, cols in old_cols.items():
                if tname not in new_tables:
                    issues.append(f"Table {tname} was removed; keep all existing tables (additive changes only)")
                    continue
                new_cols = {c.name: c for c in new_tables[tname].columns}
                for cname, col in cols.items():
                    if cname not in new_cols:
                        issues.append(f"Column {tname}.{cname} was removed; keep existing columns")
                    elif new_cols[cname].type != col.type:
                        issues.append(f"Column {tname}.{cname} changed type; keep existing column types")
                for cname, col in new_cols.items():
                    if cname not in cols and not col.nullable and col.default is None and not col.primary_key:
                        issues.append(f"New column {tname}.{cname} is NOT NULL without a default; existing rows "
                                      "would break — make it nullable or give it a default")
            return issues

        prompt = (f"{ctx.request_text()}\n\nCurrent database design (JSON):\n"
                  f"{json.dumps(old.model_dump(mode='json'))}\n\nChange request:\n{change_request}\n\n"
                  "Return the COMPLETE updated design. Changes must be additive: keep every existing table and "
                  "column unchanged; add tables/columns as needed.")
        new = await self.ask_structured(ctx, prompt, DatabaseDesign, check=check, max_tokens=8000)
        rels = derive_relationships(new)
        models_py = render_models(new, rels)
        verified = verify_models(DATABASE_PY, models_py, {q.name: q.sql for q in new.example_queries
                                                          if SAFE_SQL.match(q.sql) and not UNSAFE_SQL.search(q.sql)})
        bad = [n for n, e in verified["queries"].items() if e]
        new.example_queries = [q for q in new.example_queries if q.name in verified["queries"] and q.name not in bad]

        stmts: dict[str, list[str]] = {}
        for dialect in ("sqlite", "postgresql"):
            out: list[str] = []
            for tname, table_stmts in verified["tables"][dialect].items():
                if tname not in old_cols:
                    out += table_stmts
                    continue
                for cname, ddl in verified["columns"][dialect][tname].items():
                    if cname not in old_cols[tname]:
                        out.append(f"ALTER TABLE {tname} ADD COLUMN {ddl};")
                for iname, ddl in verified["indexes"][dialect][tname].items():
                    col = iname.removeprefix(f"ix_{tname}_")
                    if col not in old_cols[tname]:
                        out.append(ddl)
            stmts[dialect] = out
        existing = [f for f in ctx.files.list_files() if f.startswith("database/migrations/") and f.endswith(".sqlite.sql")]
        number = len(existing) + 1
        slug = re.sub(r"[^a-z0-9]+", "_", change_request.lower())[:40].strip("_") or "change"
        files = self._write_files(ctx, new, models_py, verified,
                                  migration=(f"{number:04d}_{slug}", f"Migration: {change_request[:80]}", stmts))
        result = DatabaseResult(design=new, relationships=self._describe(rels), files=files)
        ctx.save_output(self.agent_id, result.model_dump(mode="json"))
        await ctx.events.emit("database.migrated", f"Database Engineer wrote migration {number:04d} "
                              f"({len(stmts['sqlite'])} statement(s)).", project_id=ctx.project_id, agent_id=self.agent_id)
        return result

    def summarize(self, result: DatabaseResult) -> str:
        return (f"Database Engineer generated {len(result.design.tables)} tables, "
                f"{len(result.relationships)} relationships and {len(result.files)} files (models verified).")
