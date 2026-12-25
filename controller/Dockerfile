FROM golang:1.26-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /controller . \
    && mkdir -p /empty/split /empty/state

# Only the program: no shell and no package manager
FROM scratch
COPY --from=build /controller /controller
# New volumes copy the owner of these folders, so the program can write to them without being root
COPY --from=build --chown=65532:65532 /empty/ /
USER 65532:65532
EXPOSE 8000
HEALTHCHECK --interval=5s --timeout=3s --retries=12 CMD ["/controller", "-health"]
ENTRYPOINT ["/controller"]
