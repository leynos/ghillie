# Build with rootless Podman from the repository root.
FROM python:3.14-slim@sha256:6a27522252aef8432841f224d9baaa6e9fce07b07584154fa0b9a96603af7456 AS build-tools

# The locked FemtoLogging source is a Git dependency with a native extension.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        git=1:2.47.3-0+deb13u1 build-essential=12.12 perl=5.40.1-6+deb13u1 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.13.2

# The Git revision uses edition 2024 and vendored OpenSSL. Keep the toolchain
# in the builder and override the checkout's floating stable channel.
FROM docker.io/library/rust:1.93.1-slim-trixie@sha256:c0a38f5662afdb298898da1d70b909af4bda4e0acff2dc52aea6360a9b9c6956 AS rust-tools

FROM build-tools AS build
COPY --from=rust-tools /usr/local/cargo /usr/local/cargo
COPY --from=rust-tools /usr/local/rustup /usr/local/rustup
ENV CARGO_HOME=/usr/local/cargo RUSTUP_HOME=/usr/local/rustup \
    RUSTUP_TOOLCHAIN=1.93.1 PATH="/usr/local/cargo/bin:$PATH"
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY ghillie ./ghillie
RUN git --version && cargo --version && test -x "$(rustup which rustc)" && perl -MFindBin -e 1
RUN uv sync --locked --no-editable --no-dev

FROM python:3.14-slim@sha256:6a27522252aef8432841f224d9baaa6e9fce07b07584154fa0b9a96603af7456

WORKDIR /app
RUN useradd --create-home --shell /bin/bash --uid 1000 ghillie

# Console scripts contain absolute interpreter paths.
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"

# Copy entrypoint script with execute permissions
COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/ghillie-entrypoint

# Switch to non-root user
USER ghillie

# Expose the default HTTP port
EXPOSE 8080

# Set environment defaults
ENV GHILLIE_HOST=0.0.0.0 \
    GHILLIE_PORT=8080 \
    GHILLIE_LOG_LEVEL=INFO

# Health check for container orchestrators without native probe support
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health')" || exit 1

# Use entrypoint for signal handling
ENTRYPOINT ["ghillie-entrypoint"]

# Default command: run the Ghillie runtime
CMD ["python", "-m", "ghillie.runtime"]
