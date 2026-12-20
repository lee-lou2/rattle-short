# Zero-Downtime Kubernetes / Traefik v3.7 Rollout Guide

This runbook documents the canary + Traefik v3.7 failover rollout pattern used to serve `rattle-short` (`linux/amd64`, `FROM scratch`) as the primary production engine with an optional standby Rust fallback (for mixed `amd64`/`arm64` clusters or ephemeral x86-64 workers).

## Architecture Overview
- **Primary (`url-shortener-rattle`)**: 100% static `x86-64-v3` Linux ELF binary (`FROM scratch`, non-root UID `65532`, `readOnlyRootFilesystem: true`, `ALL` capabilities dropped).
- **Standby Fallback (`url-shortener-fallback`)**: Optional Rust deployment co-located with PostgreSQL that handles traffic automatically if the primary returns `502`/`503`/`504` (e.g., rolling restarts or ephemeral node pauses).
- **Fast-Fail Transport**: Traefik `ServersTransport` (`dialTimeout: 500ms`, `responseHeaderTimeout: 2s`) + `TraefikService.spec.failover` (`maxRequestBodyBytes: 65536`, 2× the 32 KiB POST limit) + `--providers.kubernetescrd.allowEmptyServices=true`.
- **Schema Safety**: Keep `RUN_MIGRATIONS=false` on the Rattle deployment during canary cutover so it executes DML only against existing production tables.

---

## Phase 1 — Build & Push `FROM scratch` Image (`linux/amd64`)
On an x86-64 Linux host with a verified Rattle `o3 = True` build:

```bash
mkdir -p dist
cp bazel-bin/url_shortener dist/url-shortener-rattle
chmod 0555 dist/url-shortener-rattle
readelf -d dist/url-shortener-rattle | grep NEEDED && echo "ERROR: not static!" && exit 1 || echo "Static ELF verified"

GIT_SHA="$(git rev-parse --short HEAD)"
docker build --platform linux/amd64 -t "<your-registry>/rattle-short:${GIT_SHA}" .
docker image inspect --format '{{.Size}}' "<your-registry>/rattle-short:${GIT_SHA}"
docker push "<your-registry>/rattle-short:${GIT_SHA}"
```

---

## Phase 2 — Canary Validation & Forced Failover Drill
Before switching production traffic:
1. Deploy `url-shortener-rattle`, `url-shortener-fallback`, `ServersTransport`, `TraefikService`, and `canary-ingressroute.yaml`.
2. Verify engine identity, existing keys, `HEAD`, `Connection: close`, and proof manifest:
   ```bash
   curl -s https://canary.example.com/health
   # {"status":"ok","version":"0.1.0","engine":"rattle"}
   curl -s https://canary.example.com/ready
   # {"status":"ok","database":"connected"}
   curl -s https://canary.example.com/.well-known/rattle-proofs.json
   ```
3. Run a forced failover drill by scaling `deploy/url-shortener-rattle` to `0` and verifying immediate `200 OK` failover to `url-shortener-fallback`, then scaling back to `1`.

---

## Phase 3 — Production Cutover & Instant Rollback
1. Point the production `IngressRoute` to `TraefikService/url-shortener-failover` and remove any legacy `Ingress` resource so Traefik routes unambiguously.
2. Verify live `/health` (`"engine":"rattle"`), `/ready`, existing short-link redirects, and `POST /v1/urls` idempotency.
3. **Instant rollback (< 5 s)**: patch the `IngressRoute` service target directly to `url-shortener-fallback` (and revert the GitOps manifest if using ArgoCD). Because the PostgreSQL schema is untouched, rollback loses zero rows or short keys.
