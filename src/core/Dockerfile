FROM golang:1.27-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY cmd ./cmd
COPY internal ./internal
RUN CGO_ENABLED=0 go build -trimpath -o /out/core ./cmd/core

FROM alpine:3.22
RUN apk add --no-cache curl && adduser -D -u 10001 app
COPY --from=build --chmod=755 /out/core /app/core
COPY internal/store/migrations /app/migrations
RUN chmod -R a+rX /app/migrations
ENV MIGRATIONS_DIR=/app/migrations
USER app
EXPOSE 8080
ENTRYPOINT ["/app/core"]
