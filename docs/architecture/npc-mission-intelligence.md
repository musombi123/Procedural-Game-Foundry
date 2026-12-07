# Phase 5 — NPC & Mission Intelligence

## Implemented runtime capabilities

### NPC state machine and combat
The generated Godot actor controller provides IDLE, PATROL, GUARD, ALERT, CHASE, ATTACK, RETURN and DEAD states. It includes deterministic patrol movement, target-loss grace, return-to-post behaviour, bounded movement/detection/attack settings, attack cooldown and idempotent defeat-objective progression.

### NavigationAgent3D path following
Each configured actor now owns a Godot `NavigationAgent3D`. Chase and return movement request a path and follow `get_next_path_position()` when a registered navigation map is synchronised. If no usable map exists, the runtime uses the bounded direct-steering fallback to preserve playability for existing projects. If a valid navigation map exists but reports no route, the actor stops rather than deliberately steering through obstacles.

This is **navigation-agent integration**, not automatic navmesh generation. A project must provide a baked/registered navigation map before obstacle-aware pathfinding can occur. Automatic navigation-region creation, navmesh baking from approved world geometry, route authoring and device-level navigation validation remain outstanding.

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
