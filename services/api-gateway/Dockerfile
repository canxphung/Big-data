FROM golang:1.23-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -o /out/api-gateway ./cmd/server

FROM alpine:3.21
RUN apk add --no-cache ca-certificates
WORKDIR /app
COPY --from=build /out/api-gateway /usr/local/bin/api-gateway
COPY internal/config/config.yaml ./config/config.yaml
EXPOSE 8000
CMD ["api-gateway"]
