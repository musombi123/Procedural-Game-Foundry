import json
from fastapi.testclient import TestClient
from services.api.main import app, manager
from core.movie_pipeline.models import StageId, StageState
from core.movie_pipeline.service import PipelineStore

client = TestClient(app)

def _project(tmp_path, monkeypatch):
    from core.project_engine.manager import ProjectManager
    local_manager = ProjectManager(tmp_path / "projects")
    monkeypatch.setattr("services.api.main.manager", local_manager)
    project = client.post("/api/projects", json={"name":"Gameplay Compiler Test","seed":12}).json()
    pid = project["id"]
    client.post(f"/api/projects/{pid}/movie-pipeline", json={"rights":{
        "has_video_rights":False,"has_photo_rights":True,"likeness_consent":True,"accepts_original_assets_only":True
    }})
    folder = local_manager.path_for(pid)
    store = PipelineStore(folder)
    pipeline = store.load()
    for record in pipeline.stages:
        record.state = StageState.APPROVED if record.stage in (StageId.ANALYSIS,StageId.PLAYER,StageId.ENVIRONMENT,StageId.ACTORS_PROPS,StageId.AUDIO) else StageState.READY if record.stage == StageId.GAMEPLAY else StageState.LOCKED
    store.save(pipeline)
    root = store.folder
    (root / "story.json").write_text(json.dumps({"title":"Creator story"}))
    environment = root / "environment"
    environment.mkdir(parents=True, exist_ok=True)
    (environment / "world-spec.json").write_text(json.dumps({
        "dimensions": [48, 48, 48],
        "navigation": {"generate_walkable_surface": True}
    }))
    actors = root / "actors-props" / "revision-0"
    actors.mkdir(parents=True)
    (actors / "actors-props.manifest.json").write_text(json.dumps({"actors":[{"id":"guard-1"},{"id":"guard-2"}],"props":[{"id":"key-1"}]}))
    audio = root / "audio" / "revision-0"
    audio.mkdir(parents=True)
    (audio / "audio-manifest.json").write_text(json.dumps({"effects":[{"id":"jump-sfx"}]}))
    return pid, root

def _spec():
    return {"player":{"move_speed":5,"jump_velocity":4.5,"gravity":9.8,"health":100,"inventory_capacity":12},
      "missions":[{"id":"mission-1","title":"Escape","description":"Find the exit","objectives":[
        {"id":"find-key","title":"Find key","description":"Collect the key","kind":"collect","target_id":"key-1","required_count":1}]}],
      "actor_behaviours":[{"actor_id":"guard-1","behaviour":"patrol"}],
      "interactions":[{"prop_id":"key-1","action":"collect","objective_id":"find-key","item_id":"brass-key"}],
      "audio_bindings":[{"event":"player_jump","cue_id":"jump-sfx"}],
      "win_condition":"all_objectives_complete","lose_condition":"health_depleted"}

def test_compiles_runtime_and_enters_review(tmp_path, monkeypatch):
    pid, root = _project(tmp_path, monkeypatch)
    response = client.post(f"/api/projects/{pid}/movie-pipeline/gameplay/compile", json=_spec())
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["compiled"] is True and data["mission_count"] == 1 and data["objective_count"] == 1
    assert data["audio_binding_count"] == 1 and data["requires_creator_review"] is True
    output = root / "gameplay" / "revision-0"
    assert (output / "gameplay.json").is_file()
    assert "jump-sfx" in (output / "audio-events.json").read_text()
    assert (output / "runtime" / "GameplayDirector.gd").is_file()
    assert PipelineStore(root.parent).load().stages[5].state == StageState.REVIEW

def test_rejects_missing_upstream_approval(tmp_path, monkeypatch):
    pid, root = _project(tmp_path, monkeypatch)
    store = PipelineStore(root.parent)
    pipeline = store.load()
    next(item for item in pipeline.stages if item.stage == StageId.AUDIO).state = StageState.REVIEW
    store.save(pipeline)
    response = client.post(f"/api/projects/{pid}/movie-pipeline/gameplay/compile", json=_spec())
    assert response.status_code == 409

def test_rejects_unknown_actor_prop_and_audio_refs(tmp_path, monkeypatch):
    pid, root = _project(tmp_path, monkeypatch)
    spec = _spec(); spec["actor_behaviours"][0]["actor_id"] = "missing"
    assert client.post(f"/api/projects/{pid}/movie-pipeline/gameplay/compile", json=spec).status_code == 422
    spec = _spec(); spec["interactions"][0]["prop_id"] = "missing"
    assert client.post(f"/api/projects/{pid}/movie-pipeline/gameplay/compile", json=spec).status_code == 422
    spec = _spec(); spec["audio_bindings"][0]["cue_id"] = "missing"
    assert client.post(f"/api/projects/{pid}/movie-pipeline/gameplay/compile", json=spec).status_code == 422

def test_rejects_duplicate_objective_ids(tmp_path, monkeypatch):
    pid, root = _project(tmp_path, monkeypatch)
    spec = _spec()
    spec["missions"].append({"id":"mission-2","title":"Second","description":"More","objectives":[
      {"id":"find-key","title":"Duplicate","description":"Duplicate","kind":"reach"}]})
    assert client.post(f"/api/projects/{pid}/movie-pipeline/gameplay/compile", json=spec).status_code == 422


def test_compiles_optional_and_dependency_gated_objectives(tmp_path, monkeypatch):
    pid, root = _project(tmp_path, monkeypatch)
    spec = _spec()
    spec["missions"][0]["objectives"].append({
        "id": "bonus-cache", "title": "Find bonus cache",
        "description": "Optional reward objective", "kind": "interact",
        "target_id": "key-1", "required_count": 1,
        "optional": True, "requires": ["find-key"]
    })
    response = client.post(f"/api/projects/{pid}/movie-pipeline/gameplay/compile", json=spec)
    assert response.status_code == 200, response.text
    output = root / "gameplay" / "revision-0"
    compiled = json.loads((output / "gameplay.json").read_text())
    bonus = compiled["missions"][0]["objectives"][1]
    assert bonus["optional"] is True
    assert bonus["requires"] == ["find-key"]
    director = (output / "runtime" / "GameplayDirector.gd").read_text()
    player = (output / "runtime" / "PlayerController.gd").read_text()
    assert "_objective_requirements_met" in director
    assert 'bool(objective.get("optional", false))' in director
    assert '_try_interact()' in player and '_try_attack()' in player
    assert 'director.save_progress()' in player


def test_rejects_objective_dependency_cycles(tmp_path, monkeypatch):
    pid, root = _project(tmp_path, monkeypatch)
    spec = _spec()
    spec["missions"][0]["objectives"][0]["requires"] = ["follow-up"]
    spec["missions"][0]["objectives"].append({
        "id": "follow-up", "title": "Follow up",
        "description": "Must not cycle", "kind": "reach",
        "requires": ["find-key"]
    })
    response = client.post(f"/api/projects/{pid}/movie-pipeline/gameplay/compile", json=spec)
    assert response.status_code == 422
    assert "dependency cycle" in response.text.lower()


def test_compiles_creator_patrol_waypoints_and_guard_zone(tmp_path, monkeypatch):
    pid, root = _project(tmp_path, monkeypatch)
    spec = _spec()
    spec["actor_behaviours"][0]["patrol_waypoints"] = [
        {"id": "west-gate", "position": [-14, 0, -8]},
        {"id": "west-ridge", "position": [-14, 0, 8]},
    ]
    spec["actor_behaviours"].append({
        "actor_id": "guard-2", "behaviour": "guard",
        "guard_zone": {"center": [14, 0, 0], "radius": 9}
    })
    response = client.post(f"/api/projects/{pid}/movie-pipeline/gameplay/compile", json=spec)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["patrol_waypoint_count"] == 2
    assert data["guard_zone_count"] == 1
    compiled = json.loads((root / "gameplay" / "revision-0" / "gameplay.json").read_text())
    assert compiled["actor_behaviours"][0]["patrol_waypoints"][1]["position"] == [-14, 0, 8]
    assert compiled["actor_behaviours"][1]["guard_zone"]["radius"] == 9


def test_rejects_invalid_patrol_route_and_guard_zone_shape(tmp_path, monkeypatch):
    pid, _root = _project(tmp_path, monkeypatch)
    spec = _spec()
    spec["actor_behaviours"][0]["patrol_waypoints"] = [
        {"id": "one-point", "position": [-10, 0, 0]}
    ]
    response = client.post(f"/api/projects/{pid}/movie-pipeline/gameplay/compile", json=spec)
    assert response.status_code == 422
    spec = _spec()
    spec["actor_behaviours"][0]["guard_zone"] = {"center": [0, 0, 0], "radius": 8}
    response = client.post(f"/api/projects/{pid}/movie-pipeline/gameplay/compile", json=spec)
    assert response.status_code == 422


def test_rejects_npc_routes_outside_approved_world_bounds(tmp_path, monkeypatch):
    pid, _root = _project(tmp_path, monkeypatch)
    spec = _spec()
    spec["actor_behaviours"][0]["patrol_waypoints"] = [
        {"id": "outside-west", "position": [-25, 0, 0]},
        {"id": "inside-west", "position": [-12, 0, 6]},
    ]
    response = client.post(f"/api/projects/{pid}/movie-pipeline/gameplay/compile", json=spec)
    assert response.status_code == 422
    assert "outside the approved world dimensions" in response.text
