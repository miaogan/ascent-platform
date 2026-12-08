FROM golang:1.26-alpine AS builder
WORKDIR /src
# 默认走国内镜像：本机网络到 proxy.golang.org 可能被拒（connection refused）。
# 海外环境可用 --build-arg GOPROXY=https://proxy.golang.org,direct 覆盖。
ARG GOPROXY=https://goproxy.cn,direct
ENV GOPROXY=${GOPROXY}
COPY go.mod go.sum ./
RUN go mod download
COPY . .
ARG SERVICE=gateway
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/service ./cmd/${SERVICE}

FROM alpine:3.21
ARG INSTALL_RUNTIMES=false
RUN if [ "$INSTALL_RUNTIMES" = "true" ]; then apk add --no-cache python3 nodejs; fi \
    && adduser -D -u 10001 app \
    && mkdir -p /data/objects \
    && chown -R app:app /data
USER app
COPY --from=builder /out/service /service
ENTRYPOINT ["/service"]
