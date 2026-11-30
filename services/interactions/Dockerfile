# Interactions service image. Build from the repository root, because the service depends
# on libs/go through a replace directive:
#
#   docker build -f services/interactions/Dockerfile -t mycilinder-interactions .
#
# The same image runs locally (Compose) and on ECS; only the environment differs (see
# services/interactions/.env.example and internal/config).

FROM golang:1.25 AS build
WORKDIR /src

# Module files first, so dependency downloads are cached across code changes.
COPY libs/go/go.mod libs/go/go.sum libs/go/
COPY services/interactions/go.mod services/interactions/go.sum services/interactions/
WORKDIR /src/services/interactions
ENV GOWORK=off
RUN go mod download

COPY libs/go /src/libs/go
COPY services/interactions /src/services/interactions
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/interactions ./cmd/interactions

# Distroless static: no shell or package manager, CA certificates included (needed for
# Cognito JWKS, RDS Proxy, and ElastiCache TLS), runs as uid 65532.
FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=build /out/interactions /interactions
USER nonroot:nonroot
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 CMD ["/interactions", "healthcheck"]
ENTRYPOINT ["/interactions"]
