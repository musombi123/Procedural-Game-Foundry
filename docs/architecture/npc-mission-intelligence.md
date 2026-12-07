# Phase 5 — NPC & Mission Intelligence

## First delivery: deterministic NPC combat state machine

The assembled Godot runtime now emits a bounded, fixed-template actor controller with explicit states:

- **IDLE** — remains stationary
- **PATROL** — follows a deterministic patrol orbit around its authored spawn point
- **GUARD** — holds its post and returns after pursuing a detected player
- **ALERT** — remembers a lost target for a short grace period
- **CHASE** — pursues a detected player
- **ATTACK** — applies configured damage with a cooldown
- **RETURN** — moves back toward the authored post
- **DEAD** — terminal state; defeat objectives are reported once

Actor health, movement speed, detection range, attack range and damage are bounded by the creator-authored gameplay contract. Defeat objectives are advanced only when the matching actor reaches its terminal state. Repeated damage after death cannot award duplicate objective progress.

## Runtime boundary

The current delivery is a deterministic distance-based steering controller. It does **not** claim obstacle-aware pathfinding or baked navigation meshes. Actors are still attached to imported GLB rigs; this phase does not yet provide full skeletal locomotion, animation blending, cover seeking, squad tactics or dynamic obstacle avoidance.

## Remaining Phase 5 work

1. Bake and validate navigation meshes from approved walkable world geometry.
2. Integrate NavigationAgent3D path following with safe fallback when no navigation map is available.
3. Add creator-authored patrol routes and guard zones with reference validation.
4. Add dialogue definitions, interaction routing and conversation state.
5. Add mission failure/reward rules and checkpoint/death/respawn integration.
6. Expand headless and device playtests to verify actor perception, movement, damage, defeat progression and performance.

Creator-authored data remains declarative. The compiler continues to emit fixed templates; arbitrary creator-supplied scripts are never evaluated.
