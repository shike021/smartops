FROM rust:1.85-slim AS build

WORKDIR /app/guard
COPY guard /app/guard
RUN cargo build --release

FROM debian:bookworm-slim
COPY --from=build /app/guard/target/release/smartops-guard /usr/local/bin/smartops-guard
EXPOSE 8010
CMD ["smartops-guard"]

