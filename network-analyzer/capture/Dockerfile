FROM alpine:3.22

RUN apk add --no-cache tcpdump
COPY --chmod=755 capture.sh /capture.sh
ENTRYPOINT ["/capture.sh"]
