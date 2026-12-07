import json
import struct
import pytest
import wave
from pathlib import Path
from subprocess import CompletedProcess
from fastapi.testclient import TestClient

from services.api.main import app
from core.movie_pipeline.models import StageId, StageState
from core.movie_pipeline.service import PipelineStore
from core.gameplay_compiler.compiler import compile_gameplay

client = TestClient(app)

def _write_valid_glb(path: Path) -> None:
    """Write a minimal, structurally valid GLB 2.0 fixture."""
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "asset": {"version": "2.0", "generator": "Nexora assembly test fixture"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "FixtureRoot"}],
    }
    payload = json.dumps(document, separators=(",", ":")).encode("utf-8")
    payload += b" " * ((4 - len(payload) % 4) % 4)
    total_length = 12 + 8 + len(payload)
    path.write_bytes(
        struct.pack("<III", 0x46546C67, 2, total_length)
        + struct.pack("<II", len(payload), 0x4E4F534A)
        + payload
    )


def _fixture(tmp_path, monkeypatch, *, gameplay_approved=True):
    from core.project_engine.manager import ProjectManager
    import core.movie_pipeline.assembly as assembly
    local_manager = ProjectManager(tmp_path / "projects")
    monkeypatch.setattr("services.api.main.manager", local_manager)
    monkeypatch.setattr(assembly.shutil, "which", lambda _name: "/usr/bin/godot")
    def _mock_godot_run(*args, **kwargs):
        command = args[0]
        output = "PGF_RUNTIME_READY_OK" if "--quit-after" in command else "PGF_ASSEMBLY_SMOKE_OK"
        return CompletedProcess(command, 0, output, "")
    monkeypatch.setattr(assembly.subprocess, "run", _mock_godot_run)
    project = client.post("/api/projects", json={"name":"Assembly Integration Test","seed":91}).json()
    pid = project["id"]
    client.post(f"/api/projects/{pid}/movie-pipeline", json={"rights":{
        "has_video_rights":False,"has_photo_rights":True,"likeness_consent":True,"accepts_original_assets_only":True
    }})
    folder = local_manager.path_for(pid)
    store = PipelineStore(folder)
    pipeline = store.load()
    for record in pipeline.stages:
        if record.stage in (StageId.ANALYSIS, StageId.PLAYER, StageId.ENVIRONMENT, StageId.ACTORS_PROPS, StageId.AUDIO):
            record.state = StageState.APPROVED
        elif record.stage == StageId.GAMEPLAY:
            record.state = StageState.APPROVED if gameplay_approved else StageState.REVIEW
        elif record.stage == StageId.ASSEMBLY:
            record.state = StageState.READY
    store.save(pipeline)
    root = store.folder
    def write(rel, content=b"fixture-glb"):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path
    _write_valid_glb(root / "player/revision-0/player-avatar.glb")
    _write_valid_glb(root / "environment/environment.glb")
    write("environment/world-spec.json", json.dumps({"dimensions":[48,48,48],"terrain":{"segments":8,"amplitude":1,"frequency":0.03},"landmarks":[],"props":[]}).encode())
    _write_valid_glb(root / "actors-props/revision-0/actors-props.glb")
    actors_manifest = {"actors":[{"id":"guard-1","rig":"guard-1_rig"}],"props":[{"id":"key-1"}]}
    write("actors-props/revision-0/actors-props.manifest.json", json.dumps(actors_manifest).encode())
    actors_spec = {"actors":[{"id":"guard-1","position":[2,0,0],"scale":1}],"props":[{"id":"key-1","position":[1,0,0],"scale":1}]}
    write("actors-props/revision-0/actors-props.json", json.dumps(actors_spec).encode())
    audio_dir = root / "audio/revision-0"
    audio_dir.mkdir(parents=True)
    with wave.open(str(audio_dir / "pickup.wav"), "wb") as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(22050); wav.writeframes(b"\x00\x00" * 128)
    audio_manifest = {"effects":[{"id":"pickup-sfx","file":"pickup.wav"}],"music":None}
    write("audio/revision-0/audio-manifest.json", json.dumps(audio_manifest).encode())
    spec = {"player":{"move_speed":5,"jump_velocity":4.5,"gravity":9.8,"health":100,"inventory_capacity":10},
      "missions":[{"id":"mission-1","title":"Find the key","description":"Collect the key","objectives":[
        {"id":"collect-key","title":"Collect key","description":"Pick up the key","kind":"collect","target_id":"key-1","required_count":1}]}],
      "actor_behaviours":[{"actor_id":"guard-1","behaviour":"patrol","move_speed":2.5,"detection_range":10,"attack_range":1.8,"damage":10}],
      "interactions":[{"prop_id":"key-1","action":"collect","objective_id":"collect-key","item_id":"key"}],
      "audio_bindings":[{"event":"objective_complete","cue_id":"pickup-sfx"}],
      "win_condition":"all_objectives_complete","lose_condition":"health_depleted"}
    gameplay_dir = root / "gameplay/revision-0"
    compile_gameplay(gameplay_dir, spec, audio_manifest)
    return pid, folder, root

def test_assembly_requires_gameplay_approval(tmp_path, monkeypatch):
    pid, _folder, _root = _fixture(tmp_path, monkeypatch, gameplay_approved=False)
    response = client.post(f"/api/projects/{pid}/movie-pipeline/assembly/build")
    assert response.status_code == 409
    assert "Approve" in response.json()["detail"]

def test_assembly_copies_assets_wires_runtime_and_enters_review(tmp_path, monkeypatch):
    pid, folder, root = _fixture(tmp_path, monkeypatch)
    response = client.post(f"/api/projects/{pid}/movie-pipeline/assembly/build")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["assembled"] is True
    assert data["validation"]["editor_import"] == "passed"
    assert data["validation"]["gameplay_e2e"] == "passed"
    assert data["mission_count"] == 1 and data["objective_count"] == 1
    game = folder / "game"
    for path in ["project.godot","main.tscn","assets/player-avatar.glb","assets/environment.glb",
                 "assets/actors-props.glb","assets/audio/pickup.wav","scripts/ActorHitbox.gd",
                 "scripts/InteractableProp.gd","scripts/main.gd","gameplay/gameplay.json"]:
        assert (game / path).is_file(), path
    pipeline = PipelineStore(folder).load()
    assert next(item for item in pipeline.stages if item.stage == StageId.ASSEMBLY).state == StageState.REVIEW
    download = client.get(f"/api/projects/{pid}/movie-pipeline/assembly/download")
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("application/zip")

def test_assembly_download_rejects_symlinked_files(tmp_path, monkeypatch):
    import zipfile

    pid, folder, _root = _fixture(tmp_path, monkeypatch)
    response = client.post(f"/api/projects/{pid}/movie-pipeline/assembly/build")
    assert response.status_code == 200, response.text

    outside_secret = tmp_path / "outside-secret.txt"
    outside_secret.write_text("must never enter a creator game archive", encoding="utf-8")
    linked_file = folder / "game" / "assets" / "external-secret.txt"
    linked_file.symlink_to(outside_secret)

    download = client.get(f"/api/projects/{pid}/movie-pipeline/assembly/download")
    assert download.status_code == 409
    assert "symbolic link" in download.json()["detail"].lower()
    assert not (folder / "assembled-game.zip").exists()
    assert not list(folder.glob(".assembled-game-*.zip"))


def test_assembly_download_rejects_symlinked_game_directory(tmp_path, monkeypatch):
    pid, folder, _root = _fixture(tmp_path, monkeypatch)
    response = client.post(f"/api/projects/{pid}/movie-pipeline/assembly/build")
    assert response.status_code == 200, response.text

    game = folder / "game"
    moved_game = folder / "game-original"
    game.rename(moved_game)
    game.symlink_to(moved_game, target_is_directory=True)

    download = client.get(f"/api/projects/{pid}/movie-pipeline/assembly/download")
    assert download.status_code == 409
    assert "safe local directory" in download.json()["detail"].lower()



def test_assembly_rejects_runtime_that_never_reaches_ready_state(tmp_path, monkeypatch):
    import core.movie_pipeline.assembly as assembly

    pid, folder, _root = _fixture(tmp_path, monkeypatch)

    def _runtime_without_ready_marker(*args, **kwargs):
        command = args[0]
        output = "PGF_ASSEMBLY_SMOKE_OK" if any("assembly_smoke.gd" in str(part) for part in command) else ""
        return CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(assembly.subprocess, "run", _runtime_without_ready_marker)
    response = client.post(f"/api/projects/{pid}/movie-pipeline/assembly/build")

    assert response.status_code == 500
    assert "runtime smoke test failed" in response.json()["detail"].lower()
    assert not (folder / "game").exists()
    assert not list(folder.glob(".game-staging-*"))


def test_assembly_rejects_manifest_path_traversal(tmp_path, monkeypatch):
    pid, folder, root = _fixture(tmp_path, monkeypatch)
    manifest = root / "audio/revision-0/audio-manifest.json"
    manifest.write_text(json.dumps({"effects":[{"id":"bad","file":"../../outside.wav"}],"music":None}))
    response = client.post(f"/api/projects/{pid}/movie-pipeline/assembly/build")
    assert response.status_code == 500
    assert "assembly failed" in response.json()["detail"].lower()


def test_failed_assembly_preserves_previous_game_directory(tmp_path, monkeypatch):
    pid, folder, root = _fixture(tmp_path, monkeypatch)
    previous_game = folder / "game"
    previous_game.mkdir()
    marker = previous_game / "previous-approved-build.txt"
    marker.write_text("approved build must survive failed regeneration", encoding="utf-8")
    manifest = root / "audio/revision-0/audio-manifest.json"
    manifest.write_text(json.dumps({
        "effects": [{"id": "bad", "file": "../../outside.wav"}],
        "music": None
    }), encoding="utf-8")
    response = client.post(f"/api/projects/{pid}/movie-pipeline/assembly/build")
    assert response.status_code == 500
    assert marker.is_file()
    assert marker.read_text(encoding="utf-8") == "approved build must survive failed regeneration"
    assert not list(folder.glob(".game-staging-*"))


def test_generated_actor_runtime_has_explicit_npc_state_machine():
    """Keep NPC behaviour deterministic and avoid the previous sine-only patrol."""
    from core.movie_pipeline.assembly import _actor_script

    source = _actor_script()
    for state in ("IDLE", "PATROL", "GUARD", "ALERT", "CHASE", "ATTACK", "RETURN", "DEAD"):
        assert state in source
    for capability in (
        "func configure(", "func _physics_process(", "func _patrol(",
        "func _return_to_post(", "func _attack_target(", "func take_damage(",
        "func _defeat(", "lost_target_grace", "attack_cooldown",
    ):
        assert capability in source
    assert "director.advance_objective" in source
    assert "func _process(" not in source


def test_generated_actor_uses_navigation_agent_with_safe_fallback():
    """NPCs use registered Godot navigation maps without breaking map-less projects."""
    from core.movie_pipeline.assembly import _actor_script

    source = _actor_script()
    assert "NavigationAgent3D.new()" in source
    assert "navigation_agent.target_position = destination" in source
    assert "NavigationServer3D.map_get_iteration_id(map) > 0" in source
    assert "navigation_agent.get_next_path_position()" in source
    assert "No baked/registered navigation map" in source
    assert "func _navigate_toward(" in source



def test_generated_navigation_builder_uses_terrain_and_carves_world_obstacles():
    from core.movie_pipeline.assembly import _runtime_main

    source = _runtime_main()
    assert "_build_navigation()" in source
    assert "NavigationRegion3D.new()" in source
    assert "NavigationMeshSourceGeometryData3D.new()" in source
    assert "bake_from_source_geometry_data_async" in source
    assert "await _build_navigation()" in source
    assert "source_geometry.add_faces(terrain_navigation_faces, Transform3D.IDENTITY)" in source
    assert "add_projected_obstruction" in source
    assert 'landmark.get("footprint", [8.0, 8.0, 8.0])' in source
    assert "navigation_mesh.get_polygon_count() <= 0" in source
    assert "map_get_iteration_id(navigation_map)" in source
    assert "var navigation_map: RID =" in source
    assert source.count("func _build_navigation() -> void:") == 1
    assert source.count("func _on_navigation_bake_completed() -> void:") == 1


def test_generated_npc_runtime_uses_creator_patrol_waypoints_and_guard_zones():
    from core.movie_pipeline.assembly import _actor_script, _runtime_main

    actor_source = _actor_script()
    runtime_source = _runtime_main()
    assert 'config.get("patrol_waypoints", [])' in actor_source
    assert 'config.get("guard_zone", {})' in actor_source
    assert "func _patrol(delta: float)" in actor_source
    assert "patrol_waypoint_index" in actor_source
    assert "guard_zone_center" in actor_source
    assert "func _guard_zone(delta: float)" in actor_source
    assert "guard_zone_radius * 0.9" in actor_source
    assert actor_source.count("var patrol_waypoints: Array[Vector3] = []") == 1
    assert actor_source.count("var patrol_waypoint_index := 0") == 1
    assert "guard_post" not in actor_source
    assert "guard_radius" not in actor_source
    assert 'if behaviour == "guard" and guard_zone_radius > 0.0:' in actor_source
    assert 'actor_config["patrol_waypoints"] = actor_descriptor.get(' in runtime_source
    assert 'actor_config["guard_zone"] = actor_descriptor.get(' in runtime_source

    import inspect
    from core.movie_pipeline.assembly import _assemble_movie_game_into
    assembly_source = inspect.getsource(_assemble_movie_game_into)
    assert "NavigationSmokeNPC_A" in assembly_source
    assert "NavigationSmokeNPC_B" in assembly_source
