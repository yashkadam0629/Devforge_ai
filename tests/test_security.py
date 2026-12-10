import os

import pytest

from app.security.path_validator import resolve_in_workspace, validate_relative_path
from app.security.secret_manager import SecretManager, mask_secret
from app.utils.exceptions import DevForgeError, SecurityViolation


@pytest.mark.parametrize("good,expected", [
    ("backend/main.py", "backend/main.py"),
    ("frontend/css/style.css", "frontend/css/style.css"),
    ("./README.md", "README.md"),
    ("tests\\test_api.py", "tests/test_api.py"),
])
def test_valid_relative_paths(good, expected):
    assert str(validate_relative_path(good)) == expected


@pytest.mark.parametrize("bad", [
    "../etc/passwd", "backend/../../secret", "/etc/passwd", "C:\\Windows\\x", "~/x",
    "", "   ", "a\x00b", "frontend/<script>.js", "con.txt", ".git/config", "x" * 500,
])
def test_rejected_paths(bad):
    with pytest.raises(SecurityViolation):
        validate_relative_path(bad)


def test_resolve_inside_workspace(tmp_path):
    p = resolve_in_workspace(tmp_path, "backend/app.py")
    assert p == (tmp_path / "backend" / "app.py").resolve()


def test_symlink_escape_blocked(tmp_path):
    outside = tmp_path.parent / f"outside_{tmp_path.name}"
    outside.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    os.symlink(outside, ws / "link")
    with pytest.raises(SecurityViolation):
        resolve_in_workspace(ws, "link/evil.py")


def test_secret_roundtrip_and_key_persistence(tmp_path):
    key_file = tmp_path / "k.key"
    sm = SecretManager(key_file)
    token = sm.encrypt("sk-test-123456789")
    assert "sk-test" not in token
    assert SecretManager(key_file).decrypt(token) == "sk-test-123456789"  # same key reloaded from disk


def test_secret_decrypt_with_wrong_key_fails(tmp_path):
    token = SecretManager(tmp_path / "a.key").encrypt("x")
    with pytest.raises(DevForgeError):
        SecretManager(tmp_path / "b.key").decrypt(token)


def test_mask_secret():
    assert mask_secret(None) is None
    assert mask_secret("short") == "•••••"
    masked = mask_secret("gsk_abcdefghijklmnop1234")
    assert masked.startswith("gsk") and masked.endswith("1234") and "abcdefgh" not in masked
