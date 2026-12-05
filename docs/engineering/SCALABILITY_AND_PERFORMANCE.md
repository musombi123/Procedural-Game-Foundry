# NEXORA scalability and performance controls

## Execution topology

NEXORA is intentionally split into two scaling domains:

- **Cloud control plane:** independent NEXORA identity, sessions, commerce, export-credit ledger, product metadata and (when configured) finished-artifact delivery.
- **Creator execution plane:** the paired Local Agent runs Blender, Godot, FFmpeg, asset conversion, project storage and game exports on the creator's own computer. Creator projects and raw media are not uploaded to shared compute.

This is a product boundary, not just a deployment optimization. Adding cloud API replicas must not silently move project processing into the cloud or couple NEXORA to RevelaCode's account database.

## Changes in this hardening pass

- Reuse PostgreSQL connections through a bounded per-process `psycopg_pool` pool.
- Configure pool size with `NEXORA_DB_POOL_MAX` (default 4, allowed 2–20) and acquisition timeout with `NEXORA_DB_POOL_TIMEOUT_SECONDS` (default 5 seconds, allowed 1–20). The waiting queue is capped at 100 requests per process by default and can be tuned with `NEXORA_DB_POOL_MAX_WAITING` (1–1,000).
- Return connections to the pool after every identity and commerce transaction.
- Initialize identity and commerce schemas once per process, not on each account or billing request. PostgreSQL advisory transaction locks serialize first-time schema setup across API replicas.
- Add indexes for common commerce account/status and account/ledger history reads.
- Replace the workspace API's process-wide write lock with per-project locks. Writes to one project remain serialized; independent projects can progress concurrently.
- Bound simultaneous local production jobs with `NEXORA_MAX_ACTIVE_LOCAL_JOBS` (default 2, allowed 1–8). Excess work receives HTTP 429 with a stable capacity error instead of launching another CPU/RAM-heavy process.
- Index local jobs by project and resolve artifact downloads through the job index instead of scanning every project directory on each request.

### Database connection budget

The pool limit applies **per API process**, not per deployment. Before increasing replicas or Uvicorn workers, calculate:

`maximum database connections = API processes × NEXORA_DB_POOL_MAX + migration/admin/other service connections`

Keep that total below the Neon project's connection limit. Prefer Neon pooled connection URLs for horizontally scaled web services. Do not set an unlimited pool size to chase throughput; it moves queueing into PostgreSQL and can reduce total throughput.

## Traffic-handling requirements

For production scale, the cloud deployment should:

1. Run multiple stateless API replicas behind the platform load balancer; use `/health` for liveness and `/ready` for database-aware readiness; keep uploads and finished artifacts out of the API process.
2. Use the dedicated NEXORA PostgreSQL database, pooled connections, indexes, transaction-safe idempotency and automated backups.
3. Put static frontend files and finished Web-game bundles behind a CDN/object store. Keep APK/AAB and desktop artifacts in object storage with checksum, owner, platform, version and immutable release metadata.
4. Apply edge/WAF rate limits to login, registration, receipt claims, payment verification and expensive metadata endpoints. Rate limits must be shared across replicas; an in-memory per-process counter is not a production-wide limiter.
5. Set request-body and upload-size limits at the edge and application. Never allow a creator's source media or project archive to enter the hosted control plane.
6. Add request latency/error metrics, database pool wait time, active connections, 429/5xx rates, payment reconciliation lag, and artifact upload/download metrics.
7. Use background workers and a durable queue for non-interactive cloud work. Do not use FastAPI in-process `BackgroundTasks` as a durable multi-replica queue.
8. Test backup restore, database failover, deploy rollback, and object-store lifecycle policies.

## Capacity test plan

Use the k6 script at `tests/performance/nexora-control-plane.js` against a staging deployment. Set `NEXORA_BASE_URL` and a dedicated staging-only `NEXORA_ACCESS_TOKEN`. Start with 25 virtual users, then 100, 250 and 500; only increase after observing database pool wait, CPU, memory, p95 latency and error rates. Do not run receipt verification or payment mutation tests against production.

Initial engineering targets (to be validated, not claimed as current results):

- Read-only authenticated control-plane requests: p95 below 300 ms under the agreed baseline load.
- Account/session metadata writes: p95 below 500 ms under the agreed baseline load.
- Unexpected 5xx rate below 0.5%; overload should return controlled 429/503 responses rather than exhausting workers.
- No cross-account reads, duplicate credit grants, duplicate reservations, or lost ledger entries under concurrent requests.

## Known release gaps

The code changes above improve database and local write contention; they do **not** prove unlimited traffic capacity. Before a high-volume public launch, still complete:

- a shared edge rate limiter/WAF policy and bot protection;
- a durable cloud task queue for cloud-side asynchronous tasks;
- object storage/CDN for finished artifact delivery;
- staging load tests at the expected peak and burst profile;
- production connection-budget configuration for the actual Render worker count and Neon plan;
- external monitoring and alerting;
- creator-device job admission limit tuning and cancellation/recovery stress tests.

NEXORA's local-first compute model means a creator's machine remains its own capacity boundary. The cloud can scale account and delivery traffic independently without claiming that one local computer can process every creator's build.