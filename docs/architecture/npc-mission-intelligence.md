# Phase 5 — NPC & Mission Intelligence

## Implemented runtime capabilities

### NPC state machine and combat
The generated Godot actor controller provides IDLE, PATROL, GUARD, ALERT, CHASE, ATTACK, RETURN and DEAD states. It includes deterministic patrol movement, target-loss grace, return-to-post behaviour, bounded movement/detection/attack settings, attack cooldown and idempotent defeat-objective progression.

### NavigationAgent3D path following
Each configured actor now owns a Godot `NavigationAgent3D`. Chase and return movement request a path and follow `get_next_path_position()` when a registered navigation map is synchronised. If no usable map exists, the runtime uses the bounded direct-steering fallback to preserve playability for existing projects. If a valid navigation map exists but reports no route, the actor stops rather than deliberately steering through obstacles.

Automatic navigation generation is now part of the assembled runtime. The assembler captures the procedurally generated terrain triangles as the walkable source surface, creates a `NavigationMesh`, and bakes it into a generated `NavigationRegion3D`. Authored landmark and prop footprints are added as projected carving obstructions so those areas are removed from the walkable surface. The bake rejects empty terrain input and reports an error if no walkable polygons are produced; the assembly smoke script now requires a non-empty generated region, a synchronised navigation map and a reachable route between two walkable test points.

This first implementation deliberately uses approved procedural terrain and declarative world-spec footprints. It does not infer walkability from arbitrary imported GLB meshes, and it does not yet support custom per-mesh navigation flags, bridges or multi-level navigation links. Baking runs through Godot's asynchronous NavigationServer API on a background thread; the generated runtime waits for the completion callback before spawning the player and NPCs. The source geometry is assembled procedurally, avoiding a SceneTree mesh-parsing pass. Bake duration and memory still need profiling on target desktop and Android hardware before enabling larger terrain segment counts by default.

Creator-authored actor behaviour now accepts bounded `patrol_waypoints`, `patrol_radius`, and `guard_zone` data. Patrol waypoints are followed through the NavigationAgent3D; actors without authored waypoints retain deterministic circular patrol. Guard zones constrain player detection to the configured horizontal radius; guards with authored waypoints patrol that route, while guards without waypoints return to their authored center. When both a guard-zone center and radius are supplied, the compiler rejects patrol waypoints outside the zone. The gameplay compiler validates coordinate shape, finite numeric values, waypoint count and radius bounds before emitting gameplay data.

The assembler explicitly passes navigation availability into each actor. If baking fails or produces no polygons, actors use the existing bounded direct-steering fallback rather than treating an empty default map as authoritative. Older projects without a generated region retain the same compatibility behaviour. Once a valid map is registered, navigation remains authoritative and actors do not bypass a missing route with direct steering. The Godot assembly smoke script also creates two independent NPC controllers on the same map and checks that both receive distinct patrol targets and active paths. This automated runtime check is implemented but has not yet been executed in this session. Physical path coverage, obstacle clearance, multi-NPC crowd behaviour and device performance still require desktop/Android validation.

## Automatic navigation-region generation

The assembled runtime now creates a `NavigationRegion3D` from the approved procedural terrain specification. It builds deterministic terrain triangles as source geometry, then adds projected carve obstructions for landmarks (blocking by default) and props (only when `blocks_navigation` is explicitly true). This avoids treating transient actor rigs, pickups, and arbitrary imported meshes as walkable ground or blockers. The runtime performs an asynchronous Godot navigation bake, rejects empty polygon output, waits for map registration, and reports a bake failure rather than claiming obstacle-aware routing when the map is not ready.

The bake is intentionally limited to the generated terrain and explicit world-spec blockers. Imported GLB geometry is not automatically treated as walkable or blocking; asset-level navigation tagging and mesh-aware static geometry parsing remain a future extension. Runtime bake cost on large worlds and obstacle fidelity still require profiling and visual review.

## Creator-authored patrol routes and guard zones

Actor descriptors may provide `patrol_waypoints` as ordered world-space `[x, y, z]` positions and `guard_zone` as `{ "center": [x, y, z], "radius": number }`. The assembler transfers these declarative fields into the fixed actor runtime. Patrol NPCs follow the ordered waypoints through their NavigationAgent3D and wrap to the next waypoint; actors without authored waypoints retain the deterministic spawn-area patrol. Guard NPCs patrol within 65% of the configured guard-zone radius and return toward its center when they approach the outer 90% boundary. Without a guard zone they hold their spawn post. Runtime movement remains bounded by the baked navigation mesh when a valid map is registered.

## Remaining Phase 5 work

1. Add route validation that confirms authored patrol points and guard-zone centers are on reachable walkable polygons before assembly approval.
2. Add dialogue definitions, interaction routing and conversation state.
3. Add mission reward/failure rules and checkpoint/death/respawn integration.
4. Expand device playtests for obstacle clearance, multi-NPC movement/avoidance, perception, combat, defeat progression and performance.

## Safety and execution boundary

Creator-authored data remains declarative. The compiler emits fixed Godot templates; arbitrary creator-supplied scripts are not evaluated. Godot remains the authoritative gameplay runtime, and existing API routes and gameplay request fields are preserved.
