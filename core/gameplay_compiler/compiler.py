"""Deterministic gameplay manifest compiler and safe Godot runtime emitters."""
from __future__ import annotations
import json
import math
from pathlib import Path
from typing import Any

RUNTIME_FILES = {
"GameplayDirector.gd": r'''extends Node
class_name GameplayDirector
signal objective_updated(objective_id: String, current: int, required: int)
signal mission_completed(mission_id: String)
signal mission_failed(mission_id: String, reason: String)
signal player_respawned(checkpoint_id: String)
signal game_won
signal game_lost
signal audio_event(event_id: String)

var definition: Dictionary = {}
var progress: Dictionary = {}
var health: int = 100
var max_health: int = 100
var inventory: Dictionary = {}
var checkpoints: Array[String] = []
var last_checkpoint_id: String = ""
var last_checkpoint_position: Vector3 = Vector3.ZERO
var has_checkpoint_position: bool = false
var player_ref: Node3D
var score: int = 0
var completed_missions: Dictionary = {}
var failed_missions: Dictionary = {}
var finished: bool = false
var _audio_events: Dictionary = {}

func configure(gameplay: Dictionary, audio_events: Dictionary = {}) -> void:
    definition = gameplay
    _audio_events = audio_events
    progress.clear()
    completed_missions.clear()
    failed_missions.clear()
    inventory.clear()
    checkpoints.clear()
    score = 0
    finished = false
    max_health = maxi(1, int(definition.get("player", {}).get("health", 100)))
    health = max_health
    for mission in definition.get("missions", []):
        for objective in mission.get("objectives", []):
            progress[objective.id] = 0
func _objective_definition(objective_id: String) -> Dictionary:
    for mission in definition.get("missions", []):
        for objective in mission.get("objectives", []):
            if str(objective.get("id", "")) == objective_id:
                return objective
    return {}
func _objective_requirements_met(objective: Dictionary) -> bool:
    for dependency in objective.get("requires", []):
        var dependency_id := str(dependency)
        var dependency_definition := _objective_definition(dependency_id)
        if dependency_definition.is_empty():
            return false
        if int(progress.get(dependency_id, 0)) < int(dependency_definition.get("required_count", 1)):
            return false
    return true
func _emit_audio_event(event_id: String) -> void:
    if _audio_events.has(event_id):
        audio_event.emit(String(_audio_events[event_id]))

func emit_game_event(event_id: String) -> void:
    _emit_audio_event(event_id)
    for condition in definition.get("failure_conditions", []):
        if typeof(condition) != TYPE_DICTIONARY:
            continue
        if str(condition.get("event", "")) != event_id:
            continue
        if not bool(condition.get("enabled", true)):
            continue
        fail_mission(
            str(condition.get("mission_id", "")),
            str(condition.get("reason", "A configured mission failure condition occurred."))
        )

func _find_objective(objective_id: String) -> Dictionary:
    for mission in definition.get("missions", []):
        for objective in mission.get("objectives", []):
            if str(objective.get("id", "")) == objective_id:
                return {"mission": mission, "objective": objective}
    return {}

func _objective_is_complete(objective: Dictionary) -> bool:
    var objective_id := str(objective.get("id", ""))
    return int(progress.get(objective_id, 0)) >= int(objective.get("required_count", 1))

func _objective_available(mission: Dictionary, objective: Dictionary) -> bool:
    var mission_id := str(mission.get("id", ""))
    if bool(completed_missions.get(mission_id, false)) or failed_missions.has(mission_id):
        return false

    var dependencies = objective.get("dependencies", objective.get("depends_on", []))
    if typeof(dependencies) == TYPE_STRING:
        dependencies = [dependencies]
    if typeof(dependencies) != TYPE_ARRAY:
        return false
    for dependency in dependencies:
        var dependency_data := _find_objective(str(dependency))
        if dependency_data.is_empty():
            return false
        if not _objective_is_complete(dependency_data.objective):
            return false

    if bool(mission.get("sequential", false)):
        for prior in mission.get("objectives", []):
            if str(prior.get("id", "")) == str(objective.get("id", "")):
                break
            # Optional objectives do not block the next mandatory step.
            if not bool(prior.get("optional", false)) and not _objective_is_complete(prior):
                return false
    return true

func advance_objective(objective_id: String, amount: int = 1) -> void:
    if finished or amount <= 0:
        return
    var found := _find_objective(objective_id)
    if found.is_empty():
        return
    var mission: Dictionary = found.mission
    var objective: Dictionary = found.objective
    if not _objective_available(mission, objective):
        return
    var required := maxi(1, int(objective.get("required_count", 1)))
    var current := mini(int(progress.get(objective_id, 0)) + amount, required)
    if current == int(progress.get(objective_id, 0)):
        return
    progress[objective_id] = current
    objective_updated.emit(objective_id, current, required)
    emit_game_event("objective_progress")
    if current >= required:
        emit_game_event("objective_complete")
        _check_missions()

func _apply_mission_rewards(mission: Dictionary) -> void:
    var rewards = mission.get("rewards", mission.get("reward", {}))
    if typeof(rewards) == TYPE_DICTIONARY:
        for reward_key in rewards.keys():
            var key := str(reward_key)
            var amount := int(rewards[reward_key])
            if key == "score":
                score += amount
            elif amount > 0:
                inventory[key] = int(inventory.get(key, 0)) + amount
    elif typeof(rewards) == TYPE_ARRAY:
        for reward in rewards:
            if typeof(reward) != TYPE_DICTIONARY:
                continue
            var key := str(reward.get("item_id", reward.get("id", "")))
            var amount := int(reward.get("amount", 0))
            if key == "score":
                score += amount
            elif not key.is_empty() and amount > 0:
                inventory[key] = int(inventory.get(key, 0)) + amount
    emit_game_event("mission_reward")

func _check_missions() -> void:
    for mission in definition.get("missions", []):
        var mission_id := str(mission.get("id", ""))
        if mission_id.is_empty() or completed_missions.has(mission_id) or failed_missions.has(mission_id):
            continue
        var complete := true
        for objective in mission.get("objectives", []):
            # Optional objectives contribute progress and rewards, but never
            # prevent the creator-defined mandatory mission from completing.
            if bool(objective.get("optional", false)):
                continue
            if not _objective_is_complete(objective):
                complete = false
                break
        if complete:
            completed_missions[mission_id] = true
            _apply_mission_rewards(mission)
            mission_completed.emit(mission_id)

    var all_complete := true
    for mission in definition.get("missions", []):
        for objective in mission.get("objectives", []):
            if bool(objective.get("optional", false)):
                continue
            if int(progress.get(objective.id, 0)) < int(objective.get("required_count", 1)):
                all_complete = false
    if all_complete and not definition.get("missions", []).is_empty():
        win_game()

func collect_item(item_id: String, amount: int = 1) -> bool:
    if finished or item_id.is_empty() or amount < 1:
        return false
    var capacity := maxi(1, int(definition.get("player", {}).get("inventory_capacity", 20)))
    var count := 0
    for value in inventory.values():
        count += int(value)
    if count + amount > capacity:
        return false
    inventory[item_id] = int(inventory.get(item_id, 0)) + amount
    emit_game_event("item_collected")
    return true

func damage_player(amount: int) -> void:
    if finished or amount <= 0:
        return
    health = maxi(0, health - amount)
    emit_game_event("player_damaged")
    if health == 0:
        if has_checkpoint_position:
            respawn_player()
        else:
            lose_game()

func set_player(player: Node3D) -> void:
    player_ref = player

func set_checkpoint(checkpoint_id: String, world_position: Vector3 = Vector3.ZERO) -> void:
    var normalized_id := checkpoint_id.strip_edges()
    if normalized_id.is_empty():
        return
    if not checkpoints.has(normalized_id):
        checkpoints.append(normalized_id)
    last_checkpoint_id = normalized_id
    last_checkpoint_position = world_position
    has_checkpoint_position = true
    emit_game_event("checkpoint_reached")

func respawn_player() -> void:
    if finished or not has_checkpoint_position:
        lose_game()
        return
    health = max_health
    if is_instance_valid(player_ref):
        player_ref.global_position = last_checkpoint_position
        if player_ref is CharacterBody3D:
            player_ref.velocity = Vector3.ZERO
    emit_game_event("player_respawned")
    player_respawned.emit(last_checkpoint_id)

func fail_mission(mission_id: String, reason: String = "Mission failed.") -> void:
    if finished or mission_id.is_empty() or failed_missions.has(mission_id):
        return
    var exists := false
    for mission in definition.get("missions", []):
        if str(mission.get("id", "")) == mission_id:
            exists = true
            break
    if not exists:
        return
    failed_missions[mission_id] = reason
    mission_failed.emit(mission_id, reason)
    # Emit the configured sound directly. Do not re-run failure-condition
    # dispatch from inside a failure handler.
    _emit_audio_event("mission_failed")
    if bool(definition.get("mission_failure_ends_game", false)):
        lose_game()

func win_game() -> void:
    if finished:
        return
    finished = true
    emit_game_event("victory")
    game_won.emit()

func lose_game() -> void:
    if finished:
        return
    finished = true
    emit_game_event("defeat")
    game_lost.emit()

func save_progress(path: String = "user://savegame.json") -> bool:
    var player_position: Array = []
    if is_instance_valid(player_ref):
        var position := player_ref.global_position
        player_position = [position.x, position.y, position.z]
    var data := {
        "schema_version": 2,
        "health": health,
        "max_health": max_health,
        "inventory": inventory,
        "progress": progress,
        "checkpoints": checkpoints,
        "last_checkpoint_id": last_checkpoint_id,
        "last_checkpoint_position": [last_checkpoint_position.x, last_checkpoint_position.y, last_checkpoint_position.z],
        "has_checkpoint_position": has_checkpoint_position,
        "player_position": player_position,
        "score": score,
        "completed_missions": completed_missions,
        "failed_missions": failed_missions,
        "finished": finished
    }
    var file := FileAccess.open(path, FileAccess.WRITE)
    if file == null:
        return false
    file.store_string(JSON.stringify(data))
    file.flush()
    file.close()
    return true

func load_progress(path: String = "user://savegame.json") -> bool:
    if not FileAccess.file_exists(path):
        return false
    var file := FileAccess.open(path, FileAccess.READ)
    if file == null:
        return false
    var parsed = JSON.parse_string(file.get_as_text())
    file.close()
    if typeof(parsed) != TYPE_DICTIONARY:
        return false
    health = clampi(int(parsed.get("health", health)), 0, maxi(1, int(parsed.get("max_health", max_health))))
    max_health = maxi(1, int(parsed.get("max_health", max_health)))
    var loaded_inventory = parsed.get("inventory", {})
    var loaded_progress = parsed.get("progress", progress)
    if typeof(loaded_inventory) != TYPE_DICTIONARY or typeof(loaded_progress) != TYPE_DICTIONARY:
        return false
    inventory = loaded_inventory
    progress = loaded_progress
    score = int(parsed.get("score", score))
    completed_missions = parsed.get("completed_missions", completed_missions)
    failed_missions = parsed.get("failed_missions", failed_missions)
    checkpoints.clear()
    for checkpoint in parsed.get("checkpoints", []):
        checkpoints.append(str(checkpoint))
    last_checkpoint_id = str(parsed.get("last_checkpoint_id", checkpoints.back() if not checkpoints.is_empty() else ""))
    var checkpoint_position = parsed.get("last_checkpoint_position", [])
    if typeof(checkpoint_position) == TYPE_ARRAY and checkpoint_position.size() == 3:
        last_checkpoint_position = Vector3(float(checkpoint_position[0]), float(checkpoint_position[1]), float(checkpoint_position[2]))
        has_checkpoint_position = bool(parsed.get("has_checkpoint_position", true))
    else:
        # Old saves contained checkpoint IDs only; they remain readable, but a
        # location cannot safely be invented for a legacy checkpoint.
        has_checkpoint_position = false
    var saved_position = parsed.get("player_position", [])
    if is_instance_valid(player_ref) and typeof(saved_position) == TYPE_ARRAY and saved_position.size() == 3:
        player_ref.global_position = Vector3(float(saved_position[0]), float(saved_position[1]), float(saved_position[2]))
        if player_ref is CharacterBody3D:
            player_ref.velocity = Vector3.ZERO
    finished = bool(parsed.get("finished", false))
    return true
''',
"PlayerController.gd": r'''extends CharacterBody3D
class_name PGFPlayerController
@export var move_speed: float = 5.0
@export var jump_velocity: float = 4.5
@export var gravity: float = 9.8
@export var director_path: NodePath
var director: Node
func _ready() -> void:
    if not director_path.is_empty():
        director = get_node_or_null(director_path)
func _physics_process(delta: float) -> void:
    var input_vector := Vector2(Input.get_action_strength("move_right") - Input.get_action_strength("move_left"), Input.get_action_strength("move_backward") - Input.get_action_strength("move_forward")).normalized()
    var direction := (global_transform.basis * Vector3(input_vector.x, 0.0, input_vector.y)).normalized()
    velocity.x = direction.x * move_speed
    velocity.z = direction.z * move_speed
    if not is_on_floor():
        velocity.y -= gravity * delta
    elif Input.is_action_just_pressed("jump"):
        velocity.y = jump_velocity
        if is_instance_valid(director):
            director.emit_game_event("player_jump")
    move_and_slide()
    if Input.is_action_just_pressed("interact"):
        _try_interact()
    if Input.is_action_just_pressed("attack"):
        _try_attack()
    if Input.is_action_just_pressed("save_game") and is_instance_valid(director):
        director.save_progress()
func _camera_ray(mask: int, distance: float) -> Dictionary:
    var camera := get_node_or_null("FollowCamera") as Camera3D
    if camera == null:
        return {}
    var start := camera.global_position
    var finish := start - camera.global_transform.basis.z * distance
    var query := PhysicsRayQueryParameters3D.create(start, finish)
    query.collision_mask = mask
    query.collide_with_areas = true
    return get_world_3d().direct_space_state.intersect_ray(query)
func _try_interact() -> void:
    var hit := _camera_ray(2, 5.0)
    if hit.is_empty():
        return
    var target = hit.get("collider")
    if target != null and target.has_method("pgf_interact"):
        target.pgf_interact(self)
func _try_attack() -> void:
    var hit := _camera_ray(4, 3.0)
    if hit.is_empty():
        return
    var target = hit.get("collider")
    if target != null and target.has_method("take_damage"):
        target.take_damage(25)
func interact_with(target: Node) -> void:
    if target != null and target.has_method("pgf_interact"):
        target.pgf_interact(self)
''',
"ActorBehaviour.gd": r'''extends Node
class_name PGFActorBehaviour
enum Mode { IDLE, PATROL, GUARD, CHASE, ATTACK }
@export var mode: Mode = Mode.IDLE
@export var move_speed: float = 2.5
@export var detection_range: float = 10.0
@export var attack_range: float = 1.8
@export var damage: int = 10
@export var patrol_points: Array[Vector3] = []
var _patrol_index: int = 0
var _target: Node3D
var _body: CharacterBody3D
func _ready() -> void:
    _body = get_parent() as CharacterBody3D
func set_target(target: Node3D) -> void:
    _target = target
func _physics_process(delta: float) -> void:
    if _body == null:
        return
    if mode == Mode.IDLE or mode == Mode.GUARD:
        _body.velocity.x = move_toward(_body.velocity.x, 0.0, move_speed * delta)
        _body.velocity.z = move_toward(_body.velocity.z, 0.0, move_speed * delta)
    elif mode == Mode.PATROL:
        _patrol(delta)
    elif mode == Mode.CHASE or mode == Mode.ATTACK:
        _pursue(delta)
    _body.move_and_slide()
func _patrol(delta: float) -> void:
    if patrol_points.is_empty():
        return
    var destination: Vector3 = patrol_points[_patrol_index]
    var direction := destination - _body.global_position
    if direction.length() < 0.5:
        _patrol_index = (_patrol_index + 1) % patrol_points.size()
        return
    direction.y = 0.0
    direction = direction.normalized()
    _body.velocity.x = direction.x * move_speed
    _body.velocity.z = direction.z * move_speed
func _pursue(delta: float) -> void:
    if not is_instance_valid(_target):
        return
    var offset := _target.global_position - _body.global_position
    var distance := offset.length()
    if distance <= attack_range:
        if _target.has_method("take_damage"):
            _target.take_damage(damage)
        return
    if distance <= detection_range:
        offset.y = 0.0
        var direction := offset.normalized()
        _body.velocity.x = direction.x * move_speed
        _body.velocity.z = direction.z * move_speed
''',
"AudioEventRouter.gd": r'''extends Node
class_name PGFAudioEventRouter
@export var director_path: NodePath
@export var cue_players: Dictionary = {}
var director: Node
func _ready() -> void:
    director = get_node_or_null(director_path)
    if is_instance_valid(director) and director.has_signal("audio_event"):
        director.audio_event.connect(_play_cue)
func _play_cue(cue_id: String) -> void:
    var player = cue_players.get(cue_id)
    if player is AudioStreamPlayer or player is AudioStreamPlayer3D:
        player.play()
'''
}

def _validate_actor_navigation_config(spec: dict[str, Any]) -> None:
    """Reject malformed creator-authored patrol and guard navigation data."""
    actors = spec.get("actor_behaviours", [])
    if not isinstance(actors, list):
        raise ValueError("actor_behaviours must be a list")

    def _point(value: Any, field: str) -> None:
        if not isinstance(value, (list, tuple)) or len(value) != 3:
            raise ValueError(f"{field} must contain exactly three coordinates")
        for coordinate in value:
            if isinstance(coordinate, bool) or not isinstance(coordinate, (int, float)) or not math.isfinite(float(coordinate)):
                raise ValueError(f"{field} coordinates must be finite numbers")

    for index, actor in enumerate(actors):
        if not isinstance(actor, dict):
            raise ValueError(f"actor_behaviours[{index}] must be an object")
        waypoints = actor.get("patrol_waypoints", [])
        if not isinstance(waypoints, list):
            raise ValueError(f"actor_behaviours[{index}].patrol_waypoints must be a list")
        if len(waypoints) > 128:
            raise ValueError(f"actor_behaviours[{index}] cannot define more than 128 patrol waypoints")
        for waypoint_index, waypoint in enumerate(waypoints):
            _point(waypoint, f"actor_behaviours[{index}].patrol_waypoints[{waypoint_index}]")
        if "patrol_radius" in actor:
            radius = actor["patrol_radius"]
            if isinstance(radius, bool) or not isinstance(radius, (int, float)) or not math.isfinite(float(radius)) or not 0.5 <= float(radius) <= 100.0:
                raise ValueError(f"actor_behaviours[{index}].patrol_radius must be between 0.5 and 100")
        guard_zone = actor.get("guard_zone")
        if guard_zone is not None:
            if not isinstance(guard_zone, dict):
                raise ValueError(f"actor_behaviours[{index}].guard_zone must be an object")
            if "center" in guard_zone:
                _point(guard_zone["center"], f"actor_behaviours[{index}].guard_zone.center")
            if "radius" in guard_zone:
                radius = guard_zone["radius"]
                if isinstance(radius, bool) or not isinstance(radius, (int, float)) or not math.isfinite(float(radius)) or not 0.0 <= float(radius) <= 500.0:
                    raise ValueError(f"actor_behaviours[{index}].guard_zone.radius must be between 0 and 500")
                center = guard_zone.get("center")
                if center is not None and float(radius) > 0.0:
                    for waypoint_index, waypoint in enumerate(waypoints):
                        distance = math.hypot(float(waypoint[0]) - float(center[0]), float(waypoint[2]) - float(center[2]))
                        if distance > float(radius):
                            raise ValueError(
                                f"actor_behaviours[{index}].patrol_waypoints[{waypoint_index}] lies outside its guard zone"
                            )


def compile_gameplay(output_dir: Path, spec: dict[str, Any], audio_manifest: dict[str, Any]) -> dict[str, Any]:
    _validate_actor_navigation_config(spec)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "gameplay.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
    audio_events = {item["event"]: item["cue_id"] for item in spec.get("audio_bindings", [])}
    (output_dir / "audio-events.json").write_text(json.dumps(audio_events, indent=2), encoding="utf-8")
    runtime_dir = output_dir / "runtime"
    runtime_dir.mkdir(exist_ok=True)
    for name, source in RUNTIME_FILES.items():
        (runtime_dir / name).write_text(source, encoding="utf-8")
    manifest = {"schema_version":"1.0","compiler":"PGF Deterministic Gameplay Compiler v1","creator_authored":True,
      "gameplay_spec":"gameplay.json","audio_events":"audio-events.json",
      "runtime_files":[f"runtime/{name}" for name in RUNTIME_FILES],
      "mission_count":len(spec["missions"]),
      "objective_count":sum(len(m["objectives"]) for m in spec["missions"]),
      "actor_behaviour_count":len(spec.get("actor_behaviours",[])),
      "interaction_count":len(spec.get("interactions",[])),
      "audio_binding_count":len(audio_events),
      "available_audio_cues":[item["id"] for item in audio_manifest.get("effects",[])],
      "requires_creator_review":True,
      "runtime_integration":"Generated Godot scripts and data are ready for assembly; scene-node binding remains an explicit assembly step."}
    (output_dir / "gameplay-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
