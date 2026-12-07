# Phase 5 — NPC & Mission Intelligence

## Implemented runtime capabilities

### NPC state machine and combat
The generated Godot actor controller provides IDLE, PATROL, GUARD, ALERT, CHASE, ATTACK, RETURN and DEAD states. It includes deterministic patrol movement, target-loss grace, return-to-post behaviour, bounded movement/detection/attack settings, attack cooldown and idempotent defeat-objective progression.

### Automatic navigation-region generation and baking
When an approved `world-spec.json` enables `navigation.generate_walkable_surface`, the generated Godot scene builds a `NavigationMeshSourceGeometryData3D` directly from the same procedural terrain triangles used by the terrain collision. Landmark and prop collision footprints are added as projected obstruction volumes, with navigation-blocker flags respected. The safety floor, actor rigs and unrelated GLB decoration are deliberately excluded.

The assembler creates a `NavigationMesh` with bounded bake dimensions, an agent radius aligned with the NPC controller, an agent height, slope/climb limits and a coarse raster cell size. Godot bakes the procedural source asynchronously. A `NavigationRegion3D` is then added, the navigation map is allowed to synchronise, and the spawn point is checked against the resulting walkable surface. The baked resource is persisted at `game/navigation/world_navmesh.tres`; later launches load this resource instead of repeating the bake. If a world requests navigation and the bake or validation fails, assembly fails rather than presenting an unverified navigation feature.

The current source is intentionally conservative: the terrain is walkable, while approved landmark and prop volumes flagged as navigation blockers are excluded with agent clearance. It does not infer walkability from arbitrary imported visual meshes. Procedural world scatter is kept outside the spawn clear radius.

### Creator-authored patrol routes and guard zones
The gameplay contract supports up to 16 ordered `patrol_waypoints` per patrol actor, each with a unique ID and `position: [x, y, z]`. A guard actor may define `guard_zone: { center: [x, y, z], radius: 10 }`. The compile API validates coordinate bounds against the approved world dimensions and rejects route fields used with incompatible actor behaviours. At runtime, waypoints and guard centers are snapped to nearby walkable points; points that lie too far inside blockers are marked invalid. Patrol actors follow the route in order and loop it. Guards detect and pursue targets only while those targets remain inside the configured zone, then return to the zone center.

Example gameplay fragment:

```json
{
  "actor_behaviours": [
    {
      "actor_id": "west-guard",
      "behaviour": "patrol",
      "patrol_waypoints": [
        {"id": "north", "position": [-14, 0, 8]},
        {"id": "south", "position": [-14, 0, -8]}
      ]
    },
    {
      "actor_id": "gate-guard",
      "behaviour": "guard",
      "guard_zone": {"center": [14, 0, 0], "radius": 10}
    }
  ]
}
```

### Multi-NPC navigation validation
The Godot headless assembly smoke test checks that the baked mesh contains polygons, the navigation map has synchronised, a path crossing a test landmark detours around its blocker, and two separately configured NPCs register on the same map and each obtain a non-empty path. The assembler records the navigation resource and validation status in `assembly-manifest.json`.

Static obstacle routing is implemented; dynamic NPC-to-NPC avoidance and dynamic obstacle carving are not yet enabled. Existing projects without a navigation request retain the previous map-less direct-steering compatibility path.

## Remaining Phase 5 work

1. Add dialogue definitions, interaction routing and conversation state.
2. Add mission reward/failure rules and checkpoint/death/respawn integration.
3. Add dynamic crowd separation/avoidance only with explicit velocity callback wiring and tests.
4. Expand real-device playtests for navigation performance, collision alignment, perception, combat, defeat progression and mobile/desktop behaviour.

## Safety and execution boundary

Creator-authored data remains declarative. The compiler emits fixed Godot templates; arbitrary creator-supplied scripts are not evaluated. Godot remains the authoritative gameplay runtime, and existing API routes and gameplay request fields are preserved.
