# High Council integration gateway

Nexora Foundry exposes a small, signed control-plane gateway for work packages authorised by the separate Nexora High Council.

## Security and scope

Set `NEXORA_COUNCIL_INTEGRATION_SECRET` to the same random value (at least 32 characters) configured as `FOUNDRY_INTEGRATION_SECRET` on the High Council API. Never store the secret in source control or browser code.

Every gateway request uses HMAC-SHA256 over the HTTP method, URL path (excluding query parameters), Unix timestamp and exact request body bytes. Requests older than five minutes are rejected. The route-level HMAC check is the only authentication mechanism for `/api/v1/council/*`; the general NEXORA end-user identity middleware deliberately defers those paths to the gateway verifier.

The gateway persists work packages and append-only execution events in the existing NEXORA PostgreSQL control-plane database. It does not share databases with the Council.

## Seat-to-work mapping

Specialist work inherits its parent permanent seat's execution domain:

| Protected seat | Foundry execution domain |
| --- | --- |
| Engine | Runtime engine and performance |
| Gameplay | Gameplay systems and playtesting |
| Art / World | Art assets and world quality |
| AI / NPC | NPC behaviour and dialogue |
| Platform | Creator platform and release pipeline |
| Research | Technical research and validation |

Unknown or cross-functional scopes use a cross-functional Foundry work domain. The mapping classifies work; it does not appoint people or grant repository, production, financial or release permissions.

## API contract

- `POST /api/v1/council/assignments`: idempotently records a responsibility package. Reusing a reference with different content returns conflict.
- `GET /api/v1/council/assignments`: service-authenticated assignment register.
- `POST /api/v1/council/assignments/{assignment_ref}/events`: append a started, blocked, resumed, submitted or reopened event. A submitted event requires evidence references.
- `GET /api/v1/council/events?after_id={sequence}`: ordered append-only event feed for Council reconciliation.

A Foundry `work_submitted` event is only a submission. The Council's independent reviewer or Chair retains the acceptance decision.

## Local-first production boundary

The hosted Foundry API remains an account/billing/control-plane service. Source media, project files, local paths, device identifiers, hardware metrics, GPU work, Blender generation, Godot builds, signing credentials and release binaries stay outside this gateway. Production compute remains on the creator's paired local device.
