import pytest
from sqlalchemy import select

from app.database.database import session_scope
from app.database.models import GeneratedFile
from app.services.file_manager import FileManager
from app.services.project_service import ProjectService
from app.utils.exceptions import ConflictError, SecurityViolation, ValidationError


@pytest.fixture()
def fm(client):
    with session_scope() as db:
        p = ProjectService(db).create(name="Files", description="File manager test project", llm_provider="groq")
        return FileManager(p.id, p.workspace_path)


def test_write_read_and_version_history(fm):
    r1 = fm.write("backend/app/x.py", "a = 1\n", agent_id="backend")
    assert r1.created and r1.version == 1 and fm.read("backend/app/x.py") == "a = 1\n"
    with pytest.raises(ConflictError):
        fm.write("backend/app/x.py", "a = 2\n")
    r2 = fm.write("backend/app/x.py", "a = 2\n", overwrite=True, summary="bump")
    assert r2.version == 2 and not r2.created
    assert (fm.root / ".devforge/backups/backend/app/x.py.v1").read_text() == "a = 1\n"
    assert fm.write("backend/app/x.py", "a = 2\n", overwrite=True).unchanged  # identical content -> no new version
    assert [h.version for h in fm.history("backend/app/x.py")] == [1, 2]


def test_internal_folder_hidden_and_reserved(fm):
    fm.write("a.txt", "x")
    fm.write("a.txt", "y", overwrite=True)
    assert fm.list_files() == ["a.txt"]
    with pytest.raises(SecurityViolation):
        fm.write(".devforge/evil.txt", "x")


def test_path_traversal_blocked(fm):
    for bad in ("../outside.txt", "/etc/passwd", "frontend/../../x"):
        with pytest.raises(SecurityViolation):
            fm.write(bad, "x")


def test_delete_requires_approval_and_keeps_backup(fm):
    fm.write("frontend/old.html", "<html></html>")
    with pytest.raises(ValidationError):
        fm.delete("frontend/old.html")
    fm.delete("frontend/old.html", approved=True, agent_id="frontend")
    assert not fm.exists("frontend/old.html")
    assert (fm.root / ".devforge/backups/frontend/old.html.v1.deleted").exists()
    with session_scope() as db:
        last = db.scalars(select(GeneratedFile).where(GeneratedFile.path == "frontend/old.html")
                          .order_by(GeneratedFile.version.desc())).first()
        assert last.is_deleted


def test_size_limit_and_export(fm):
    with pytest.raises(ValidationError):
        fm.write("big.txt", "x" * 1_000_001)
    fm.write("frontend/index.html", "<html></html>")
    import io, zipfile
    names = zipfile.ZipFile(io.BytesIO(fm.export_zip())).namelist()
    assert names == ["frontend/index.html"]
