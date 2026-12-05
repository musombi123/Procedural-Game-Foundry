from __future__ import annotations

import json
import stat
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest
from fastapi import HTTPException

from core.execution_policy import is_local_compute_only_request
from core.nexora_workspace.local_factory import _archive_project, _safe_extract
from core.nexora_workspace.desktop_factory import validate_monetization_manifest
from core.nexora_workspace.desktop_api import _create_project_text_file, _resolve_project_path, _restore_archive
from core.project_engine.manager import ProjectManager
from core.project_engine.models import ProjectCreate
from services.worker.local_workspace import load_workspace_root, set_workspace_root


class DummyProjectManager:
    def __init__(self, root: Path):
        self.root = root.resolve()


def test_workspace_root_migration_requires_confirmation_and_preserves_source(tmp_path: Path):
    old_root = tmp_path / "old-projects"
    agent_root = tmp_path / "agent-secrets"
    destination = tmp_path / "new-projects"
    project = old_root / "game-one"
    project.mkdir(parents=True)
    agent_root.mkdir()

    (project / "pgf.json").write_text('{"id":"game-one"}', encoding="utf-8")
    (project / "nexora_owner.json").write_text(
        json.dumps({"user_id": "creator-1"}), encoding="utf-8"
    )
    (project / "game").mkdir()
    (project / "game" / "project.godot").write_text("[application]\n", encoding="utf-8")

    manager = DummyProjectManager(old_root)
    with pytest.raises(HTTPException) as blocked:
        set_workspace_root(manager, agent_root, str(destination), "creator-1")

    assert blocked.value.status_code == 409
    assert blocked.value.detail["code"] == "WORKSPACE_MIGRATION_CONFIRMATION_REQUIRED"
    assert (project / "pgf.json").is_file()

    result = set_workspace_root(
        manager, agent_root, str(destination), "creator-1", confirm_migration=True
    )

    assert result["saved"] is True
    assert result["projects_migrated"] == 1
    assert result["original_workspace_preserved"] is True
    assert manager.root == destination.resolve()
    assert (destination / "game-one" / "game" / "project.godot").is_file()
    assert (old_root / "game-one" / "game" / "project.godot").is_file()
    assert json.loads((destination / ".nexora-workspace.json").read_text())["owner_id"] == "creator-1"
    assert load_workspace_root(agent_root) == destination.resolve()


def test_workspace_root_rejects_filesystem_root_and_agent_secret_directory(tmp_path: Path):
    agent_root = (tmp_path / "agent").resolve()
    agent_root.mkdir()
    manager = DummyProjectManager(tmp_path / "projects")
    manager.root.mkdir()

    with pytest.raises(HTTPException) as root_error:
        set_workspace_root(manager, agent_root, str(Path("/")), "creator-1")
    assert root_error.value.status_code == 422

    with pytest.raises(HTTPException) as secret_error:
        set_workspace_root(manager, agent_root, str(agent_root / "workspace"), "creator-1")
    assert secret_error.value.status_code == 403


def test_backup_archive_excludes_caches_and_agent_workloads(tmp_path: Path):
    project = tmp_path / "MyGame"
    (project / "game").mkdir(parents=True)
    (project / "game" / "project.godot").write_text("[application]\n", encoding="utf-8")
    (project / ".git").mkdir()
    (project / ".git" / "config").write_text("private git metadata", encoding="utf-8")
    (project / "node_modules").mkdir()
    (project / "node_modules" / "junk.js").write_text("cache", encoding="utf-8")
    (project / "workspace_jobs").mkdir()
    (project / "workspace_jobs" / "worker.log").write_text("temporary job log", encoding="utf-8")

    archive_path = tmp_path / "backup.zip"
    report = _archive_project(project, archive_path)

    with ZipFile(archive_path) as archive:
        names = set(archive.namelist())

    assert report["file_count"] == 1
    assert names == {"game/project.godot"}


def test_safe_extract_rejects_parent_traversal(tmp_path: Path):
    archive_path = tmp_path / "traversal.zip"
    with ZipFile(archive_path, "w") as archive:
        archive.writestr("../escape.txt", "should not be extracted")

    destination = tmp_path / "restore"
    destination.mkdir()
    with pytest.raises(HTTPException) as error:
        _safe_extract(archive_path, destination)

    assert error.value.status_code == 422
    assert not (tmp_path / "escape.txt").exists()


def test_safe_extract_rejects_symbolic_links(tmp_path: Path):
    archive_path = tmp_path / "symlink.zip"
    link = ZipInfo("linked-file")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with ZipFile(archive_path, "w") as archive:
        archive.writestr(link, "../../outside.txt")

    destination = tmp_path / "restore"
    destination.mkdir()
    with pytest.raises(HTTPException) as error:
        _safe_extract(archive_path, destination)

    assert error.value.status_code == 422
    assert not (tmp_path / "outside.txt").exists()


def test_cloud_policy_blocks_all_desktop_factory_routes_but_not_billing():
    assert is_local_compute_only_request("GET", "/api/v1/desktop/toolchains")
    assert is_local_compute_only_request("POST", "/api/v1/desktop/toolchains/lock")
    assert is_local_compute_only_request("GET", "/api/v1/factory/toolchains/catalog")
    assert is_local_compute_only_request("POST", "/api/v1/workspace/projects/import")
    assert not is_local_compute_only_request("GET", "/api/v1/creator-flow/plans")
    assert not is_local_compute_only_request("POST", "/api/v1/creator-flow/checkout")



def test_workspace_root_same_path_rejects_foreign_project_ownership(tmp_path: Path):
    root = tmp_path / "projects"
    agent_root = tmp_path / "agent"
    project = root / "foreign-project"
    project.mkdir(parents=True)
    agent_root.mkdir()
    (project / "pgf.json").write_text('{"id":"foreign-project"}', encoding="utf-8")
    (project / "nexora_owner.json").write_text(json.dumps({"user_id":"other-account"}), encoding="utf-8")

    manager = DummyProjectManager(root)
    with pytest.raises(HTTPException) as blocked:
        set_workspace_root(manager, agent_root, str(root), "creator-1")

    assert blocked.value.status_code == 403
    assert not (root / ".nexora-workspace.json").exists()


def test_project_file_resolver_rejects_internal_symlinks(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "safe.txt").write_text("safe", encoding="utf-8")
    try:
        (project / "alias.txt").symlink_to(project / "safe.txt")
    except OSError:
        pytest.skip("The current operating system does not allow creating a symlink in this test environment.")

    with pytest.raises(HTTPException) as blocked:
        _resolve_project_path(project, "alias.txt")

    assert blocked.value.status_code == 403


def test_snapshot_restore_is_atomic_and_preserves_owner_record(tmp_path: Path):
    root = tmp_path / "projects"
    root.mkdir()
    manager = ProjectManager(root)
    definition = manager.create(ProjectCreate(name="Restore Test"))
    folder = manager.path_for(definition.id)
    owner_record = {"user_id":"creator-1","created_at":"2026-11-20T00:00:00+00:00"}
    (folder / "nexora_owner.json").write_text(json.dumps(owner_record), encoding="utf-8")
    game = folder / "game"
    game.mkdir()
    scene = game / "main.gd"
    scene.write_text("print('original')\\n", encoding="utf-8")

    archive = tmp_path / "snapshot.zip"
    _archive_project(folder, archive)
    scene.write_text("print('damaged')\\n", encoding="utf-8")

    result = _restore_archive(manager, folder, definition, "creator-1", archive)

    assert result["restored"] is True
    assert (folder / "game" / "main.gd").read_text(encoding="utf-8") == "print('original')\\n"
    assert json.loads((folder / "nexora_owner.json").read_text(encoding="utf-8")) == owner_record
    assert manager.load(definition.id).id == definition.id
    assert not list(root.glob(f".{definition.id}.rollback-*"))



def test_workspace_migration_rejects_project_symlinks_without_touching_source(tmp_path: Path):
    old_root = tmp_path / "old-projects"
    agent_root = tmp_path / "agent-secrets"
    destination = tmp_path / "new-projects"
    project = old_root / "linked-game"
    project.mkdir(parents=True)
    agent_root.mkdir()
    (project / "pgf.json").write_text('{"id":"linked-game"}', encoding="utf-8")
    (project / "nexora_owner.json").write_text(json.dumps({"user_id":"creator-1"}), encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("must never be copied", encoding="utf-8")
    try:
        (project / "outside-link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("The current operating system does not allow creating a symlink in this test environment.")

    manager = DummyProjectManager(old_root)
    with pytest.raises(HTTPException) as blocked:
        set_workspace_root(manager, agent_root, str(destination), "creator-1", confirm_migration=True)

    assert blocked.value.status_code == 422
    assert (project / "pgf.json").is_file()
    assert not (destination / "linked-game").exists()
    assert not (destination / ".nexora-workspace.json").exists()


def test_google_drive_pkce_flow_stores_refresh_token_in_os_vault(monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from core.nexora_workspace import drive_oauth

    class FakeKeyring:
        passwords = {}

        @classmethod
        def set_password(cls, service, username, password):
            cls.passwords[(service, username)] = password

        @classmethod
        def get_password(cls, service, username):
            return cls.passwords.get((service, username))

        @classmethod
        def delete_password(cls, service, username):
            cls.passwords.pop((service, username), None)

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit):
            return json.dumps({
                "refresh_token": "test-refresh-token",
                "access_token": "test-access-token",
                "expires_in": 3600,
                "scope": "https://www.googleapis.com/auth/drive.file",
            }).encode("utf-8")

    monkeypatch.setattr(drive_oauth, "_client_config", lambda: ("desktop-client-id", None))
    monkeypatch.setattr(drive_oauth, "_keyring", lambda: (FakeKeyring, None))
    monkeypatch.setattr(drive_oauth, "urlopen", lambda *_args, **_kwargs: FakeResponse())

    authorization_url = drive_oauth.begin_drive_oauth("creator-1")
    parsed = urlsplit(authorization_url)
    query = parse_qs(parsed.query)
    assert parsed.netloc == "accounts.google.com"
    assert query["redirect_uri"] == ["http://127.0.0.1:8765/drive/oauth/callback"]
    assert query["code_challenge_method"] == ["S256"]

    result = drive_oauth.finish_drive_oauth("authorization-code", query["state"][0])
    assert result["connected"] is True
    assert FakeKeyring.get_password("NEXORA Desktop Studio", "refresh:creator-1") == "test-refresh-token"
    assert drive_oauth.drive_access_token("creator-1") == "test-access-token"



def test_ide_file_creation_is_bounded_and_never_overwrites(tmp_path: Path):
    project = tmp_path / "project"
    game = project / "game"
    game.mkdir(parents=True)

    created = _create_project_text_file(project, "game/scripts/player.gd", "extends CharacterBody3D\n")
    assert created["created"] is True
    assert (game / "scripts" / "player.gd").read_text(encoding="utf-8") == "extends CharacterBody3D\n"

    with pytest.raises(HTTPException) as duplicate:
        _create_project_text_file(project, "game/scripts/player.gd", "overwrite")
    assert duplicate.value.status_code == 409
    assert (game / "scripts" / "player.gd").read_text(encoding="utf-8") == "extends CharacterBody3D\n"


@pytest.mark.parametrize("unsafe_path", [
    "../outside.gd",
    "nexora_owner.json",
    "game/assets/model.glb",
    "/absolute.gd",
])
def test_ide_file_creation_rejects_unsafe_or_non_text_paths(tmp_path: Path, unsafe_path: str):
    project = tmp_path / "project"
    (project / "game").mkdir(parents=True)
    with pytest.raises(HTTPException):
        _create_project_text_file(project, unsafe_path, "not allowed")


def test_ide_file_creation_creates_nested_folders_and_enforces_size_limit(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    created = _create_project_text_file(project, "game/scripts/player.gd", "pass")
    assert created["created"] is True
    assert (project / "game" / "scripts" / "player.gd").is_file()

    with pytest.raises(HTTPException) as oversized:
        _create_project_text_file(project, "scripts/large.gd", "x" * (2 * 1024 * 1024 + 1))
    assert oversized.value.status_code == 413


def test_monetization_manifest_defaults_to_safe_disabled_configuration():
    manifest = validate_monetization_manifest({})
    assert manifest["schema_version"] == "1.0"
    assert all(value is False for value in manifest["addons"].values())
    assert manifest["ads"]["provider"] == "none"
    assert manifest["ads"]["placements"] == []
    assert manifest["ads"]["test_mode"] is True
    assert manifest["ads"]["consent_required"] is True


def test_monetization_manifest_requires_addon_provider_and_valid_admob_id():
    payload = {
        "addons": {"rewarded_ads": True},
        "ads": {
            "provider": "admob",
            "app_id": "ca-app-pub-1234567890123456~1234567890",
            "android_unit_id": "ca-app-pub-1234567890123456/1234567890",
            "placements": ["rewarded_continue", "banner_menu"],
        },
    }
    manifest = validate_monetization_manifest(payload)
    assert manifest["ads"]["placements"] == ["banner_menu", "rewarded_continue"]
    assert manifest["ads"]["consent_required"] is True
    assert manifest["integrations"]["rewarded_ads"] == "sdk_required"

    with pytest.raises(ValueError, match="Enable the rewarded-ads"):
        validate_monetization_manifest({
            "addons": {},
            "ads": {"provider": "admob", "app_id": "ca-app-pub-1234567890123456~1234567890", "placements": ["rewarded_continue"]},
        })


def test_monetization_manifest_rejects_invalid_provider_placement_and_admob_id():
    with pytest.raises(ValueError, match="provider is unsupported"):
        validate_monetization_manifest({"ads": {"provider": "unknown"}})
    with pytest.raises(ValueError, match="placement is not supported"):
        validate_monetization_manifest({"addons": {"rewarded_ads": True}, "ads": {"provider": "admob", "app_id": "ca-app-pub-1234567890123456~1234567890", "placements": ["gameplay_overlay"]}})
    with pytest.raises(ValueError, match="valid AdMob app ID"):
        validate_monetization_manifest({"addons": {"rewarded_ads": True}, "ads": {"provider": "admob", "app_id": "fake-id"}})
