ARG RUST_IMAGE=rust:1.100-slim-bookworm
ARG RUNTIME_IMAGE=debian:bookworm-slim

FROM ${RUST_IMAGE} AS build
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
COPY src/ src/
RUN cargo build --release --locked

FROM ${RUNTIME_IMAGE}
RUN useradd --create-home --uid 1000 app
COPY --from=build /build/target/release/api-gateway /usr/local/bin/api-gateway

USER app
EXPOSE 5000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD ["api-gateway", "healthcheck"]

CMD ["api-gateway"]
