"""Approval-gated assembly of the staged movie pipeline into a playable Godot project."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from threading import Lock
import zipfile
from pathlib import Path
from uuid import uuid4
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from core.movie_pipeline.models import StageId, StageState
from core.movie_pipeline.service import PipelineStore
from core.validation.production import validate_assembled_game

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

var gameplay: Dictionary = {}
var actor_spec: Dictionary = {}
var audio_manifest: Dictionary = {}
var world_spec: Dictionary = {}
var audio_players: Dictionary = {}
var player: CharacterBody3D
var director: Node
var navigation_bake_finished := false
var navigation_bake_succeeded := false
var runtime_ready := false

func _ready() -> void:
    gameplay = _read_json("res://gameplay/gameplay.json")
    actor_spec = _read_json("res://gameplay/actors-props.json")
    audio_manifest = _read_json("res://gameplay/audio-manifest.json")
    world_spec = _read_json("res://gameplay/world-spec.json")
    _configure_input()
    _create_lighting()
    _instance_environment()
    _create_terrain_collision()
    _create_environment_colliders()
    _create_floor_safety_collision()
    await _build_navigation()
    _create_director()
    _create_player()
    _instance_actors_and_props()
    _create_audio()
    _create_hud()
    runtime_ready = true
    print("PGF_RUNTIME_READY_OK")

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

func _create_environment_colliders() -> void:
    for landmark in world_spec.get("landmarks", []):
        var position_data: Array = landmark.get("position", [0, 0, 0])
        var footprint: Array = landmark.get("footprint", [8, 8, 8])
        var body := StaticBody3D.new()
        body.name = "Collision_" + str(landmark.get("id", "landmark"))
        body.position = Vector3(float(position_data[0]), float(position_data[1]) + float(footprint[1]) * 0.5, float(position_data[2]))
        var collision := CollisionShape3D.new()
        var shape := BoxShape3D.new()
        shape.size = Vector3(float(footprint[0]), float(footprint[1]), float(footprint[2]))
        collision.shape = shape
        body.add_child(collision)
        add_child(body)
    for prop in world_spec.get("props", []):
        var position_data: Array = prop.get("position", [0, 0, 0])
        var scale := float(prop.get("scale", 1.0))
        var body := StaticBody3D.new()
        body.name = "Collision_" + str(prop.get("id", "world-prop"))
        body.position = Vector3(float(position_data[0]), float(position_data[1]) + scale * 0.5, float(position_data[2]))
        var collision := CollisionShape3D.new()
        var shape := BoxShape3D.new()
        shape.size = Vector3.ONE * scale
        collision.shape = shape
        body.add_child(collision)
        add_child(body)


func _build_navigation() -> void:
    # Only approved, deterministic world-spec geometry contributes to this bake.
    # Imported actor rigs and transient gameplay nodes are deliberately excluded.
    var dimensions: Array = world_spec.get("dimensions", [96, 48, 96])
    var terrain: Dictionary = world_spec.get("terrain", {})
    var width := float(dimensions[0])
    var depth := float(dimensions[2])
    var segments := clampi(int(terrain.get("segments", 64)), 8, 160)
    var amplitude := float(terrain.get("amplitude", 4.0))
    var frequency := float(terrain.get("frequency", 0.035))
    var vertices: Array[Vector3] = []
    var terrain_navigation_faces := PackedVector3Array()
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
            # NavigationMeshSourceGeometryData3D.add_faces() requires
            # clockwise faces in Godot's 3D coordinate convention.
            terrain_navigation_faces.append_array(PackedVector3Array([
                vertices[a], vertices[b], vertices[d],
                vertices[b], vertices[e], vertices[d]
            ]))
    if terrain_navigation_faces.is_empty():
        push_error("Navigation bake aborted: approved terrain produced no triangles")
        return

    var navigation_mesh := NavigationMesh.new()
    navigation_mesh.agent_height = 1.8
    navigation_mesh.agent_radius = 0.4
    navigation_mesh.agent_max_climb = 0.5
    navigation_mesh.agent_max_slope = 45.0
    navigation_mesh.cell_size = 0.25
    navigation_mesh.cell_height = 0.25
    navigation_mesh.region_min_size = 2.0

    var source_geometry := NavigationMeshSourceGeometryData3D.new()
    source_geometry.add_faces(terrain_navigation_faces, Transform3D.IDENTITY)

    # Carve only static, creator-approved blockers. Props opt in explicitly so
    # pickups and non-blocking decoration do not create accidental holes.
    for landmark in world_spec.get("landmarks", []):
        if not bool(landmark.get("blocks_navigation", true)):
            continue
        var position_data: Array = landmark.get("position", [0.0, 0.0, 0.0])
        var footprint: Array = landmark.get("footprint", [8.0, 8.0, 8.0])
        var half_x := maxf(float(footprint[0]) * 0.5, 0.25)
        var half_z := maxf(float(footprint[2]) * 0.5, 0.25)
        var obstruction := PackedVector3Array([
            Vector3(float(position_data[0]) - half_x, 0.0, float(position_data[2]) - half_z),
            Vector3(float(position_data[0]) + half_x, 0.0, float(position_data[2]) - half_z),
            Vector3(float(position_data[0]) + half_x, 0.0, float(position_data[2]) + half_z),
            Vector3(float(position_data[0]) - half_x, 0.0, float(position_data[2]) + half_z)
        ])
        source_geometry.add_projected_obstruction(
            obstruction, float(position_data[1]), maxf(float(footprint[1]), 0.5), true
        )
    for prop in world_spec.get("props", []):
        if not bool(prop.get("blocks_navigation", false)):
            continue
        var position_data: Array = prop.get("position", [0.0, 0.0, 0.0])
        var footprint: Array = prop.get("footprint", [float(prop.get("scale", 1.0)), float(prop.get("scale", 1.0)), float(prop.get("scale", 1.0))])
        var half_x := maxf(float(footprint[0]) * 0.5, 0.25)
        var half_z := maxf(float(footprint[2]) * 0.5, 0.25)
        var obstruction := PackedVector3Array([
            Vector3(float(position_data[0]) - half_x, 0.0, float(position_data[2]) - half_z),
            Vector3(float(position_data[0]) + half_x, 0.0, float(position_data[2]) - half_z),
            Vector3(float(position_data[0]) + half_x, 0.0, float(position_data[2]) + half_z),
            Vector3(float(position_data[0]) - half_x, 0.0, float(position_data[2]) + half_z)
        ])
        source_geometry.add_projected_obstruction(
            obstruction, float(position_data[1]), maxf(float(footprint[1]), 0.5), true
        )

    navigation_bake_finished = false
    NavigationServer3D.bake_from_source_geometry_data_async(
        navigation_mesh, source_geometry, _on_navigation_bake_completed
    )
    while not navigation_bake_finished:
        await get_tree().process_frame
    if navigation_mesh.get_polygon_count() <= 0:
        push_error("Navigation bake failed: no walkable polygons were generated")
        return
    # Register the completed mesh only after baking. Assigning an empty mesh to
    # a region before the async bake does not reliably publish the mutated data.
    var navigation_map: RID = get_world_3d().get_navigation_map()
    NavigationServer3D.map_set_active(navigation_map, true)
    var navigation_region := NavigationRegion3D.new()
    navigation_region.name = "GeneratedNavigationRegion"
    navigation_region.navigation_mesh = navigation_mesh
    add_child(navigation_region)
    var navigation_region_rid: RID = navigation_region.get_rid()
    NavigationServer3D.region_set_enabled(navigation_region_rid, true)
    NavigationServer3D.region_set_map(navigation_region_rid, navigation_map)
    NavigationServer3D.region_set_navigation_mesh(navigation_region_rid, navigation_mesh)
    # Wait for both region registration and map synchronization. Async map
    # iterations can require more than one physics frame on headless runners.
    var navigation_sync_frames := 0
    while navigation_sync_frames < 120:
        await get_tree().physics_frame
        if NavigationServer3D.map_get_iteration_id(navigation_map) > 0 and not NavigationServer3D.map_get_regions(navigation_map).is_empty():
            break
        navigation_sync_frames += 1
    # Allow the map's pathfinding iteration to consume the registered region.
    await get_tree().physics_frame
    await get_tree().physics_frame
    var registered_regions := NavigationServer3D.map_get_regions(navigation_map)
    var navigation_iteration := NavigationServer3D.map_get_iteration_id(navigation_map)
    print("PGF_NAV_MAP_SYNC regions=", registered_regions.size(),
        " iteration=", navigation_iteration, " waited_frames=", navigation_sync_frames + 2)
    if not navigation_map.is_valid() or navigation_iteration <= 0:
        push_error("Navigation bake failed: generated map did not synchronise")
        navigation_region.queue_free()
        return
    if registered_regions.is_empty():
        push_error("Navigation bake failed: completed region was not registered on the world map")
        navigation_region.queue_free()
        return
    navigation_bake_succeeded = true
    print("PGF_NAVIGATION_BAKE_OK polygons=", navigation_mesh.get_polygon_count())

func _on_navigation_bake_completed() -> void:
    navigation_bake_finished = true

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
    director.set_player(player)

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
        actor_config["navigation_enabled"] = navigation_bake_succeeded
        for actor_descriptor in actor_spec.get("actors", []):
            if str(actor_descriptor.get("id", "")) == actor_id:
                actor_config["origin"] = actor_descriptor.get("position", [0.0, 0.0, 0.0])
                actor_config["patrol_waypoints"] = actor_descriptor.get(
                    "patrol_waypoints", actor_config.get("patrol_waypoints", [])
                )
                actor_config["guard_zone"] = actor_descriptor.get(
                    "guard_zone", actor_config.get("guard_zone", {})
                )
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
var navigation_enabled := true
var navigation_target := Vector3.ZERO
var navigation_target_set := false
# Blender exports actor geometry in world coordinates with the rig origin at zero.
# Keep the authored spawn location separate from the rig's movement offset.
var spawn_origin := Vector3.ZERO
var patrol_radius := 3.0
var patrol_waypoints: Array[Vector3] = []
var patrol_waypoint_index := 0
var guard_zone_center := Vector3.ZERO
var guard_zone_radius := 0.0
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
    navigation_enabled = bool(config.get("navigation_enabled", true))
    navigation_agent = NavigationAgent3D.new()
    navigation_agent.name = "NavigationAgent"
    navigation_agent.path_desired_distance = 0.5
    navigation_agent.target_desired_distance = maxf(attack_range * 0.8, 0.8)
    navigation_agent.radius = 0.45
    add_child(navigation_agent)
    var origin_data: Array = config.get("origin", [0.0, 0.0, 0.0])
    if origin_data.size() >= 3:
        spawn_origin = Vector3(float(origin_data[0]), float(origin_data[1]), float(origin_data[2]))
    for waypoint_data in config.get("patrol_waypoints", []):
        if waypoint_data is Array and waypoint_data.size() >= 3:
            patrol_waypoints.append(Vector3(
                float(waypoint_data[0]), float(waypoint_data[1]), float(waypoint_data[2])
            ))
    var guard_zone: Dictionary = config.get("guard_zone", {})
    var guard_center_data: Array = guard_zone.get("center", origin_data)
    if guard_center_data.size() >= 3:
        guard_zone_center = Vector3(
            float(guard_center_data[0]), float(guard_center_data[1]), float(guard_center_data[2])
        )
    guard_zone_radius = clampf(float(guard_zone.get("radius", 0.0)), 0.0, 500.0)
    _patrol_phase = float(abs(actor_id.hash()) % 628) / 100.0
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

    var actor_world_position := global_position
    var offset := target.global_position - actor_world_position
    offset.y = 0.0
    var distance := offset.length()
    var can_detect := detection_range > 0.0 and distance <= detection_range
    if behaviour == "guard" and guard_zone_radius > 0.0:
        var guard_offset := target.global_position - guard_zone_center
        guard_offset.y = 0.0
        can_detect = can_detect and guard_offset.length() <= guard_zone_radius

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
            _guard_zone(delta)
        "chase", "attack":
            if state == State.RETURN:
                _return_to_post(delta)
                if global_position.distance_to(spawn_origin) <= 0.35:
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
    if not navigation_enabled or not is_instance_valid(navigation_agent):
        _move_toward(destination, delta)
        return
    if not navigation_target_set or navigation_target.distance_to(destination) > 0.5:
        navigation_agent.target_position = destination
        navigation_target = destination
        navigation_target_set = true
    if _navigation_map_ready():
        var next_position := navigation_agent.get_next_path_position()
        if navigation_agent.is_navigation_finished():
            # The map is authoritative: do not bypass a missing/finished path with direct steering.
            return
        if next_position.distance_to(global_position) > 0.1:
            _move_toward(next_position, delta, true)
        return
    # No baked/registered navigation map: retain the bounded legacy steering fallback.
    _move_toward(destination, delta)

func _move_toward(destination: Vector3, delta: float, follow_navigation_height: bool = false) -> void:
    if move_speed <= 0.0:
        return
    var current_world := global_position
    var direction := destination - current_world
    direction.y = 0.0
    var horizontal_distance := direction.length()
    if horizontal_distance < 0.01:
        if follow_navigation_height:
            global_position.y = move_toward(global_position.y, destination.y, move_speed * delta)
        return
    var step_distance := minf(move_speed * delta, horizontal_distance)
    var step_ratio := step_distance / maxf(horizontal_distance, 0.001)
    direction /= horizontal_distance
    global_position += direction * step_distance
    if follow_navigation_height:
        global_position.y = lerpf(current_world.y, destination.y, step_ratio)
    look_at(global_position + direction, Vector3.UP)

func _patrol(delta: float) -> void:
    if not patrol_waypoints.is_empty():
        var destination: Vector3 = patrol_waypoints[patrol_waypoint_index]
        var waypoint_offset := global_position - destination
        waypoint_offset.y = 0.0
        if waypoint_offset.length() <= 0.6:
            patrol_waypoint_index = (patrol_waypoint_index + 1) % patrol_waypoints.size()
            destination = patrol_waypoints[patrol_waypoint_index]
        _navigate_toward(destination, delta)
        return
    var phase := Time.get_ticks_msec() / 1800.0 + _patrol_phase
    var destination := spawn_origin + Vector3(cos(phase) * patrol_radius, 0.0, sin(phase) * patrol_radius)
    _navigate_toward(destination, delta)

func _guard_zone(delta: float) -> void:
    if guard_zone_radius <= 0.0:
        _return_to_post(delta)
        return
    var distance_to_center := global_position.distance_to(guard_zone_center)
    if distance_to_center > guard_zone_radius * 0.9:
        _navigate_toward(guard_zone_center, delta)
        return
    # A guard patrols inside, never beyond, the creator-authored zone radius.
    var phase := Time.get_ticks_msec() / 2200.0 + _patrol_phase
    var patrol_extent := guard_zone_radius * 0.65
    var destination := guard_zone_center + Vector3(
        cos(phase) * patrol_extent, 0.0, sin(phase) * patrol_extent
    )
    _navigate_toward(destination, delta)

func _return_to_post(delta: float) -> void:
    var current_world := global_position
    var post := guard_zone_center if guard_zone_radius > 0.0 else spawn_origin
    if current_world.distance_to(post) > 0.35:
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
        director.set_checkpoint(str(definition.get("prop_id", "checkpoint")), global_position)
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
    # The caller supplies a private staging directory. The currently approved
    # `game/` directory is never modified while this new build is being made.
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
func _run_checks() -> void:
    var packed := load("res://main.tscn") as PackedScene
    if packed == null:
        _fail("main scene did not load")
        return
    var game := packed.instantiate()
    root.add_child(game)
    # The assembled game's _ready() awaits the asynchronous navigation bake
    # before creating gameplay nodes and the HUD. Wait for that lifecycle to
    # finish instead of assuming one process frame is sufficient.
    var startup_frames := 0
    while not bool(game.get("runtime_ready")) and startup_frames < 1800:
        await process_frame
        startup_frames += 1
    if not bool(game.get("runtime_ready")):
        _fail("game runtime did not finish startup before the smoke-test timeout")
        return
    var hud := game.get_node_or_null("GameHUD") as CanvasLayer
    if hud == null:
        _fail("game runtime reported ready without creating GameHUD")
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
    var navigation_region := game.get_node_or_null("GeneratedNavigationRegion") as NavigationRegion3D
    if navigation_region == null or navigation_region.navigation_mesh == null:
        _fail("generated navigation region or navigation mesh missing")
        return
    if navigation_region.navigation_mesh.get_polygon_count() <= 0:
        _fail("generated navigation mesh has no walkable polygons")
        return
    await physics_frame
    var navigation_map: RID = game.get_world_3d().get_navigation_map()
    if not navigation_map.is_valid() or NavigationServer3D.map_get_iteration_id(navigation_map) <= 0:
        _fail("generated navigation map did not synchronise")
        return
    # Derive deterministic interior test points from the baked polygons instead
    # of guessing world coordinates that may land on opposite sides of blockers.
    var nav_start := Vector3.ZERO
    var nav_goal := Vector3.ZERO
    var nav_path := PackedVector3Array()
    var found_route := false
    var baked_vertices := navigation_region.navigation_mesh.get_vertices()
    for polygon_index in range(navigation_region.navigation_mesh.get_polygon_count()):
        var polygon_indices: PackedInt32Array = navigation_region.navigation_mesh.get_polygon(polygon_index)
        if polygon_indices.size() < 3:
            continue
        var polygon_center := Vector3.ZERO
        for vertex_index in polygon_indices:
            polygon_center += baked_vertices[vertex_index]
        polygon_center /= float(polygon_indices.size())
        var farthest_distance := 0.0
        var farthest_a := Vector3.ZERO
        var farthest_b := Vector3.ZERO
        for i in range(polygon_indices.size()):
            for j in range(i + 1, polygon_indices.size()):
                var point_a: Vector3 = baked_vertices[polygon_indices[i]]
                var point_b: Vector3 = baked_vertices[polygon_indices[j]]
                var distance := point_a.distance_to(point_b)
                if distance > farthest_distance:
                    farthest_distance = distance
                    farthest_a = point_a
                    farthest_b = point_b
        if farthest_distance < 2.5:
            continue
        var requested_start := polygon_center.lerp(farthest_a, 0.65)
        var requested_goal := polygon_center.lerp(farthest_b, 0.65)
        var candidate_start := NavigationServer3D.region_get_closest_point(
            navigation_region.get_rid(), requested_start
        )
        var candidate_goal := NavigationServer3D.region_get_closest_point(
            navigation_region.get_rid(), requested_goal
        )
        print("PGF_NAV_POLYGON index=", polygon_index, " vertices=", polygon_indices.size(),
            " start=", candidate_start, " goal=", candidate_goal)
        if candidate_start.distance_to(candidate_goal) < 1.5:
            continue
        var candidate_path := NavigationServer3D.map_get_path(
            navigation_map, candidate_start, candidate_goal, true
        )
        if candidate_path.size() >= 2:
            nav_start = candidate_start
            nav_goal = candidate_goal
            nav_path = candidate_path
            found_route = true
            print("PGF_NAV_ROUTE polygon=", polygon_index,
                " distance=", nav_start.distance_to(nav_goal),
                " points=", nav_path.size())
            break
    if not found_route:
        _fail("generated navigation map could not route inside any baked walkable polygon")
        return
    # Two independently configured patrol NPCs must share the baked map while
    # retaining separate waypoint targets.
    var npc_a := Node3D.new()
    npc_a.name = "NavigationSmokeNPC_A"
    npc_a.set_script(load("res://scripts/ActorBehaviour.gd"))
    game.add_child(npc_a)
    npc_a.global_position = nav_start
    npc_a.call("configure", {
        "actor_id": "navigation-smoke-a", "behaviour": "patrol",
        "move_speed": 1.5, "detection_range": 0.0,
        "patrol_waypoints": [[nav_goal.x, nav_goal.y, nav_goal.z]]
    }, player, director)
    var npc_b := Node3D.new()
    npc_b.name = "NavigationSmokeNPC_B"
    npc_b.set_script(load("res://scripts/ActorBehaviour.gd"))
    game.add_child(npc_b)
    npc_b.global_position = nav_goal
    npc_b.call("configure", {
        "actor_id": "navigation-smoke-b", "behaviour": "patrol",
        "move_speed": 1.5, "detection_range": 0.0,
        "patrol_waypoints": [[nav_start.x, nav_start.y, nav_start.z]]
    }, player, director)
    await physics_frame
    await physics_frame
    var npc_agent_a := npc_a.get_node_or_null("NavigationAgent") as NavigationAgent3D
    var npc_agent_b := npc_b.get_node_or_null("NavigationAgent") as NavigationAgent3D
    if npc_agent_a == null or npc_agent_b == null:
        _fail("multi-NPC smoke actors did not create independent navigation agents")
        return
    if npc_agent_a.get_navigation_map() != npc_agent_b.get_navigation_map():
        _fail("multi-NPC smoke actors are not using the same navigation map")
        return
    if npc_agent_a.target_position.distance_to(npc_agent_b.target_position) < 1.0:
        _fail("multi-NPC smoke actors did not retain independent patrol targets")
        return
    if npc_agent_a.is_navigation_finished() or npc_agent_b.is_navigation_finished():
        _fail("multi-NPC smoke actors did not receive active navigation paths")
        return
    if game.get_node_or_null("ActorsAndPropsAsset") == null:
        _fail("actors/props GLB was not instantiated")
        return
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
        "copied_artifacts": sorted(copied),
        "runtime_bindings": ["player-controller", "actor-behaviours", "prop-interactions", "mission-director", "audio-events", "save-load", "hud"],
        "validation": {"editor_import": "pending", "headless_runtime": "pending"},
        "requires_creator_review": True,
    }
    (destination / "assembly-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    production_report = validate_assembled_game(destination)
    manifest["production_validation"] = production_report
    manifest["production_state"] = "Ready for Playtest" if production_report["valid"] else "Validation Failed"
    (destination / "assembly-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if not production_report["valid"]:
        failed_checks = [
            check for check in production_report["checks"]
            if check["status"] != "passed"
        ]
        raise RuntimeError(
            "Static production validation failed: "
            + json.dumps(failed_checks, ensure_ascii=False)[:4000]
        )
    editor = subprocess.run([godot_executable, "--headless", "--path", str(destination), "--editor", "--quit"],
                            capture_output=True, text=True, timeout=240)
    editor_output = editor.stdout + "\n" + editor.stderr
    if editor.returncode != 0 or "SCRIPT ERROR:" in editor_output or "Parse Error" in editor_output:
        raise RuntimeError("Godot editor import/parse validation failed:\n" + editor_output[-5000:])
    functional = subprocess.run([godot_executable, "--headless", "--path", str(destination), "--script", "res://scripts/assembly_smoke.gd"], capture_output=True, text=True, timeout=180)
    functional_output = functional.stdout + "\n" + functional.stderr
    if functional.returncode != 0 or "PGF_ASSEMBLY_SMOKE_OK" not in functional_output:
        raise RuntimeError("Godot gameplay end-to-end smoke test failed:\n" + functional_output[-5000:])
    runtime_result = subprocess.run([godot_executable, "--headless", "--path", str(destination), "--quit-after", "90"],
                                    capture_output=True, text=True, timeout=180)
    runtime_output = runtime_result.stdout + "\n" + runtime_result.stderr
    if (runtime_result.returncode != 0 or "SCRIPT ERROR:" in runtime_output
            or "Parse Error" in runtime_output or "ERROR:" in runtime_output
            or "PGF_RUNTIME_READY_OK" not in runtime_output):
        raise RuntimeError("Godot headless runtime smoke test failed or did not reach runtime readiness:\n" + runtime_output[-5000:])
    manifest["validation"] = {"editor_import": "passed", "headless_runtime": "passed", "gameplay_e2e": "passed"}
    manifest["production_state"] = "Ready for Playtest"
    (destination / "assembly-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


# A project-scoped lock prevents two requests from racing while promoting builds.
_ASSEMBLY_LOCKS_GUARD = Lock()
_ASSEMBLY_LOCKS: dict[str, Lock] = {}


def _assembly_lock(project_id: str) -> Lock:
    with _ASSEMBLY_LOCKS_GUARD:
        return _ASSEMBLY_LOCKS.setdefault(project_id, Lock())


def assemble_movie_game(project_folder: Path, pipeline: Any, godot_executable: str) -> dict[str, Any]:
    """Build and validate into a sibling staging directory, then atomically promote it.

    This protects the last known-good game from interrupted assembly, failed
    imports, script parse errors, and failed gameplay smoke tests. Staging and
    final paths share a filesystem so directory promotion uses atomic renames.
    """
    project_root = Path(project_folder).resolve()
    if not project_root.is_dir():
        raise FileNotFoundError(f"Project directory does not exist: {project_root}")

    final = project_root / "game"
    if final.is_symlink():
        raise ValueError("Refusing to replace a symlink at the assembled game path")
    if final.exists() and not final.is_dir():
        raise ValueError("The assembled game path exists but is not a directory")

    project_key = str(project_root)
    staging = project_root / f".game-staging-{uuid4().hex}"
    previous = project_root / f".game-previous-{uuid4().hex}"

    with _assembly_lock(project_key):
        previous_promoted = False
        try:
            manifest = _assemble_movie_game_into(
                project_root, pipeline, godot_executable, staging
            )

            validation = manifest.get("validation", {})
            required_checks = ("editor_import", "headless_runtime", "gameplay_e2e")
            failed = [
                name for name in required_checks
                if validation.get(name) != "passed"
            ]
            if failed:
                raise RuntimeError(
                    "Refusing to promote an assembly that has not passed all "
                    f"runtime checks: {', '.join(failed)}"
                )

            required_files = (
                staging / "project.godot",
                staging / "main.tscn",
                staging / "assembly-manifest.json",
            )
            missing = [str(item.name) for item in required_files if not item.is_file() or item.stat().st_size == 0]
            if missing:
                raise RuntimeError(
                    "Godot assembly reported success but required artifacts are missing or empty: "
                    + ", ".join(missing)
                )

            # Move the previous release aside first; if promotion fails, restore it.
            if final.exists():
                os.replace(final, previous)
                previous_promoted = True
            try:
                os.replace(staging, final)
            except Exception:
                if previous_promoted and previous.exists() and not final.exists():
                    os.replace(previous, final)
                    previous_promoted = False
                raise

            # Successful promotion makes the previous copy obsolete. Cleanup is
            # best-effort: failure must not turn a valid new release into a failed build.
            if previous_promoted:
                shutil.rmtree(previous, ignore_errors=True)
            return manifest
        except Exception:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            # Covers failures between moving the previous build and replacing it.
            if previous_promoted and previous.exists() and not final.exists():
                os.replace(previous, final)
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
                      "requires_creator_review": True}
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
        temporary_archive = folder / f".assembled-game-{uuid4().hex}.zip"
        try:
            if game.is_symlink() or not game.is_dir():
                raise HTTPException(409, "Assembled game directory is not a safe local directory")
            resolved_game = game.resolve()
            with zipfile.ZipFile(temporary_archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                for item in game.rglob("*"):
                    # Never follow links while packaging creator-owned projects:
                    # a linked file could otherwise copy data from outside the game.
                    if item.is_symlink():
                        raise HTTPException(
                            409, "Assembled game contains a symbolic link; rebuild before downloading"
                        )
                    if not item.is_file():
                        continue
                    resolved_item = item.resolve()
                    try:
                        resolved_item.relative_to(resolved_game)
                    except ValueError as exc:
                        raise HTTPException(
                            409, "Assembled game contains a file outside its project directory"
                        ) from exc
                    bundle.write(item, Path("NexoraFoundry") / item.relative_to(game))
            os.replace(temporary_archive, archive)
        finally:
            temporary_archive.unlink(missing_ok=True)
        from fastapi.responses import FileResponse
        return FileResponse(archive, media_type="application/zip", filename="nexora-foundry-game.zip")

    app.include_router(router)
