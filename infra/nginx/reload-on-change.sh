#!/bin/sh
# Starts Nginx, and reloads it when the canary controller writes a new traffic split.
# The controller cannot reload Nginx itself, because that would need access to Docker.
file=/etc/nginx/split/split.conf

(
  loaded=$(md5sum < "$file")
  while sleep 1; do
    now=$(md5sum < "$file")
    [ "$now" = "$loaded" ] && continue
    loaded=$now
    # A broken file is refused here, and Nginx keeps the old split
    nginx -t -q && nginx -s reload
  done
) &

exec nginx -g 'daemon off;'
