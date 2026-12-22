# Ultra-minimal `FROM scratch` OCI image for the formally verified static x86-64 Linux Rattle binary.
#
# Why `FROM scratch`:
#   - Rattle emits a 100% static x86-64 Linux ELF binary (zero glibc, zero musl, zero dynamic linker).
#   - `views/index.html` and `views/redirect.html` are compile-time embedded in `crates/views`.
#   - Pure-Rattle stays at zero FFI axioms (no OpenSSL/rustls inside this image), so no CA cert bundle
#     is required in `scratch`. For TLS PostgreSQL or HTTPS webhooks, pair with the sidecars in
#     `deploy/enterprise/` (only those sidecars mount CA roots).
#
# Usage (after building the verified `o3 = True, whole_program = True` static binary on x86-64 Linux):
#   cp bazel-bin/url_shortener dist/url-shortener-rattle
#   chmod 0555 dist/url-shortener-rattle
#   docker build --platform linux/amd64 \
#     --build-arg VERSION=0.2.0 \
#     --build-arg REVISION="$(git rev-parse --short HEAD)" \
#     --build-arg CREATED="$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
#     -t rattle-short:0.2.0 .
#
# Optional: override binary path with `--build-arg BINARY=path/to/binary`.
# Note: `scratch` intentionally contains no shell or `wget`, so no `HEALTHCHECK CMD` is defined.
# Kubernetes uses external `httpGet` probes on `/health` and `/ready` and native `preStop.sleep`.

ARG BINARY=dist/url-shortener-rattle

FROM scratch AS runtime

ARG BINARY
ARG VERSION=0.2.0
ARG REVISION=unknown
ARG CREATED=unknown

LABEL org.opencontainers.image.title="rattle-short" \
      org.opencontainers.image.description="Formally verified static x86-64 Linux URL shortener built in Rattle (AnTT, 0 FFI axioms)" \
      org.opencontainers.image.source="https://github.com/lee-lou2/rattle-short" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}" \
      org.opencontainers.image.licenses="MIT"

COPY --chmod=0555 ${BINARY} /url-shortener

# Non-root numeric UID/GID (distroless `nonroot` convention; no /etc/passwd needed in scratch).
USER 65532:65532

ENV RUST_ENV=production \
    LOG_LEVEL=info \
    LOG_FORMAT=json \
    METRICS_ENABLED=true \
    SERVER_PORT=3000 \
    RUN_MIGRATIONS=false \
    CACHE_MAX_CAPACITY_BYTES=33554432

EXPOSE 3000

ENTRYPOINT ["/url-shortener"]
