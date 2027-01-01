FROM golang:1.26-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /event-service .

# The tests need a real Postgres, so Compose runs this stage as `event-service-tests`. It is not in the program's image.
# Not alpine, because the check for race conditions needs a C compiler
FROM golang:1.26 AS test
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
COPY --from=contracts . /contracts/
ENV CONTRACT=/contracts/events.asyncapi.yaml
CMD ["sh", "-c", "test -z \"$(gofmt -l .)\" || { gofmt -d .; exit 1; }; go vet ./... && go test -race -timeout 120s ./..."]

# Only the program and the formats: no shell and no package manager
FROM scratch
COPY --from=build /event-service /event-service
COPY --from=contracts events.asyncapi.yaml diagnosis.schema.json /contracts/
ENV CONTRACT=/contracts/events.asyncapi.yaml
USER 65532:65532
EXPOSE 8000
HEALTHCHECK --interval=5s --timeout=3s --retries=12 CMD ["/event-service", "health"]
ENTRYPOINT ["/event-service"]
CMD ["serve"]
