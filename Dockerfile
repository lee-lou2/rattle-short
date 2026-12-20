# Ultra-minimal `FROM scratch` OCI image for the formally verified static x86-64 Linux Rattle binary.
#
# Why `FROM scratch`:
#   - Rattle emits a 100% static x86-64 Linux ELF binary (zero glibc, zero musl, zero dynamic linker).
#   - `views/index.html` and `views/redirect.html` are compile-time embedded in `crates/views`.
#   - Under pure-Rattle Option A (zero FFI axioms, no TLS sidecar inside this image), no CA cert bundle
#     is required in `scratch`. (If an external TLS sidecar is enabled, only that sidecar mounts CA roots.)
#
# Usage (after building the verified `o3 = True` static binary on x86-64 Linux):
#   cp bazel-bin/url_shortener dist/url-shortener-rattle
#   chmod 0555 dist/url-shortener-rattle
#   docker build --platform linux/amd64 -t rattle-short:<git-sha> .
#
# Optional: override binary path with `--build-arg BINARY=path/to/binary`.
# Note: `scratch` intentionally contains no shell or `wget`, so no `HEALTHCHECK CMD` is defined.
# Kubernetes uses external `httpGet` probes on `/health` and `/ready`.

ARG BINARY=dist/url-shortener-rattle

FROM scratch AS runtime

LABEL org.opencontainers.image.title="rattle-short" \
      org.opencontainers.image.description="Formally verified static x86-64 Linux URL shortener built in Rattle (AnTT, 0 FFI axioms)" \
      org.opencontainers.image.source="https://github.com/lee-lou2/rattle-short" \
      org.opencontainers.image.licenses="MIT"

ARG BINARY
COPY --chmod=0555 ${BINARY} /url-shortener

# Non-root numeric UID/GID (distroless `nonroot` convention; no /etc/passwd needed in scratch).
USER 65532:65532

ENV RUST_ENV=production \
    LOG_LEVEL=info \
    SERVER_PORT=3000 \
    RUN_MIGRATIONS=false \
    CACHE_MAX_CAPACITY_BYTES=33554432

EXPOSE 3000

ENTRYPOINT ["/url-shortener"]
