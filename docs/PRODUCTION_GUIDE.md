# Production Operations Guide (`docs/PRODUCTION_GUIDE.md`)

Day-1 SRE runbook for deploying and operating **`rattle-short` v0.2.0** (`FROM scratch`, `741 KiB` static x86-64 Linux ELF, 0 axioms, 0 FFI) in production Kubernetes or Docker environments.

> **Prerequisite reading:** [`SECURITY.md`](../SECURITY.md) (TCB boundary, mandatory Zero-FFI TLS model, SSRF threat model) and [`docs/VERIFICATION_AUDIT.md`](VERIFICATION_AUDIT.md).

---

## 1. Resource Sizing Calculator

Memory footprint is strictly bounded and predictable from configuration:

| Component | Formula | Default Example (2 workers, 1024 conns, 32 MiB cache) |
|---|---|---|
| Binary + runtime baseline | `~1.2 MiB` | `1.2 MiB` |
| Inline RX arenas (`2 KiB`/slot) | `WORKER_THREADS × MAX_CONNS_PER_WORKER × 2 KiB` | `2 × 1024 × 2 KiB = 4.0 MiB` |
| Large RX pool (lazy, `48 KiB`/slot) | Up to `WORKER_THREADS × 64 × 48 KiB` | `1.5 MiB` idle, `6.0 MiB` peak |
| L1 link cache (`CACHE_MAX_CAPACITY_BYTES`) | Configured cap (`0` or `>= 262144`) | `32.0 MiB` |
| GCRA rate limiter (`RATE_LIMIT_MAX_ENTRIES`) | Bounded table across 16 shards | `~16 MiB` max @ `262,144` entries |
| Webhook workers (max 64) | Up to `64 × 256 KiB` stack | `<= 16 MiB` worst-case burst |
| **Recommended Pod Request / Limit** | `requests: 100m / 32Mi`, `limits: 2 / 256Mi` | Fits comfortably in `256 MiB` |

**Database connection rule:**
- `total_pg_conns = replicas × DB_MAX_CONNECTIONS` (max `64` per pod, aligned with `MAX_DB_WORKERS = 64`).
- Leave headroom for PostgreSQL superuser, backups, and rolling `maxSurge: 1` pods (`(replicas + 1) × DB_MAX_CONNECTIONS < max_connections`).

---

## 2. Zero-FFI Enterprise TLS Sidecar Architecture

Because `rattle-short` deliberately links **zero C/TLS libraries** (0 FFI axioms), deploy TLS sidecars in the same pod/network namespace (`127.0.0.1` loopback only):

### Database TLS Sidecar Decision Table

| Option | Template | Prepared Statements | Best For |
|---|---|---|---|
| **PgBouncer (`pool_mode = session`)** | [`deploy/enterprise/pgbouncer/pgbouncer.ini.tmpl`](../deploy/enterprise/pgbouncer/pgbouncer.ini.tmpl) | Compatible with `DB_PREPARED_MODE=named` (default) | Default choice for RDS / Cloud SQL / Aurora / CNPG with connection smoothing. |
| **PgBouncer (`pool_mode = transaction`)** | Same template (uncomment `max_prepared_statements = 64`) | Requires **PgBouncer >= 1.21** + **`DB_PREPARED_MODE=unnamed`** (`pg_wire` also auto-recovers on `42P05`) | Very high pod fan-out sharing few DB backends. Do **not** run DDL migrations through transaction mode. |
| **stunnel (`protocol = pgsql`)** | [`deploy/enterprise/stunnel/stunnel.conf.tmpl`](../deploy/enterprise/stunnel/stunnel.conf.tmpl) | 100% transparent (`named` or `unnamed`) | Simplest 1:1 TLS wrapper when `rattle-short`'s own `PgPool` handles pooling. |

Always configure `server_tls_sslmode = verify-full` (or `verifyChain = yes` + `checkHost` in `stunnel`), bind strictly to `127.0.0.1:5432`, and mount the CA bundle **only** inside the sidecar.

### HTTPS Webhook Egress Sidecar (Envoy)

Configure `WEBHOOK_EGRESS_PROXY=127.0.0.1:8081` alongside [`deploy/enterprise/egress/envoy.yaml`](../deploy/enterprise/egress/envoy.yaml):
- `rattle-short` validates SSRF rules via its RFC 1035 stub resolver, pins a global IP, and sends plaintext loopback:
  - `POST <canonical_target_url> HTTP/1.1`
  - `Host: <target_host>`
  - `X-Webhook-Target: <canonical_target_url>`
  - `X-Webhook-Resolved-Ip: <validated_global_ip>`
  - Optional (when `WEBHOOK_SIGNING_SECRET` is set, `>= 32` bytes in `production`): `X-Webhook-Timestamp: <unix_secs>` and `X-Signature-256: sha256=<hex(HMAC-SHA256(secret, "{unix_secs}.{body}"))>`
- Envoy independently rejects non-`https://` targets and non-global IPs (RFC1918, loopback, link-local, IMDS `169.254.169.254`, CGNAT, ULA, `::ffff:`), strips internal `X-Webhook-*` hop headers, verifies upstream TLS 1.2+ certificates, disables redirects, and enforces a `5s` deadline.
- Back the pod with [`deploy/enterprise/k8s/networkpolicy.yaml`](../deploy/enterprise/k8s/networkpolicy.yaml) for L3/L4 anti-SSRF defense-in-depth.

*(Without `WEBHOOK_EGRESS_PROXY`, `https://` webhooks are declined cleanly with `tls_unsupported++` — zero plaintext downgrade.)*

### Quick-Start Deployments

- **Docker Compose:** `docker compose -f deploy/enterprise/docker-compose.yaml up -d` (or `--profile stunnel`)
- **Enterprise Kubernetes (Kustomize):** `kubectl apply -k deploy/enterprise/k8s/` (replace placeholder `@sha256:...` digests, `<your-rds-or-cloudsql-host>`, and `managed-pg-ca-bundle` ConfigMap first)
- **k3s + Traefik v3.7 Failover:** [`deploy/k3s/ROLLOUT.md`](../deploy/k3s/ROLLOUT.md) and [`deploy/k3s/url-shortener.yaml`](../deploy/k3s/url-shortener.yaml)

---

## 3. Graceful Shutdown & Drain Math

`FROM scratch` contains **no shell and no `sleep` binary**, so `preStop: exec: ["sleep", "5"]` **will fail**. Use Kubernetes v1.30+ native `preStop.sleep`:

```text
terminationGracePeriodSeconds (45s)
  >= preStop.sleep (5s)                    # lets kube-proxy remove pod endpoints
   + SHUTDOWN_GRACE_SECS (15s)             # drains active HTTP/1.1 requests
   + DB_IO_TIMEOUT_MS (3s)                 # worst-case in-flight PG query
   + WEBHOOK_DRAIN_TIMEOUT_MS (5s)         # bounded webhook flush
   + OS / SIGTERM scheduling buffer (17s)
```

On `SIGTERM`:
1. `shutting_down` flag flips immediately → `/ready` returns **`503 Service Unavailable`** with `Retry-After: 1`.
2. After `SHUTDOWN_READINESS_DELAY_MS` (default `0`; recommended `5000` when paired with `preStop.sleep`), workers stop accepting, switch keep-alive responses to `Connection: close`, and drain in-flight requests up to `SHUTDOWN_GRACE_SECS`.
3. DB executor stops accepting new jobs, clock ticker stops, webhook dispatcher drains up to `WEBHOOK_DRAIN_TIMEOUT_MS`, and `PgPool` sends `Terminate ('X')`.

---

## 4. Schema Migrations

- `RUN_MIGRATIONS` defaults to `true` for local parity testing, and `pg_wire::migrations` acquires a PostgreSQL advisory lock so concurrent startups cannot race on DDL.
- **Production recommendation:** Set `RUN_MIGRATIONS=false` on serving replicas.
- **Caveat (v0.2.0):** `rattle-short` does not yet provide a `--migrate-only` CLI flag (after executing migrations it proceeds to serve HTTP). For exit-0 CI/CD PreSync jobs, run SQL via `psql`, or roll a single canary pod with `RUN_MIGRATIONS=true` (see [`deploy/enterprise/k8s/migration-job.yaml`](../deploy/enterprise/k8s/migration-job.yaml)).

---

## 5. Unified Environment Variable Reference (`rattle-short` v0.2.0)

| Env Var | Type | Default | Bounds / Rule | Secret | Notes |
|---|---|---|---|---|---|
| `RUST_ENV` | enum | `development` (`Dockerfile`: `production`) | `production\|prod\|development\|dev\|test` | No | Enables strict production fail-fast checks. |
| `BIND_ADDR` | IPv4 | `0.0.0.0` | Valid IPv4 literal | No | Listener bind address. |
| `SERVER_PORT` | `u16` | `3000` | `1..=65535` | No | HTTP + `/health` + `/ready` + `/metrics`. |
| `WORKER_THREADS` | `u32` | auto (cgroup v2 capped) | `1..=1024` (explicit `0` → Err) | No | `SO_REUSEPORT` epoll workers. |
| `MAX_CONNS_PER_WORKER` | `u32` | `1024` | `16..=65536` | No | Inline RX arena = `workers × max_conns × 2 KiB`. |
| `IDLE_TIMEOUT_SECS` | `u64` | `60` | `1..=300` | No | Silent close on idle keep-alive. |
| `HEADER_TIMEOUT_SECS` | `u64` | `5` | `1..=60` | No | Slowloris header deadline (`408`). |
| `BODY_TIMEOUT_SECS` | `u64` | `15` | `1..=120` | No | Request body deadline (`408`). |
| `REQ_TIMEOUT_SECS` | `u64` | `30` | `1..=300` | No | Absolute request deadline (`408` / `504`). |
| `SHUTDOWN_GRACE_SECS` | `u64` | `15` | `1..=120` | No | Hard drain cap after `SIGTERM`. |
| `SHUTDOWN_READINESS_DELAY_MS` | `u64` | `0` | `0..=30000` | No | Keep serving while `/ready` returns `503`. |
| `DB_HOST` | string | dev: `localhost`; **prod: required** | non-empty UTF-8, no NUL | No | Use `127.0.0.1` with TLS sidecar. |
| `DB_PORT` | `u16` | `5432` | `1..=65535` | No | Loopback sidecar or direct PG port. |
| `DB_USER` | string | dev: `postgres`; **prod: required** | non-empty UTF-8, no NUL | No | PostgreSQL user. |
| `DB_PASSWORD` | string | dev: `postgres`; **prod: required** | valid UTF-8, no NUL | **YES** | Never logged or echoed in errors. |
| `DB_NAME` | string | dev: `postgres`; **prod: required** | non-empty UTF-8, no NUL | No | Database name. |
| `ALLOW_DEFAULT_DB_CREDS` | bool | `false` | `true\|false\|1\|0\|yes\|no` | No | Escape hatch only for isolated local prod-mode benchmarks. |
| `DB_MAX_CONNECTIONS` | `u32` | `10` | `1..=64` | No | Matches `MAX_DB_WORKERS = 64`. |
| `DB_CONNECT_TIMEOUT_MS` | `u64` | `3000` | — | No | TCP connect timeout per PG socket. |
| `DB_IO_TIMEOUT_MS` | `u64` | `3000` | — | No | Socket read/write timeout. |
| `DB_READY_TIMEOUT_MS` | `u64` | `2000` | — | No | `/ready` `SELECT 1` budget. |
| `DB_ACQUIRE_TIMEOUT_MS` | `u64` | `3000` | — | No | Pool borrow wait budget. |
| `DB_STATEMENT_TIMEOUT_MS` | `u64` | `2500` | `0` = server default | No | Server-side PG `statement_timeout`. |
| `DB_CONN_MAX_LIFETIME_SECS` | `u64` | `1800` | — | No | Periodic backend recycle (helps RDS failover). |
| `DB_CONN_IDLE_TIMEOUT_SECS` | `u64` | `300` | — | No | Idle backend eviction timeout. |
| `DB_PREPARED_MODE` | enum | `named` | `named\|unnamed` | No | Set `unnamed` for PgBouncer transaction pooling (auto-recovers on `42P05`). |
| `DB_ALLOW_CLEARTEXT` | bool | `false` | `true\|false\|1\|0\|yes\|no` | No | Allow cleartext password PG auth (avoid outside loopback). |
| `DB_QUEUE_MAX_LEN` | `usize` | `1024` | `16..=65536` | No | Bounded slow-path queue; returns `503 + Retry-After: 1` when full. |
| `RUN_MIGRATIONS` | bool | `true` (`Dockerfile`: `false`) | `true\|false\|1\|0\|yes\|no` | No | Advisory-locked schema bootstrap. Set `false` on serving pods. |
| `CACHE_MAX_CAPACITY_BYTES` | `u64` | `33554432` | `0` or `>= 262144` | No | `0` cleanly disables L0 and L1 caching. |
| `CACHE_TTL_SECS` | `u64` | `60` | `1..=3600` | No | Positive entry TTL (upper bound for takedown lag). |
| `CACHE_NEGATIVE_TTL_SECS` | `u64` | `15` | `0..=300` | No | Negative (`404`) entry TTL. |
| `RATE_LIMIT_PER_SECOND` | `u32` | `10` | `1..=1000000000` | No | Per-client GCRA write limit (`POST /v1/urls`). |
| `RATE_LIMIT_BURST_SIZE` | `u32` | `20` | `1..=u32::MAX` | No | GCRA burst allowance. |
| `RATE_LIMIT_MAX_ENTRIES` | `usize` | `262144` | `1024..=4194304` | No | Bounded memory guard against spoofed-IP DDoS. |
| `CORS_ORIGINS` | CSV | empty (same-origin) | canonical `http(s)://host[:port]`; `*` forbidden in prod | No | Rejects wildcard `*` in `production` (fail fast). |
| `SELF_HOSTS` | CSV | empty | lowercase hostnames | No | Blocks shortening links targeting your own domain (redirect loops). |
| `TRUSTED_PROXY_DEPTH` | `u8` | `0` | `0..=10` | No | Right-to-left `X-Forwarded-For` hops behind ALB/Envoy/NGINX. |
| `ENABLE_HSTS` | bool | `false` | `true\|false\|1\|0\|yes\|no` | No | Emit HSTS header when terminated behind HTTPS edge. |
| `LOG_LEVEL` | enum | `info` | `error\|warn\|info\|debug\|trace` | No | Takes priority over deprecated `RUST_LOG` alias. |
| `LOG_FORMAT` | enum | `json` (prod) / `text` (dev) | `json\|text` | No | Structured lifecycle logs to stderr (no hot-path redirect logs). |
| `METRICS_ENABLED` | bool | `true` | `true\|false\|1\|0\|yes\|no` | No | Enables Prometheus exposition at `GET /metrics`. |
| `METRICS_TOKEN` | string | unset | bearer token | **YES** | When unset in prod, `/metrics` allows trusted internal peers only. |
| `EXPOSE_PROOFS_ENDPOINT` | bool | `true` | `true\|false\|1\|0\|yes\|no` | No | Serves `GET /.well-known/rattle-proofs.json`. |
| `WEBHOOK_EGRESS_PROXY` | `SocketAddr` | unset | loopback `ip:port` | No | Routes `https://` webhooks via Envoy/Caddy TLS sidecar. |
| `WEBHOOK_EGRESS_PROXY_ALLOW_NON_LOOPBACK` | bool | `false` | `true\|false\|1\|0\|yes\|no` | No | Keep `false` unless sidecar is on a private mTLS hop. |
| `WEBHOOK_SIGNING_SECRET` | string | unset | **>= 32 bytes in prod** | **YES** | Adds `X-Webhook-Timestamp` & `X-Signature-256` (HMAC-SHA256). |
| `WEBHOOK_DRAIN_TIMEOUT_MS` | `u64` | `5000` | `0..=30000` | No | Bounded webhook worker flush on `SIGTERM`. |

*(Deprecated aliases kept for compatibility: `RUST_LOG` falls back behind `LOG_LEVEL`; `SENTRY_DSN` / `SENTRY_TRACES_SAMPLE_RATE` are parsed only and emit no network telemetry.)*

---

## 6. Monitoring, SLIs/SLOs & Alert Rules

Enable [`deploy/enterprise/k8s/servicemonitor.yaml`](../deploy/enterprise/k8s/servicemonitor.yaml) to scrape `GET /metrics` every `15s`. Key signals exported by `crates/http_engine/src/metrics.rt`:
- **Availability:** HTTP `5xx` ratio (`< 0.1%` over 5m), `/ready` probe state, `draining` flag.
- **Latency & Saturation:** Redirect L0/L1 hit rate, DB queue `depth` / `high_water` / `rejected_full` / `expired_dropped`, `PgPool` `waiters` / `timeouts_total` / `errors_total` / `retries_total`.
- **Abuse & Egress:** `RateLimiter` `tracked_keys` / `shed_or_evicted`, `WebhookStats` `sent` / `proxied` / `failed` / `dropped_full` / `blocked_ssrf` / `tls_unsupported`.

Recommended starter alerts:
- **Critical — Readiness failing:** `up == 0` or `/ready` returns `503` for `> 1m`.
- **Critical — DB queue saturation:** `increase(...rejected_full[5m]) > 0` or `waiters > 0` sustained `> 2m`.
- **Warning — Cache takedown/eviction churn:** `total_bytes >= 0.95 * max_capacity_bytes` sustained `> 10m`.
- **Warning — HTTPS webhooks dropped:** `increase(...tls_unsupported[5m]) > 0` (verify `WEBHOOK_EGRESS_PROXY` and `envoy-egress` readiness).
- **Warning — SSRF attempts blocked:** spike in `blocked_ssrf` counter (inspect offending callers / logs).

---

## 7. Incident Playbooks

| Scenario | Immediate Action | Verification |
|---|---|---|
| **PostgreSQL primary failover** | `PgPool` drops unhealthy sockets and reconnects automatically; `DB_CONN_MAX_LIFETIME_SECS` clears stale VIP bindings. If failover exceeds `DB_READY_TIMEOUT_MS`, pods go unready without cascading restarts. | Watch `/ready` return `200` and `pg_wire` `retries_total` stabilize. |
| **Emergency link takedown** | Mark `is_active = false` / `deleted_at = NOW()` in PostgreSQL. L1 expires within `CACHE_TTL_SECS` (default `60s`) and L0 pins expire within `<= 5s`. For faster propagation, lower `CACHE_TTL_SECS` or restart pods (`~19 ms` cold start). | Confirm `GET /{short_key}` returns `404` after TTL window. |
| **Global `429` behind ingress/ALB** | Increase `TRUSTED_PROXY_DEPTH` to match the exact number of trusted reverse-proxy hops appending `X-Forwarded-For` (e.g., `1` for ALB, `2` for Cloudflare + ALB). | Verify `429` isolates to abusive client IP rather than ingress pod IP. |
| **Webhook egress outage** | Check `envoy-egress` sidecar logs/readiness on `127.0.0.1:8081` and `NetworkPolicy` egress rules. Confirm `rattle-short` redirects stay unaffected (webhooks are bounded, non-blocking, max 64 workers). | `proxied` resumes climbing and `failed` returns to `0`. |
| **Bad release rollback** | Roll back the Deployment image digest (`kubectl rollout undo deploy/rattle-short`) or flip Traefik `IngressRoute` to fallback ([`deploy/k3s/ROLLOUT.md`](../deploy/k3s/ROLLOUT.md)). Zero schema loss when migrations are backward-compatible. | Verify `/health` (`"engine":"rattle"`), `/ready`, and 5xx rate return to baseline. |
