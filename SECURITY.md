# Security Policy

## Reporting a Vulnerability

Please report security vulnerabilities **privately** before opening a public issue:

- **Primary channel:** GitHub Security Advisories for [`lee-lou2/rattle-short`](https://github.com/lee-lou2/rattle-short/security/advisories/new)
- **Fallback contact:** Open a minimal issue requesting a private security contact channel (do **not** post exploit details, credentials, or production URLs publicly).

### Response Targets

| Stage | Target |
|---|---|
| Initial acknowledgement | Within 3 business days |
| Triage & severity assessment | Within 7 business days |
| Fix or mitigation advisory | Best-effort (experimental showcase; critical SSRF / injection / crash bugs prioritized) |

---

## Supported Versions

| Version | Status | Notes |
|---|---|---|
| `0.2.x` (`main`) | Active (experimental) | Enterprise hardening release: Slowloris deadlines, graceful `SIGTERM` drain, bounded DB queue, advisory-locked migrations, wired loopback `WEBHOOK_EGRESS_PROXY`, HMAC-SHA256 webhook signing, `/metrics`. |
| `0.1.x` | End of life | Superseded by `0.2.x`. |

---

## Formal Verification Scope & Honest TCB Boundary

`rattle-short` is built with [Anthropic's Rattle](https://github.com/anthropics/rattle) and checked with **AnTT** (`0` axioms, `0` FFI axioms, `0` `proved = False`). **This is an experimental showcase — not independently security-audited.**

What **is** checked by AnTT:
- Total (`#[total]`), terminating, panic-free, UB-free pure logic across `common`, `codec` (pure), `views`, `security` (pure), `http_engine` (parser/router/response/conn/addr), `pg_wire` (protocol/auth), and `cache` (math/eviction).
- Functional contracts including Base62 bijectivity, FIPS 180-4 SHA-256, `CL+TE` smuggling rejection, mandatory `nosniff`/zero-CRLF headers, SSRF CIDR filtering, W3C Fetch Metadata `OriginGuard`, overflow-free `u128` GCRA, HTML escaping, and CRLF→LF SHA-256 CSP.

What **must still be trusted** (outside the proof boundary):
- The `.rt` → MIR frontend and contract elaboration (formal semantics cover lowered MIR).
- The AnTT kernel, elaborator, proof cache, and bootstrapped `rattle` compiler binary.
- `x86-model` and the Linux 6.18 syscall model (hardware/kernel match is tested, not proved).
- Manual `unsafe` blocks in `crates/http_engine/src/{server,sys,worker}.rt` (audited via `tests/audit_proofs.py`).
- Timing/power side channels, stack/heap OOM abort-freedom, liveness, PostgreSQL server internals, and edge/sidecar TLS.

---

## Mandatory Zero-FFI TLS Deployment Model

To remain at **0 FFI axioms**, `rattle-short` intentionally links **no** OpenSSL, BoringSSL, or `rustls`:

1. **Ingress TLS:** Terminate public HTTPS at your edge load balancer, Ingress controller, or service mesh (e.g., Traefik, Envoy, AWS ALB). Optionally set `ENABLE_HSTS=true` when strictly behind HTTPS.
2. **PostgreSQL TLS:** `pg_wire` speaks plaintext PostgreSQL wire protocol v3. In production, **always** run the PostgreSQL TLS sidecar from [`deploy/enterprise/`](deploy/enterprise/) (**PgBouncer** with `server_tls_sslmode = verify-full` or **stunnel**) bound strictly to `127.0.0.1:5432` and point `DB_HOST=127.0.0.1`.
3. **HTTPS Webhooks:** Configure `WEBHOOK_EGRESS_PROXY=127.0.0.1:8081` (loopback-enforced by default) pointing at the Envoy/Caddy egress TLS sidecar in [`deploy/enterprise/egress/envoy.yaml`](deploy/enterprise/egress/envoy.yaml). Without a proxy, `https://` webhooks are declined cleanly (`tls_unsupported++`) with **zero plaintext downgrade**.
4. **Metrics Access:** When `METRICS_ENABLED=true`, restrict `/metrics` via `METRICS_TOKEN` and/or Kubernetes `NetworkPolicy` (in `RUST_ENV=production`, unset `METRICS_TOKEN` restricts `/metrics` to trusted internal peers only).

---

## SSRF & Outbound Webhook Threat Model

- **Syntax & host checks:** `parse_web_url_parts` rejects userinfo (`@`), non-`http(s)` schemes, `localhost`, `*.localhost`, single-label domains, and non-global IPv4/IPv6 literals (including 21+ reserved/private/link-local/CGNAT/IMDS/documentation/transition CIDRs and `::ffff:` IPv4-mapped forms).
- **DNS pinning:** Domains resolve through Rattle's pure RFC 1035 stub resolver (`std::net::dns::Resolver::of_system()`, bypassing `/etc/hosts`), fail closed unless **every** returned IP is global, and connect directly to the validated pinned IP (defeating DNS rebinding).
- **Redirect & deadline policy:** Zero `3xx` redirect following; bounded 5 s total deadline; max 64 concurrent in-flight webhook workers.
- **Defense-in-depth with egress proxy:** When delegating `https://` webhooks through `deploy/enterprise/egress/envoy.yaml`, the sidecar enforces TLS 1.2+ certificate verification, blocks RFC1918/link-local/IMDS/ULA CIDRs independently, **and** Kubernetes `NetworkPolicy` blocks private/metadata egress at L3/L4.
- **Authenticity:** Set `WEBHOOK_SIGNING_SECRET` (`>= 32` bytes in `production`) to attach HMAC-SHA256 `X-Signature-256` and `X-Webhook-Timestamp` headers to webhook deliveries.

---

## Secret Handling Guarantees

- `DB_PASSWORD` and `WEBHOOK_SIGNING_SECRET` are **never** emitted in `ConfigError::field_name()`, `ConfigError::expected_hint()`, `PgError::message()`, `PgErrorFields::fmt`, stderr startup diagnostics, HTTP responses, or `/metrics`.
- In `RUST_ENV=production`, startup fails fast if `DB_HOST`, `DB_USER`, `DB_PASSWORD`, or `DB_NAME` are unset (unless `ALLOW_DEFAULT_DB_CREDS=true` is explicitly set for isolated local benchmarks).
- Do not commit secrets to manifests; use Kubernetes `ExternalSecret` / Vault / cloud secret managers ([`deploy/enterprise/k8s/external-secret.yaml`](deploy/enterprise/k8s/external-secret.yaml)).
