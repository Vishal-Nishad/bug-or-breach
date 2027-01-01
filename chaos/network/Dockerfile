# Makes the way to one of our containers bad. It shares the network of that container and changes nothing else.
FROM ghcr.io/shopify/toxiproxy:2.12.0 AS toxiproxy

FROM alpine:3.22
RUN apk add --no-cache iptables
COPY --from=toxiproxy /toxiproxy /toxiproxy-cli /usr/local/bin/
COPY --chmod=755 way.sh /way.sh
ENTRYPOINT ["/way.sh"]
