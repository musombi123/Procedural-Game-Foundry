"""Approval-gated assembly of the staged movie pipeline into a playable Godot project."""
from __future__ import annotations

import json
import shutil
import subprocess
import zipfile
from pathlib import Path
from uuid import uuid4
from typing import Any

from fastapi import APIRouter, HTTPException
from core.movie_pipeline.models import StageId, StageState
from core.movie_pipeline.service import PipelineStore

APPROVED_INPUTS = (
    StageId.ANALYSIS, StageId.PLAYER, StageId.ENVIRONMENT,
    StageId.ACTORS_PROPS, StageId.AUDIO, StageId.GAMEPLAY,
)


def _inside(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    resolved_root = root.resolve()
    if resolved_root not in candidate.parents or not candidate.is_file():
        raise FileNotFoundError(relative)
    return candidate


def _copy(source: Path, destination: Path) -> str:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return str(destination)


def _runtime_main() -> str:
    return r'''extends Node3D

const DIRECTOR_SCRIPT = preload("res://scripts/runtime/GameplayDirector.gd")
const PLAYER_SCRIPT = preload("res://scripts/runtime/PlayerController.gd")
const ACTOR_SCRIPT = preload("res://scripts/ActorBehaviour.gd")
const PROP_SCRIPT = preload("res://scripts/InteractableProp.gd")

signal runtime_initialized

var gameplay: Dictionary = {}
var actor_spec: Dictionary = {}
var audio_manifest: Dictionary = {}
var world_spec: Dictionary = {}
var audio_players: Dictionary = {}
var player: CharacterBody3D
var director: Node
var navigation_enabled := false
var navigation_region: NavigationRegion3D
var navigation_mesh: NavigationMesh
var navigation_source: NavigationMeshSourceGeometryData3D
var navigation_bake_complete := false
var navigation_blocker_count := 0
var navigation_failure := ""

func _ready() -> void:
    gameplay = _read_json("res://gameplay/gameplay.json")
    actor_spec = _read_json("res://gameplay/actors-props.json")
    audio_manifest = _read_json("res://gameplay/audio-manifest.json")
    world_spec = _read_json("res://gameplay/world-spec.json")
    navigation_enabled = bool(world_spec.get("navigation", {}).get("generate_walkable_surface", false))
    if navigation_enabled:
        navigation_source = NavigationMeshSourceGeometryData3D.new()
    _configure_input()
    _create_lighting()
    _instance_environment()
    _create_terrain_collision()
    _create_environment_colliders()
    _create_floor_safety_collision()
    if navigation_enabled:
        await _bake_navigation_mesh()
    _create_director()
    _create_player()
    _instance_actors_and_props()
    _create_audio()
    _create_hud()
    runtime_initialized.emit()

func _read_json(path: String) -> Dictionary:
    if not FileAccess.file_exists(path):
        push_error("Required assembled data missing: " + path)
        return {}
    var parsed = JSON.parse_string(FileAccess.get_file_as_string(path))
    return parsed if typeof(parsed) == TYPE_DICTIONARY else {}

func _configure_input() -> void:
    _bind_key("move_forward", KEY_W)
    _bind_key("move_backward", KEY_S)
    _bind_key("move_left", KEY_A)
    _bind_key("move_right", KEY_D)
    _bind_key("jump", KEY_SPACE)
    _bind_key("interact", KEY_E)
    _bind_key("attack", KEY_F)
    _bind_key("save_game", KEY_F5)

func _bind_key(action: String, key: Key) -> void:
    if not InputMap.has_action(action):
        InputMap.add_action(action)
    var event := InputEventKey.new()
    event.physical_keycode = key
    InputMap.action_add_event(action, event)

func _create_lighting() -> void:
    var sun := DirectionalLight3D.new()
    sun.rotation_degrees = Vector3(-48, -28, 0)
    sun.light_energy = 1.2
    add_child(sun)
    var environment := WorldEnvironment.new()
    var settings := Environment.new()
    settings.background_mode = Environment.BG_SKY
    var sky := Sky.new()
    var sky_material := ProceduralSkyMaterial.new()
    sky_material.sky_top_color = Color("#142c49")
    sky_material.sky_horizon_color = Color("#9bb8c4")
    sky.sky_material = sky_material
    settings.sky = sky
    settings.ambient_light_source = Environment.AMBIENT_SOURCE_SKY
    settings.ambient_light_energy = 0.6
    environment.environment = settings
    add_child(environment)

func _instance_environment() -> void:
    var packed := load("res://assets/environment.glb") as PackedScene
    if packed == null:
        push_error("Environment GLB could not be imported")
        return
    var instance := packed.instantiate()
    instance.name = "EnvironmentAsset"
    add_child(instance)

func _create_terrain_collision() -> void:
    var dimensions: Array = world_spec.get("dimensions", [96, 48, 96])
    var terrain: Dictionary = world_spec.get("terrain", {})
    var width := float(dimensions[0])
    var depth := float(dimensions[2])
    var segments := clampi(int(terrain.get("segments", 64)), 8, 160)
    var amplitude := float(terrain.get("amplitude", 4.0))
    var frequency := float(terrain.get("frequency", 0.035))
    var faces := PackedVector3Array()
    var vertices: Array[Vector3] = []
    for z in range(segments + 1):
        for x in range(segments + 1):
            var px := (float(x) / segments - 0.5) * width
            var pz := (float(z) / segments - 0.5) * depth
            var height := amplitude * (sin(px * frequency) * cos(pz * frequency) * 0.55 + sin((px + pz) * frequency * 0.6) * 0.25)
            vertices.append(Vector3(px, height, pz))
    for z in range(segments):
        for x in range(segments):
            var a := z * (segments + 1) + x
            var b := a + 1
            var d := a + segments + 1
            var e := d + 1
            faces.append_array(PackedVector3Array([vertices[a], vertices[d], vertices[b], vertices[b], vertices[d], vertices[e]]))
    var body := StaticBody3D.new()
    body.name = "GeneratedTerrainCollision"
    var collision := CollisionShape3D.new()
    var shape := ConcavePolygonShape3D.new()
    shape.set_faces(faces)
    collision.shape = shape
    body.add_child(collision)
    add_child(body)
    if navigation_enabled and is_instance_valid(navigation_source):
        navigation_source.add_faces(faces, Transform3D.IDENTITY)

func _add_navigation_obstruction(center: Vector3, size: Vector3) -> void:
    if not navigation_enabled or not is_instance_valid(navigation_source):
        return
    if size.x <= 0.0 or size.y <= 0.0 or size.z <= 0.0:
        return
    var half_x := size.x * 0.5
    var half_z := size.z * 0.5
    var outline := PackedVector3Array([
        Vector3(center.x - half_x, 0.0, center.z - half_z),
        Vector3(center.x + half_x, 0.0, center.z - half_z),
        Vector3(center.x + half_x, 0.0, center.z + half_z),
        Vector3(center.x - half_x, 0.0, center.z + half_z),
    ])
    navigation_source.add_projected_obstruction(outline, center.y - size.y * 0.5, size.y, false)
    navigation_blocker_count += 1

func _create_environment_colliders() -> void:
    for landmark in world_spec.get("landmarks", []):
        if not bool(landmark.get("collision", true)):
            continue
        var position_data: Array = landmark.get("position", [0, 0, 0])
        var footprint: Array = landmark.get("footprint", [8, 8, 8])
        var size := Vector3(float(footprint[0]), float(footprint[1]), float(footprint[2]))
        var center := Vector3(float(position_data[0]), float(position_data[1]) + size.y * 0.5, float(position_data[2]))
        var body := StaticBody3D.new()
        body.name = "Collision_" + str(landmark.get("id", "landmark"))
        body.position = center
        var collision := CollisionShape3D.new()
        var shape := BoxShape3D.new()
        shape.size = size
        collision.shape = shape
        body.add_child(collision)
        add_child(body)
        if bool(landmark.get("navigation_blocker", true)):
            _add_navigation_obstruction(center, size)
    for prop in world_spec.get("props", []):
        if not bool(prop.get("collision", true)):
            continue
        var position_data: Array = prop.get("position", [0, 0, 0])
        var scale := clampf(float(prop.get("scale", 1.0)), 0.1, 20.0)
        var geometry := str(prop.get("geometry", "crate"))
        var size := Vector3.ONE * scale
        if geometry == "tree":
            size = Vector3(2.2 * scale, 4.8 * scale, 2.2 * scale)
        elif geometry == "beacon":
            size = Vector3(0.8 * scale, 3.4 * scale, 0.8 * scale)
        var center := Vector3(float(position_data[0]), float(position_data[1]) + size.y * 0.5, float(position_data[2]))
        var body := StaticBody3D.new()
        body.name = "Collision_" + str(prop.get("id", "world-prop"))
        body.position = center
        var collision := CollisionShape3D.new()
        var shape := BoxShape3D.new()
        shape.size = size
        collision.shape = shape
        body.add_child(collision)
        add_child(body)
        if bool(prop.get("navigation_blocker", true)):
            _add_navigation_obstruction(center, size)

func _on_navigation_bake_completed() -> void:
    navigation_bake_complete = true

func _bake_navigation_mesh() -> void:
    if navigation_source == null or not navigation_source.has_data():
        navigation_failure = "Approved world produced no navigation source geometry"
        push_error("PGF_NAVIGATION_FAILED: " + navigation_failure)
        return

    var cache_path := "res://navigation/world_navmesh.tres"
    var cached_mesh: NavigationMesh
    if ResourceLoader.exists(cache_path):
        cached_mesh = load(cache_path) as NavigationMesh
    if cached_mesh != null:
        navigation_mesh = cached_mesh
    else:
        var dimensions: Array = world_spec.get("dimensions", [96, 48, 96])
        var width := float(dimensions[0])
        var depth := float(dimensions[2])
        navigation_mesh = NavigationMesh.new()
        navigation_mesh.agent_radius = 0.45
        navigation_mesh.agent_height = 1.8
        navigation_mesh.agent_max_climb = 0.75
        navigation_mesh.agent_max_slope = 45.0
        navigation_mesh.cell_size = 0.25
        navigation_mesh.cell_height = 0.25
        navigation_mesh.sample_partition_type = NavigationMesh.SAMPLE_PARTITION_MONOTONE
        navigation_mesh.filter_ledge_spans = true
        navigation_mesh.filter_walkable_low_height_spans = true
        navigation_mesh.filter_baking_aabb = AABB(
            Vector3(-width * 0.5, -8.0, -depth * 0.5),
            Vector3(width, 36.0, depth)
        )
        navigation_bake_complete = false
        NavigationServer3D.bake_from_source_geometry_data_async(
            navigation_mesh,
            navigation_source,
            Callable(self, "_on_navigation_bake_completed")
        )
        var waited_frames := 0
        while not navigation_bake_complete and waited_frames < 3600:
            await get_tree().process_frame
            waited_frames += 1
        if not navigation_bake_complete:
            navigation_failure = "Godot navigation mesh bake timed out"
            push_error("PGF_NAVIGATION_FAILED: " + navigation_failure)
            return
        if navigation_mesh.get_polygon_count() <= 0:
            navigation_failure = "Navigation mesh bake returned no walkable polygons"
            push_error("PGF_NAVIGATION_FAILED: " + navigation_failure)
            return
        var save_error := ResourceSaver.save(navigation_mesh, cache_path)
        if save_error != OK:
            navigation_failure = "Could not save the baked navigation resource: " + error_string(save_error)
            push_error("PGF_NAVIGATION_FAILED: " + navigation_failure)
            return

    if navigation_mesh.get_polygon_count() <= 0:
        navigation_failure = "Cached navigation mesh contains no polygons"
        push_error("PGF_NAVIGATION_FAILED: " + navigation_failure)
        return
    navigation_region = NavigationRegion3D.new()
    navigation_region.name = "NavigationRegion"
    navigation_region.navigation_mesh = navigation_mesh
    add_child(navigation_region)

    var map: RID = navigation_region.get_navigation_map()
    var map_ready := false
    for attempt in range(12):
        await get_tree().physics_frame
        if map.is_valid() and NavigationServer3D.map_get_iteration_id(map) > 0:
            map_ready = true
            break
    if not map_ready:
        navigation_failure = "Baked region did not synchronise with the active navigation map"
        push_error("PGF_NAVIGATION_FAILED: " + navigation_failure)
        return

    var spawn_data: Array = world_spec.get("spawn", {}).get("position", [0.0, 0.0, 0.0])
    var spawn_point := Vector3(float(spawn_data[0]), float(spawn_data[1]), float(spawn_data[2]))
    var nearest_spawn := NavigationServer3D.map_get_closest_point(map, spawn_point)
    var spawn_offset := Vector2(nearest_spawn.x - spawn_point.x, nearest_spawn.z - spawn_point.z).length()
    if spawn_offset > 3.0:
        navigation_failure = "World spawn is outside the generated walkable navigation surface"
        push_error("PGF_NAVIGATION_FAILED: " + navigation_failure)
        return

    print("PGF_NAVIGATION_READY polygons=", navigation_mesh.get_polygon_count(),
        " blockers=", navigation_blocker_count, " cached=", cached_mesh != null)

func _create_floor_safety_collision() -> void:
    var floor := StaticBody3D.new()
    floor.name = "WorldSafetyFloor"
    floor.position.y = -8.0
    var shape := CollisionShape3D.new()
    var bounds := BoxShape3D.new()
    bounds.size = Vector3(400, 1, 400)
    shape.shape = bounds
    floor.add_child(shape)
    add_child(floor)

func _create_director() -> void:
    director = Node.new()
    director.name = "GameplayDirector"
    director.set_script(DIRECTOR_SCRIPT)
    add_child(director)
    director.add_to_group("gameplay_director")
    director.configure(gameplay, _read_json("res://gameplay/audio-events.json"))
    # Restore the last creator save when one exists; a new game keeps its defaults.
    director.load_progress()

func _create_player() -> void:
    player = CharacterBody3D.new()
    player.name = "Player"
    player.set_script(PLAYER_SCRIPT)
    var rules: Dictionary = gameplay.get("player", {})
    player.set("move_speed", float(rules.get("move_speed", 5.0)))
    player.set("jump_velocity", float(rules.get("jump_velocity", 4.5)))
    player.set("gravity", float(rules.get("gravity", 9.8)))
    player.position = Vector3(0, 2.0, 12)
    var collider := CollisionShape3D.new()
    var capsule := CapsuleShape3D.new()
    capsule.radius = 0.38
    capsule.height = 1.8
    collider.shape = capsule
    player.add_child(collider)
    var avatar := (load("res://assets/player-avatar.glb") as PackedScene)
    if avatar != null:
        var visual := avatar.instantiate()
        visual.name = "PortraitReferencedAvatar"
        visual.scale = Vector3.ONE * 0.9
        player.add_child(visual)
    var camera := Camera3D.new()
    camera.name = "FollowCamera"
    camera.position = Vector3(0, 2.5, 6.5)
    player.add_child(camera)
    add_child(player)
    camera.current = true
    camera.look_at(player.global_position + Vector3(0, 1.1, 0))
    player.set("director", director)

func _instance_actors_and_props() -> void:
    var packed := load("res://assets/actors-props.glb") as PackedScene
    if packed != null:
        var visuals := packed.instantiate()
        visuals.name = "ActorsAndPropsAsset"
        add_child(visuals)
        _bind_actor_behaviours(visuals)
        _create_actor_hitboxes(visuals)
    _create_interaction_areas()
    _create_reach_objectives()
    _create_survival_objectives()

func _bind_actor_behaviours(visuals: Node) -> void:
    for config in gameplay.get("actor_behaviours", []):
        var actor_id := str(config.get("actor_id", ""))
        var rig := visuals.find_child(actor_id + "_rig", true, false)
        if rig == null:
            rig = visuals.find_child(actor_id + "_mesh", true, false)
        if rig == null:
            push_warning("Actor visual not found for behaviour: " + actor_id)
            continue
        var actor_config: Dictionary = config.duplicate(true)
        for actor_descriptor in actor_spec.get("actors", []):
            if str(actor_descriptor.get("id", "")) == actor_id:
                actor_config["origin"] = actor_descriptor.get("position", [0.0, 0.0, 0.0])
                break
        rig.set_script(ACTOR_SCRIPT)
        rig.call("configure", actor_config, player, director)

func _create_actor_hitboxes(visuals: Node) -> void:
    for config in gameplay.get("actor_behaviours", []):
        var actor_id := str(config.get("actor_id", ""))
        var descriptor: Dictionary = {}
        for item in actor_spec.get("actors", []):
            if str(item.get("id", "")) == actor_id:
                descriptor = item
                break
        if descriptor.is_empty():
            continue
        var rig := visuals.find_child(actor_id + "_rig", true, false)
        if rig == null:
            continue
        var area := Area3D.new()
        area.name = "Hitbox_" + actor_id
        # Keep the hitbox in the imported rig's local space so it follows the actor.
        area.position = Vector3(float(descriptor.position[0]), float(descriptor.position[1]) + 1.0, float(descriptor.position[2]))
        area.collision_layer = 4
        area.collision_mask = 0
        var collision := CollisionShape3D.new()
        var shape := SphereShape3D.new()
        shape.radius = 1.1 * float(descriptor.get("scale", 1.0))
        collision.shape = shape
        area.add_child(collision)
        area.set_script(load("res://scripts/ActorHitbox.gd"))
        area.call("configure", rig)
        rig.add_child(area)

func _create_interaction_areas() -> void:
    for interaction in gameplay.get("interactions", []):
        var prop_id := str(interaction.get("prop_id", ""))
        var descriptor: Dictionary = {}
        for item in actor_spec.get("props", []):
            if str(item.get("id", "")) == prop_id:
                descriptor = item
                break
        if descriptor.is_empty():
            continue
        var area := Area3D.new()
        area.name = "Interact_" + prop_id
        area.position = Vector3(descriptor.position[0], descriptor.position[1] + 0.8, descriptor.position[2])
        area.collision_layer = 2
        area.collision_mask = 0
        var collision := CollisionShape3D.new()
        var shape := SphereShape3D.new()
        shape.radius = maxf(1.4, float(descriptor.get("scale", 1.0)) * 1.5)
        collision.shape = shape
        area.add_child(collision)
        area.set_script(PROP_SCRIPT)
        area.call("configure", interaction, director)
        add_child(area)

func _create_reach_objectives() -> void:
    for mission in gameplay.get("missions", []):
        for objective in mission.get("objectives", []):
            if str(objective.get("kind", "")) != "reach":
                continue
            var target_id := str(objective.get("target_id", ""))
            var position_data: Array = []
            for landmark in world_spec.get("landmarks", []):
                if str(landmark.get("id", "")) == target_id:
                    position_data = landmark.get("position", [])
                    break
            if position_data.is_empty():
                for prop in actor_spec.get("props", []):
                    if str(prop.get("id", "")) == target_id:
                        position_data = prop.get("position", [])
                        break
            if position_data.is_empty():
                continue
            var area := Area3D.new()
            area.name = "Reach_" + str(objective.id)
            area.position = Vector3(float(position_data[0]), float(position_data[1]) + 1.0, float(position_data[2]))
            area.collision_layer = 8
            area.collision_mask = 1
            var collision := CollisionShape3D.new()
            var shape := SphereShape3D.new()
            shape.radius = 2.0
            collision.shape = shape
            area.add_child(collision)
            area.set_script(load("res://scripts/ObjectiveTrigger.gd"))
            area.call("configure", str(objective.id), director)
            add_child(area)

func _create_survival_objectives() -> void:
    for mission in gameplay.get("missions", []):
        for objective in mission.get("objectives", []):
            if str(objective.get("kind", "")) != "survive":
                continue
            var timer := Timer.new()
            timer.name = "Survive_" + str(objective.id)
            timer.one_shot = true
            timer.wait_time = float(objective.get("required_count", 1))
            timer.timeout.connect(func(): director.advance_objective(str(objective.id)))
            add_child(timer)
            timer.start()

func _create_audio() -> void:
    for effect in audio_manifest.get("effects", []):
        var cue_id := str(effect.get("id", ""))
        var path := "res://assets/audio/" + str(effect.get("file", ""))
        if cue_id.is_empty() or not ResourceLoader.exists(path):
            continue
        var player_node := AudioStreamPlayer.new()
        player_node.name = "SFX_" + cue_id
        player_node.stream = load(path)
        add_child(player_node)
        audio_players[cue_id] = player_node
    director.connect("audio_event", _play_audio_cue)
    var music_value = audio_manifest.get("music")
    if typeof(music_value) == TYPE_DICTIONARY:
        var music: Dictionary = music_value
        var music_path := "res://assets/audio/" + str(music.get("file", ""))
        if ResourceLoader.exists(music_path):
            var music_player := AudioStreamPlayer.new()
            music_player.name = "BackgroundMusic"
            var music_stream = load(music_path)
            if music_stream is AudioStreamWAV and bool(music.get("loop", false)):
                music_stream.loop_mode = AudioStreamWAV.LOOP_FORWARD
            music_player.stream = music_stream
            add_child(music_player)
            music_player.play()

func _play_audio_cue(cue_id: String) -> void:
    var cue = audio_players.get(cue_id)
    if cue is AudioStreamPlayer:
        cue.play()

func _create_hud() -> void:
    var layer := CanvasLayer.new()
    layer.name = "GameHUD"
    var label := Label.new()
    label.name = "Status"
    label.position = Vector2(18, 18)
    label.add_theme_font_size_override("font_size", 18)
    label.add_theme_color_override("font_color", Color.WHITE)
    label.text = "WASD move · SPACE jump · E interact · F attack · F5 save"
    layer.add_child(label)
    add_child(layer)
    # Touch controls are displayed on Android/iOS and touchscreen desktops.
    if OS.has_feature("mobile") or DisplayServer.is_touchscreen_available():
        _create_touch_controls(layer)
    director.connect("objective_updated", func(_id: String, current: int, required: int):
        label.text = "Objective progress: %d / %d   ·   WASD move · E interact · F5 save" % [current, required]
    )
    director.connect("game_won", func(): label.text = "MISSION COMPLETE")
    director.connect("game_lost", func(): label.text = "GAME OVER")

func _make_touch_button(parent: Control, button_name: String, caption: String, action: String, x_offset: float, bottom_offset: float, on_right: bool = false, button_size: float = 72.0) -> void:
    var button := Button.new()
    button.name = button_name
    button.text = caption
    button.focus_mode = Control.FOCUS_NONE
    button.mouse_filter = Control.MOUSE_FILTER_STOP
    button.custom_minimum_size = Vector2(button_size, button_size)
    button.add_theme_font_size_override("font_size", 22)
    button.modulate = Color(0.16, 0.22, 0.30, 0.88)
    button.anchor_top = 1.0
    button.anchor_bottom = 1.0
    if on_right:
        button.anchor_left = 1.0
        button.anchor_right = 1.0
        button.offset_left = -x_offset - button_size
        button.offset_right = -x_offset
    else:
        button.anchor_left = 0.0
        button.anchor_right = 0.0
        button.offset_left = x_offset
        button.offset_right = x_offset + button_size
    button.offset_top = -bottom_offset - button_size
    button.offset_bottom = -bottom_offset
    button.button_down.connect(func() -> void: Input.action_press(action))
    button.button_up.connect(func() -> void: Input.action_release(action))
    button.tree_exiting.connect(func() -> void: Input.action_release(action))
    parent.add_child(button)

func _create_touch_controls(layer: CanvasLayer) -> void:
    var controls := Control.new()
    controls.name = "TouchControls"
    controls.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
    controls.mouse_filter = Control.MOUSE_FILTER_PASS
    layer.add_child(controls)
    # Left-side directional pad; the action map is shared with keyboard input.
    _make_touch_button(controls, "Touch_Forward", "▲", "move_forward", 104, 112)
    _make_touch_button(controls, "Touch_Backward", "▼", "move_backward", 104, 28)
    _make_touch_button(controls, "Touch_Left", "◀", "move_left", 26, 70)
    _make_touch_button(controls, "Touch_Right", "▶", "move_right", 182, 70)
    # Right-side action buttons.
    _make_touch_button(controls, "Touch_Jump", "JUMP", "jump", 28, 112, true)
    _make_touch_button(controls, "Touch_Interact", "USE", "interact", 106, 28, true)
    _make_touch_button(controls, "Touch_Attack", "ATK", "attack", 28, 28, true)

func save_game() -> void:
    director.save_progress()
'''

def _player_script() -> str:
    return r'''extends CharacterBody3D
var move_speed: float = 5.0
var jump_velocity: float = 4.5
var gravity: float = 9.8
var director: Node
func _physics_process(delta: float) -> void:
    if not is_on_floor():
        velocity.y -= gravity * delta
    elif Input.is_action_just_pressed("jump"):
        velocity.y = jump_velocity
        if is_instance_valid(director):
            director.emit_game_event("player_jump")
    var axis := Vector2(Input.get_action_strength("move_right") - Input.get_action_strength("move_left"),
        Input.get_action_strength("move_backward") - Input.get_action_strength("move_forward")).normalized()
    var direction := (global_transform.basis * Vector3(axis.x, 0, axis.y)).normalized()
    velocity.x = direction.x * move_speed
    velocity.z = direction.z * move_speed
    move_and_slide()
    if Input.is_action_just_pressed("interact"):
        _try_interact()
    if Input.is_action_just_pressed("attack"):
        _try_attack()
    if Input.is_action_just_pressed("save_game") and is_instance_valid(director):
        director.save_progress()
func _try_attack() -> void:
    var camera := get_node_or_null("FollowCamera") as Camera3D
    if camera == null:
        return
    var start := camera.global_position
    var finish := start - camera.global_transform.basis.z * 3.0
    var query := PhysicsRayQueryParameters3D.create(start, finish)
    query.collision_mask = 4
    query.collide_with_areas = true
    var hit := get_world_3d().direct_space_state.intersect_ray(query)
    if not hit.is_empty():
        var target = hit.get("collider")
        if target != null and target.has_method("take_damage"):
            target.take_damage(25)
func _try_interact() -> void:
    var camera := get_node_or_null("FollowCamera") as Camera3D
    if camera == null:
        return
    var start := camera.global_position
    var finish := start - camera.global_transform.basis.z * 5.0
    var query := PhysicsRayQueryParameters3D.create(start, finish)
    query.collision_mask = 2
    query.collide_with_areas = true
    var hit := get_world_3d().direct_space_state.intersect_ray(query)
    if not hit.is_empty():
        var target = hit.get("collider")
        if target != null and target.has_method("pgf_interact"):
            target.pgf_interact(self)
'''

def _actor_script() -> str:
    return r'''extends Node3D
signal state_changed(previous_state: String, next_state: String)
enum State { IDLE, PATROL, GUARD, ALERT, CHASE, ATTACK, RETURN, DEAD }
var actor_id := ""
var behaviour := "idle"
var state: State = State.IDLE
var move_speed := 2.5
var detection_range := 10.0
var attack_range := 1.8
var damage := 10
var health := 50
var target: Node3D
var director: Node
var navigation_agent: NavigationAgent3D
# Blender exports actor geometry in world coordinates with the rig origin at zero.
# Keep the authored spawn location separate from the rig's movement offset.
var spawn_origin := Vector3.ZERO
var patrol_radius := 3.0
var patrol_waypoints: Array[Vector3] = []
var patrol_waypoint_index := 0
var patrol_route_valid := true
var has_guard_zone := false
var guard_zone_center := Vector3.ZERO
var guard_zone_radius := 10.0
var guard_zone_valid := true
var _has_navigation_target := false
var attack_cooldown_duration := 1.2
var attack_cooldown := 0.0
var lost_target_grace := 2.5
var lost_target_timer := 0.0
var _defeat_reported := false
var _patrol_phase := 0.0

func configure(config: Dictionary, player: Node3D, gameplay_director: Node) -> void:
    actor_id = str(config.get("actor_id", ""))
    behaviour = str(config.get("behaviour", "idle"))
    move_speed = clampf(float(config.get("move_speed", 2.5)), 0.0, 20.0)
    detection_range = clampf(float(config.get("detection_range", 10.0)), 0.0, 100.0)
    attack_range = clampf(float(config.get("attack_range", 1.8)), 0.1, 20.0)
    damage = maxi(0, int(config.get("damage", 10)))
    target = player
    director = gameplay_director
    navigation_agent = NavigationAgent3D.new()
    navigation_agent.name = "NavigationAgent"
    navigation_agent.path_desired_distance = 0.35
    navigation_agent.target_desired_distance = 0.45
    navigation_agent.radius = 0.45
    navigation_agent.height = 1.8
    add_child(navigation_agent)
    var origin_data: Array = config.get("origin", [0.0, 0.0, 0.0])
    if origin_data.size() >= 3:
        spawn_origin = Vector3(float(origin_data[0]), float(origin_data[1]), float(origin_data[2]))
    # The imported Blender rig remains at its origin; offset its navigation proxy to the authored spawn.
    navigation_agent.position = spawn_origin
    _patrol_phase = float(abs(actor_id.hash()) % 628) / 100.0

    var waypoint_data: Array = config.get("patrol_waypoints", [])
    for waypoint in waypoint_data:
        if typeof(waypoint) != TYPE_DICTIONARY:
            patrol_route_valid = false
            continue
        var point_data: Array = waypoint.get("position", [])
        if point_data.size() < 3:
            patrol_route_valid = false
            continue
        var point := Vector3(float(point_data[0]), float(point_data[1]), float(point_data[2]))
        if _navigation_map_ready():
            var snapped := NavigationServer3D.map_get_closest_point(navigation_agent.get_navigation_map(), point)
            var horizontal_offset := Vector2(snapped.x - point.x, snapped.z - point.z).length()
            if horizontal_offset > 2.5:
                patrol_route_valid = false
                push_warning("Patrol waypoint is outside walkable space for actor: " + actor_id)
                continue
            point = snapped
        patrol_waypoints.append(point)
    if not waypoint_data.is_empty() and patrol_waypoints.size() < 2:
        patrol_route_valid = false
        push_warning("Patrol route requires at least two walkable waypoints for actor: " + actor_id)

    var zone_data: Dictionary = config.get("guard_zone", {})
    if not zone_data.is_empty():
        var center_data: Array = zone_data.get("center", [])
        if center_data.size() >= 3:
            var center := Vector3(float(center_data[0]), float(center_data[1]), float(center_data[2]))
            guard_zone_radius = clampf(float(zone_data.get("radius", 10.0)), 2.0, 128.0)
            if _navigation_map_ready():
                var snapped_center := NavigationServer3D.map_get_closest_point(navigation_agent.get_navigation_map(), center)
                var center_offset := Vector2(snapped_center.x - center.x, snapped_center.z - center.z).length()
                if center_offset > 2.5:
                    guard_zone_valid = false
                    push_warning("Guard zone center is outside walkable space for actor: " + actor_id)
                else:
                    center = snapped_center
            guard_zone_center = center
            has_guard_zone = guard_zone_valid
        else:
            guard_zone_valid = false
            push_warning("Guard zone requires a three-component center for actor: " + actor_id)

    match behaviour:
        "patrol":
            _set_state(State.PATROL)
        "guard":
            _set_state(State.GUARD)
        "chase", "attack":
            _set_state(State.ALERT)
        _:
            _set_state(State.IDLE)

func _physics_process(delta: float) -> void:
    if state == State.DEAD:
        return
    if attack_cooldown > 0.0:
        attack_cooldown = maxf(0.0, attack_cooldown - delta)
    if not is_instance_valid(target):
        _set_state(State.IDLE)
        return

    var actor_world_position := _actor_navigation_position()
    var offset := target.global_position - actor_world_position
    offset.y = 0.0
    var distance := offset.length()
    var inside_guard_zone := guard_zone_valid and (not has_guard_zone or Vector2(
        target.global_position.x - guard_zone_center.x,
        target.global_position.z - guard_zone_center.z
    ).length() <= guard_zone_radius)
    var can_detect := detection_range > 0.0 and distance <= detection_range and inside_guard_zone

    if behaviour == "idle":
        _set_state(State.IDLE)
        return
    if can_detect:
        lost_target_timer = 0.0
        if distance <= attack_range:
            _set_state(State.ATTACK)
            _attack_target()
        else:
            _set_state(State.CHASE)
            _navigate_toward(target.global_position, delta)
        return

    if state in [State.CHASE, State.ATTACK, State.ALERT]:
        lost_target_timer += delta
        if lost_target_timer < lost_target_grace:
            _set_state(State.ALERT)
            return
        _set_state(State.RETURN)

    match behaviour:
        "patrol":
            _set_state(State.PATROL)
            _patrol(delta)
        "guard":
            _set_state(State.GUARD)
            _return_to_post(delta)
        "chase", "attack":
            if state == State.RETURN:
                _return_to_post(delta)
                if _actor_navigation_position().distance_to(spawn_origin) <= 0.35:
                    # Remain in RETURN at the post until the player is detected again.
                    lost_target_timer = lost_target_grace
        _:
            _set_state(State.IDLE)

func _set_state(next_state: State) -> void:
    if state == next_state:
        return
    var previous := state
    state = next_state
    state_changed.emit(_state_name(previous), _state_name(next_state))

func _state_name(value: State) -> String:
    match value:
        State.IDLE: return "idle"
        State.PATROL: return "patrol"
        State.GUARD: return "guard"
        State.ALERT: return "alert"
        State.CHASE: return "chase"
        State.ATTACK: return "attack"
        State.RETURN: return "return"
        State.DEAD: return "dead"
    return "unknown"

func _actor_navigation_position() -> Vector3:
    if is_instance_valid(navigation_agent):
        return navigation_agent.global_position
    return global_position + spawn_origin

func _navigation_map_ready() -> bool:
    if not is_instance_valid(navigation_agent) or not navigation_agent.is_inside_tree():
        return false
    var map := navigation_agent.get_navigation_map()
    if not map.is_valid():
        return false
    return NavigationServer3D.map_get_iteration_id(map) > 0

func _navigate_toward(destination: Vector3, delta: float) -> void:
    if move_speed <= 0.0:
        return
    if not is_instance_valid(navigation_agent):
        _move_toward(destination, delta)
        return
    if _navigation_map_ready():
        if not _has_navigation_target or navigation_agent.target_position.distance_to(destination) > 0.5:
            navigation_agent.target_position = destination
            _has_navigation_target = true
        var next_position := navigation_agent.get_next_path_position()
        if navigation_agent.is_navigation_finished():
            # The map is authoritative: do not bypass a missing/finished path with direct steering.
            return
        if next_position.distance_to(_actor_navigation_position()) > 0.1:
            _move_toward(next_position, delta)
        return
    # No baked/registered navigation map: retain the bounded legacy steering fallback.
    _move_toward(destination, delta)

func _move_toward(destination: Vector3, delta: float) -> void:
    if move_speed <= 0.0:
        return
    var current_world := _actor_navigation_position()
    var direction := destination - current_world
    direction.y = 0.0
    if direction.length_squared() < 0.01:
        return
    direction = direction.normalized()
    global_position += direction * move_speed * delta
    look_at(global_position + direction, Vector3.UP)

func _patrol(delta: float) -> void:
    if patrol_waypoints.size() >= 2:
        if not patrol_route_valid:
            return
        var destination := patrol_waypoints[patrol_waypoint_index]
        var offset := destination - _actor_navigation_position()
        offset.y = 0.0
        if offset.length() <= 0.65:
            patrol_waypoint_index = (patrol_waypoint_index + 1) % patrol_waypoints.size()
            _has_navigation_target = false
            return
        _navigate_toward(destination, delta)
        return
    var phase := Time.get_ticks_msec() / 1800.0 + _patrol_phase
    var destination := spawn_origin + Vector3(cos(phase) * patrol_radius, 0.0, sin(phase) * patrol_radius)
    _move_toward(destination, delta)

func _return_to_post(delta: float) -> void:
    if not guard_zone_valid:
        return
    var post := guard_zone_center if has_guard_zone else spawn_origin
    var offset := _actor_navigation_position() - post
    offset.y = 0.0
    if offset.length() > 0.35:
        _navigate_toward(post, delta)

func _attack_target() -> void:
    if attack_cooldown > 0.0 or not is_instance_valid(director):
        return
    if target.has_method("take_damage"):
        target.take_damage(damage)
    elif director.has_method("damage_player"):
        director.damage_player(damage)
    attack_cooldown = 1.2

func take_damage(amount: int) -> void:
    if state == State.DEAD or amount <= 0:
        return
    health = maxi(0, health - amount)
    if health > 0:
        if is_instance_valid(target):
            _set_state(State.ALERT)
        return
    _defeat()

func _defeat() -> void:
    if _defeat_reported:
        return
    _defeat_reported = true
    _set_state(State.DEAD)
    if is_instance_valid(director):
        var current_definition: Dictionary = director.get("definition")
        for mission in current_definition.get("missions", []):
            for objective in mission.get("objectives", []):
                if str(objective.get("kind", "")) == "defeat" and str(objective.get("target_id", "")) == actor_id:
                    director.advance_objective(str(objective.get("id", "")))
    queue_free()
'''

def _prop_script() -> str:
    return r'''extends Area3D
var definition: Dictionary = {}
var director: Node
func configure(interaction: Dictionary, gameplay_director: Node) -> void:
    definition = interaction
    director = gameplay_director
func pgf_interact(_player: Node) -> void:
    if not is_instance_valid(director):
        return
    var action := str(definition.get("action", "activate"))
    var item_id := str(definition.get("item_id", definition.get("prop_id", "item")))
    if action == "collect":
        if not director.collect_item(item_id):
            return
    elif action == "damage":
        return
    if not str(definition.get("objective_id", "")).is_empty():
        director.advance_objective(str(definition.objective_id))
    if action == "activate":
        director.set_checkpoint(str(definition.get("prop_id", "checkpoint")))
    queue_free()
'''


def _objective_trigger_script() -> str:
    return r'''extends Area3D
var objective_id := ""
var director: Node
func configure(identifier: String, gameplay_director: Node) -> void:
    objective_id = identifier
    director = gameplay_director
    body_entered.connect(_on_body_entered)
func _on_body_entered(body: Node3D) -> void:
    if body.name == "Player" and is_instance_valid(director):
        director.advance_objective(objective_id)
        queue_free()
'''

def _assemble_movie_game_into(project_folder: Path, pipeline: Any, godot_executable: str, destination: Path) -> dict[str, Any]:
    records = {item.stage: item for item in pipeline.stages}
    if any(records[item].state != StageState.APPROVED for item in APPROVED_INPUTS):
        raise ValueError("All stages through Gameplay must be APPROVED before assembly")
    root = project_folder / "movie_pipeline"
    player_rev = records[StageId.PLAYER].revision
    actors_rev = records[StageId.ACTORS_PROPS].revision
    audio_rev = records[StageId.AUDIO].revision
    gameplay_rev = records[StageId.GAMEPLAY].revision
    player_source = _inside(root, f"player/revision-{player_rev}/player-avatar.glb")
    environment_source = _inside(root, "environment/environment.glb")
    actors_source = _inside(root, f"actors-props/revision-{actors_rev}/actors-props.glb")
    actors_manifest_path = _inside(root, f"actors-props/revision-{actors_rev}/actors-props.manifest.json")
    actors_spec_path = _inside(root, f"actors-props/revision-{actors_rev}/actors-props.json")
    audio_manifest_path = _inside(root, f"audio/revision-{audio_rev}/audio-manifest.json")
    gameplay_root = _inside(root, f"gameplay/revision-{gameplay_rev}/gameplay.json").parent
    gameplay_manifest_path = _inside(root, f"gameplay/revision-{gameplay_rev}/gameplay-manifest.json")
    audio_manifest = json.loads(audio_manifest_path.read_text(encoding="utf-8"))
    actors_manifest = json.loads(actors_manifest_path.read_text(encoding="utf-8"))
    actors_spec = json.loads(actors_spec_path.read_text(encoding="utf-8"))
    gameplay_manifest = json.loads(gameplay_manifest_path.read_text(encoding="utf-8"))
    destination.mkdir(parents=True, exist_ok=False)
    scripts = destination / "scripts"
    runtime = scripts / "runtime"
    assets = destination / "assets"
    audio_assets = assets / "audio"
    gameplay_assets = destination / "gameplay"
    runtime.mkdir(parents=True)
    audio_assets.mkdir(parents=True)
    gameplay_assets.mkdir(parents=True)
    copied = {}
    copied["player"] = _copy(player_source, assets / "player-avatar.glb")
    copied["environment"] = _copy(environment_source, assets / "environment.glb")
    copied["actors_props"] = _copy(actors_source, assets / "actors-props.glb")
    for name in ("gameplay.json", "audio-events.json"):
        source = _inside(gameplay_root, name)
        copied[name] = _copy(source, gameplay_assets / name)
    for name in gameplay_manifest.get("runtime_files", []):
        source = _inside(gameplay_root, name)
        copied[name] = _copy(source, runtime / Path(name).name)
    copied["actors_props_spec"] = _copy(actors_spec_path, gameplay_assets / "actors-props.json")
    world_spec_path = _inside(root, "environment/world-spec.json")
    copied["world_spec"] = _copy(world_spec_path, gameplay_assets / "world-spec.json")
    copied["audio_manifest"] = _copy(audio_manifest_path, gameplay_assets / "audio-manifest.json")
    (destination / "navigation").mkdir(parents=True, exist_ok=True)
    for effect in audio_manifest.get("effects", []):
        source = _inside(audio_manifest_path.parent, str(effect["file"]))
        _copy(source, audio_assets / source.name)
    music = audio_manifest.get("music")
    if music:
        source = _inside(audio_manifest_path.parent, str(music["file"]))
        _copy(source, audio_assets / source.name)
    (scripts / "main.gd").write_text(_runtime_main(), encoding="utf-8")
    (scripts / "PlayerController.gd").write_text(_player_script(), encoding="utf-8")
    (scripts / "ActorBehaviour.gd").write_text(_actor_script(), encoding="utf-8")
    (scripts / "InteractableProp.gd").write_text(_prop_script(), encoding="utf-8")
    shutil.copy2(Path(__file__).resolve().parents[2] / "gameplay" / "runtime_templates" / "ActorHitbox.gd", scripts / "ActorHitbox.gd")
    (scripts / "ObjectiveTrigger.gd").write_text(_objective_trigger_script(), encoding="utf-8")
    (scripts / "assembly_smoke.gd").write_text(
        """extends SceneTree
func _initialize() -> void:
    call_deferred("_run_checks")
func _fail(message: String) -> void:
    push_error("PGF ASSEMBLY SMOKE FAILURE: " + message)
    quit(1)
func _path_length_xz(path: PackedVector3Array) -> float:
    var length := 0.0
    for index in range(path.size() - 1):
        var a := path[index]
        var b := path[index + 1]
        length += Vector2(b.x - a.x, b.z - a.z).length()
    return length
func _run_checks() -> void:
    var packed := load("res://main.tscn") as PackedScene
    if packed == null:
        _fail("main scene did not load")
        return
    var game := packed.instantiate()
    root.add_child(game)
    await game.runtime_initialized
    var hud := game.get_node_or_null("GameHUD") as CanvasLayer
    if hud == null:
        _fail("game HUD missing")
        return
    if game.find_children("Touch_*", "Button", true, false).is_empty():
        game.call("_create_touch_controls", hud)
    var touch_buttons := game.find_children("Touch_*", "Button", true, false)
    if touch_buttons.size() != 7:
        _fail("Android touch controls were not created (expected 7 buttons)")
        return
    if not InputMap.has_action("move_forward") or not InputMap.has_action("jump") or not InputMap.has_action("interact"):
        _fail("touch controls are not bound to the shared input map")
        return
    var player := game.get_node_or_null("Player")
    var director := game.get_node_or_null("GameplayDirector")
    if player == null or director == null:
        _fail("player or gameplay director missing")
        return
    if game.get_node_or_null("EnvironmentAsset") == null:
        _fail("environment GLB was not instantiated")
        return
    var actors_root := game.get_node_or_null("ActorsAndPropsAsset")
    if actors_root == null:
        _fail("actors/props GLB was not instantiated")
        return

    var navigation_data: Dictionary = game.get("world_spec").get("navigation", {})
    if bool(navigation_data.get("generate_walkable_surface", false)):
        var navigation_region := game.get_node_or_null("NavigationRegion") as NavigationRegion3D
        if navigation_region == null or navigation_region.navigation_mesh == null:
            _fail("approved world did not create a NavigationRegion3D")
            return
        if navigation_region.navigation_mesh.get_polygon_count() <= 0:
            _fail("baked navigation mesh contains no polygons")
            return
        if not FileAccess.file_exists("res://navigation/world_navmesh.tres"):
            _fail("baked navigation resource was not persisted for export")
            return
        var map: RID = navigation_region.get_navigation_map()
        if not map.is_valid() or NavigationServer3D.map_get_iteration_id(map) <= 0:
            _fail("navigation map did not synchronise")
            return

        var obstacle_start := NavigationServer3D.map_get_closest_point(map, Vector3(-12, 0, 0))
        var obstacle_end := NavigationServer3D.map_get_closest_point(map, Vector3(12, 0, 0))
        var obstacle_path := NavigationServer3D.map_get_path(map, obstacle_start, obstacle_end, false)
        var direct_distance := Vector2(obstacle_end.x - obstacle_start.x, obstacle_end.z - obstacle_start.z).length()
        if obstacle_path.size() < 3 or _path_length_xz(obstacle_path) <= direct_distance + 0.5:
            _fail("navigation path did not route around the generated landmark obstacle")
            return

        var first_actor := actors_root.find_child("guard-1_rig", true, false)
        var second_actor := actors_root.find_child("guard-2_rig", true, false)
        if first_actor == null or second_actor == null:
            _fail("two-NPC navigation fixture actors were not imported")
            return
        var first_agent := first_actor.get_node_or_null("NavigationAgent") as NavigationAgent3D
        var second_agent := second_actor.get_node_or_null("NavigationAgent") as NavigationAgent3D
        if first_agent == null or second_agent == null:
            _fail("both NPCs must own NavigationAgent3D nodes")
            return
        if first_agent.get_navigation_map() != map or second_agent.get_navigation_map() != map:
            _fail("NPC navigation agents are not registered on the shared world map")
            return
        if first_actor.get("patrol_waypoints").size() != 2:
            _fail("creator-authored patrol waypoints were not bound to the patrol actor")
            return
        if not bool(second_actor.get("has_guard_zone")):
            _fail("creator-authored guard zone was not bound to the guard actor")
            return
        first_agent.target_position = NavigationServer3D.map_get_closest_point(map, Vector3(-10, 0, 8))
        second_agent.target_position = NavigationServer3D.map_get_closest_point(map, Vector3(10, 0, 8))
        first_agent.get_next_path_position()
        second_agent.get_next_path_position()
        await physics_frame
        var first_path := first_agent.get_current_navigation_path()
        var second_path := second_agent.get_current_navigation_path()
        if first_path.size() < 2 or second_path.size() < 2:
            _fail("both NPCs must obtain independent paths on the same baked navigation map")
            return
        print("PGF_NAVIGATION_MULTI_NPC_OK first_path=", first_path.size(), " second_path=", second_path.size())

    var audio_players := game.find_children("SFX_*", "AudioStreamPlayer", true, false)
    if audio_players.is_empty():
        _fail("procedural audio cue player was not wired")
        return
    var interactions := game.find_children("Interact_*", "Area3D", true, false)
    if interactions.is_empty():
        _fail("prop interaction area missing")
        return
    interactions[0].pgf_interact(player)
    var definition: Dictionary = director.get("definition")
    var first_objective: Dictionary = definition.missions[0].objectives[0]
    var progress: Dictionary = director.get("progress")
    if int(progress.get(first_objective.id, 0)) != 1:
        _fail("prop interaction did not advance objective")
        return
    if director.get("inventory").is_empty():
        _fail("collect interaction did not update inventory")
        return
    var hitboxes := game.find_children("Hitbox_*", "Area3D", true, false)
    if hitboxes.is_empty():
        _fail("actor combat hitbox was not attached")
        return
    if hitboxes[0].get_parent() == null or not hitboxes[0].get_parent().name.ends_with("_rig"):
        _fail("actor hitbox is not parented to its moving rig")
        return
    var actor_target = hitboxes[0].get("actor")
    if actor_target == null:
        print("PGF_ACTOR_DEBUG: hitbox has no actor target")
    else:
        print("PGF_ACTOR_DEBUG: actor_id=", actor_target.get("actor_id"), " has_damage=", actor_target.has_method("take_damage"), " director_valid=", is_instance_valid(actor_target.get("director")))
    hitboxes[0].take_damage(50)
    print("PGF_ACTOR_DEBUG: progress=", director.get("progress"), " finished=", director.get("finished"))
    if not bool(director.get("finished")):
        _fail("collect and defeat objectives did not trigger win condition")
        return
    var loss_director := Node.new()
    loss_director.set_script(load("res://scripts/runtime/GameplayDirector.gd"))
    root.add_child(loss_director)
    loss_director.configure(definition, {})
    loss_director.damage_player(int(loss_director.get("health")))
    if not bool(loss_director.get("finished")):
        _fail("health depletion did not trigger lose condition")
        return
    if not loss_director.save_progress("user://pgf-assembly-smoke.json"):
        _fail("save system failed")
        return
    loss_director.set("health", 1)
    if not loss_director.load_progress("user://pgf-assembly-smoke.json") or int(loss_director.get("health")) != 0:
        _fail("save/load round trip failed")
        return
    print("PGF_ASSEMBLY_SMOKE_OK")
    quit(0)
""",
        encoding="utf-8",
    )
    (destination / "main.tscn").write_text(
        '[gd_scene load_steps=2 format=3]\n[ext_resource type="Script" path="res://scripts/main.gd" id="1"]\n[node name="NexoraFoundryGame" type="Node3D"]\nscript = ExtResource("1")\n',
        encoding="utf-8",
    )
    (destination / "project.godot").write_text(
        'config_version=5\n[application]\nconfig/name="Nexora Foundry - Assembled Game"\nrun/main_scene="res://main.tscn"\n[display]\nwindow/size/viewport_width=1280\nwindow/size/viewport_height=720\n[rendering]\nrenderer/rendering_method="gl_compatibility"\nrenderer/rendering_method.mobile="gl_compatibility"\ntextures/vram_compression/import_etc2_astc=true\n',
        encoding="utf-8",
    )
    (destination / "export_presets.cfg").write_text(
        '''[preset.0]
name="Linux/X11"
platform="Linux/X11"
runnable=true
dedicated_server=false
custom_features=""
export_filter="all_resources"
include_filter=""
exclude_filter=""
export_path="build/linux/NexoraFoundry.x86_64"
encryption_include_filters=""
encryption_exclude_filters=""
encrypt_pck=false
encrypt_directory=false

[preset.0.options]
custom_template/debug=""
custom_template/release=""
debug/export_console_wrapper=false
binary_format/64_bits=true
binary_format/embed_pck=false
texture_format/bptc=false
texture_format/s3tc=true
texture_format/etc=false
texture_format/etc2=false

[preset.1]
name="Android"
platform="Android"
runnable=true
dedicated_server=false
custom_features=""
export_filter="all_resources"
include_filter=""
exclude_filter=""
export_path="build/android/NexoraFoundry-debug.apk"
encryption_include_filters=""
encryption_exclude_filters=""
encrypt_pck=false
encrypt_directory=false

[preset.1.options]
custom_template/debug=""
custom_template/release=""
gradle_build/use_gradle_build=false
gradle_build/export_format=0
architectures/armeabi-v7a=false
architectures/arm64-v8a=true
architectures/x86=false
architectures/x86_64=false
version/code=1
version/name="0.1.0"
package/unique_name="com.nexora.foundry"
package/name="Nexora Foundry"
package/signed=true
screen/immersive_mode=true
''',
        encoding="utf-8",
    )
    manifest = {
        "schema_version": "1.0", "assembler": "Nexora Foundry Godot Assembler v1",
        "project": "game/project.godot", "main_scene": "game/main.tscn",
        "player_asset": "game/assets/player-avatar.glb",
        "environment_asset": "game/assets/environment.glb",
        "actors_props_asset": "game/assets/actors-props.glb",
        "mission_count": gameplay_manifest["mission_count"],
        "objective_count": gameplay_manifest["objective_count"],
        "actor_count": len(actors_manifest.get("actors", [])),
        "prop_count": len(actors_manifest.get("props", [])),
        "audio_effect_count": len(audio_manifest.get("effects", [])),
        "music_included": bool(music),
        "navigation": {
            "enabled": bool(json.loads(world_spec_path.read_text(encoding="utf-8")).get("navigation", {}).get("generate_walkable_surface", False)),
            "resource": "game/navigation/world_navmesh.tres" if bool(json.loads(world_spec_path.read_text(encoding="utf-8")).get("navigation", {}).get("generate_walkable_surface", False)) else None,
            "validation": "pending",
        },
        "copied_artifacts": sorted(copied),
        "runtime_bindings": ["player-controller", "actor-behaviours", "prop-interactions", "mission-director", "audio-events", "save-load", "hud", "navigation-region"],
        "validation": {"editor_import": "pending", "headless_runtime": "pending"},
        "requires_creator_review": True,
    }
    (destination / "assembly-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    editor = subprocess.run([godot_executable, "--headless", "--path", str(destination), "--editor", "--quit"],
                            capture_output=True, text=True, timeout=240)
    editor_output = editor.stdout + "\n" + editor.stderr
    if editor.returncode != 0 or "SCRIPT ERROR:" in editor_output or "Parse Error" in editor_output:
        raise RuntimeError("Godot editor import/parse validation failed:\n" + editor_output[-5000:])
    functional = subprocess.run([godot_executable, "--headless", "--path", str(destination), "--script", "res://scripts/assembly_smoke.gd"], capture_output=True, text=True, timeout=180)
    functional_output = functional.stdout + "\n" + functional.stderr
    if functional.returncode != 0 or "PGF_ASSEMBLY_SMOKE_OK" not in functional_output:
        raise RuntimeError("Godot gameplay end-to-end smoke test failed:\n" + functional_output[-5000:])
    if manifest["navigation"]["enabled"]:
        navigation_resource = destination / "navigation" / "world_navmesh.tres"
        required_markers = ("PGF_NAVIGATION_READY", "PGF_NAVIGATION_MULTI_NPC_OK")
        if not navigation_resource.is_file() or any(marker not in functional_output for marker in required_markers):
            raise RuntimeError("Godot navigation bake, obstacle route or multi-NPC validation failed:\n" + functional_output[-5000:])
        manifest["navigation"]["validation"] = "baked-obstacle-route-and-multi-npc-passed"
    else:
        manifest["navigation"]["validation"] = "disabled-by-world-spec"
    runtime_result = subprocess.run([godot_executable, "--headless", "--path", str(destination), "--quit-after", "90"],
                                    capture_output=True, text=True, timeout=180)
    runtime_output = runtime_result.stdout + "\n" + runtime_result.stderr
    if runtime_result.returncode != 0 or "SCRIPT ERROR:" in runtime_output or "Parse Error" in runtime_output:
        raise RuntimeError("Godot headless runtime smoke test failed:\n" + runtime_output[-5000:])
    manifest["validation"] = {"editor_import": "passed", "headless_runtime": "passed", "gameplay_e2e": "passed"}
    (destination / "assembly-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest



def assemble_movie_game(project_folder: Path, pipeline: Any, godot_executable: str) -> dict[str, Any]:
    """Build and validate in a sibling staging directory, then atomically promote it.

    The last approved game directory is not touched until all imports and smoke
    tests pass. A failed generation leaves the previous game byte-for-byte intact.
    """
    root = project_folder.resolve()
    staging = root / f".game-staging-{uuid4().hex}"
    final = root / "game"
    backup = root / f".game-backup-{uuid4().hex}"
    try:
        manifest = _assemble_movie_game_into(root, pipeline, godot_executable, staging)
        if final.exists():
            final.replace(backup)
        try:
            staging.replace(final)
        except Exception:
            if backup.exists() and not final.exists():
                backup.replace(final)
            raise
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        return manifest
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if backup.exists() and not final.exists():
            backup.replace(final)
        raise

def register_assembly_routes(app, manager_provider):
    router = APIRouter()

    @router.post("/api/projects/{pid}/movie-pipeline/assembly/build")
    def build_assembly(pid: str):
        manager = manager_provider()
        try:
            folder = manager.path_for(pid)
            manager.load(pid)
            store = PipelineStore(folder)
            pipeline = store.load()
        except FileNotFoundError as exc:
            raise HTTPException(404, "Project or movie pipeline not found") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        records = {item.stage: item for item in pipeline.stages}
        if any(records[item].state != StageState.APPROVED for item in APPROVED_INPUTS):
            raise HTTPException(409, "Approve analysis, player, environment, actors/props, audio and gameplay before assembly")
        stage = records[StageId.ASSEMBLY]
        if stage.state != StageState.READY:
            raise HTTPException(409, "Assembly stage is not READY; approve gameplay or regenerate upstream stages")
        executable = shutil.which("godot") or shutil.which("godot4")
        if not executable:
            raise HTTPException(503, "Godot 4 is required to import and validate the assembled game")
        stage.state = StageState.RUNNING
        stage.summary = "Assembling approved 3D assets, gameplay systems and audio into Godot"
        store.save(pipeline)
        try:
            manifest = assemble_movie_game(folder, pipeline, executable)
            output = {"project": "game/project.godot", "main_scene": "game/main.tscn",
                      "manifest": "game/assembly-manifest.json", "validation": manifest["validation"],
                      "navigation": manifest["navigation"], "requires_creator_review": True}
            reviewed = store.mark_review(StageId.ASSEMBLY, output,
                "Godot project assembled and passed editor import plus headless runtime checks; playtest controls, collisions, objectives and audio before approval")
        except Exception as exc:
            current = store.load()
            record = next(item for item in current.stages if item.stage == StageId.ASSEMBLY)
            record.state = StageState.FAILED
            record.error = str(exc)[-3000:]
            record.summary = "Godot assembly or runtime validation failed"
            store.save(current)
            raise HTTPException(500, "Godot assembly failed: " + str(exc)[-2500:]) from exc
        return {"assembled": True,
                "stage": next(item.model_dump(mode="json") for item in reviewed.stages if item.stage == StageId.ASSEMBLY),
                "project": output["project"], "main_scene": output["main_scene"],
                "manifest": output["manifest"], "validation": output["validation"],
                "navigation": output["navigation"],
                "mission_count": manifest["mission_count"], "objective_count": manifest["objective_count"],
                "actor_count": manifest["actor_count"], "prop_count": manifest["prop_count"],
                "audio_effect_count": manifest["audio_effect_count"], "requires_creator_review": True}


    @router.get("/api/projects/{pid}/movie-pipeline/assembly/download")
    def download_assembly(pid: str):
        manager = manager_provider()
        try:
            folder = manager.path_for(pid)
            manager.load(pid)
            store = PipelineStore(folder)
            pipeline = store.load()
        except FileNotFoundError as exc:
            raise HTTPException(404, "Project or movie pipeline not found") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        record = next(item for item in pipeline.stages if item.stage == StageId.ASSEMBLY)
        if record.state not in (StageState.REVIEW, StageState.APPROVED):
            raise HTTPException(409, "Assemble and validate the game before downloading it")
        game = folder / "game"
        if not (game / "project.godot").is_file():
            raise HTTPException(404, "Assembled Godot project is missing")
        archive = folder / "assembled-game.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for item in game.rglob("*"):
                if item.is_file():
                    bundle.write(item, Path("NexoraFoundry") / item.relative_to(game))
        from fastapi.responses import FileResponse
        return FileResponse(archive, media_type="application/zip", filename="nexora-foundry-game.zip")

    app.include_router(router)
