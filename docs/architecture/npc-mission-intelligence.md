# Phase 5 — NPC & Mission Intelligence

## Implemented runtime capabilities

### NPC state machine and combat
The generated Godot actor controller provides IDLE, PATROL, GUARD, ALERT, CHASE, ATTACK, RETURN and DEAD states. It includes deterministic patrol movement, target-loss grace, return-to-post behaviour, bounded movement/detection/attack settings, attack cooldown and idempotent defeat-objective progression.

### NavigationAgent3D path following
Each configured actor now owns a Godot `NavigationAgent3D`. Chase and return movement request a path and follow `get_next_path_position()` when a registered navigation map is synchronised. If no usable map exists, the runtime uses the bounded direct-steering fallback to preserve playability for existing projects. If a valid navigation map exists but reports no route, the actor stops rather than deliberately steering through obstacles.

This is **navigation-agent integration**, not automatic navmesh generation. A project must provide a baked/registered navigation map before obstacle-aware pathfinding can occur. Automatic navigation-region creation, navmesh baking from approved world geometry, route authoring and device-level navigation validation remain outstanding.

## Remaining Phase 5 work

1. Generate and bake NavigationRegion3D navigation meshes from approved walkable geometry; validate map synchronisation and coverage.
2. Add creator-authored patrol waypoints, guard zones and route validation.
3. Add dialogue definitions, interaction routing and conversation state.
4. Add mission reward/failure rules and checkpoint/death/respawn integration.
5. Expand headless and device playtests for perception, path following, combat, defeat progression and performance.

## Safety and execution boundary

Creator-authored data remains declarative. The compiler emits fixed Godot templates; arbitrary creator-supplied scripts are not evaluated. Godot remains the authoritative gameplay runtime, and existing API routes and gameplay request fields are preserved.
