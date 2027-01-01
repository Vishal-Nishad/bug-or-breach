#!/bin/sh
# Starts Nginx, and reloads it when the canary controller writes a new traffic split, when there is a new certificate, or when a
# person switches the limit for logins on or off.
# The controller cannot reload Nginx itself, because that would need access to Docker.
split=/etc/nginx/split/split.conf
from=/etc/nginx/certs  # the files on the computer. Nginx uses a copy, so it never reads one that is only half written
to=/etc/nginx/tls
limits=/etc/nginx/limits

copy_certificate() { mkdir -p "$to" && cp "$from/booking.crt" "$from/booking.key" "$to/"; }
state() { cat "$@" | md5sum; }

mkdir -p "$limits" && : > "$limits/logins.conf"  # empty means no limit
copy_certificate
(
  made=$(state "$from"/booking.*)
  loaded=$(state "$split" "$to"/* "$limits"/*)
  while sleep 1; do
    new=$(state "$from"/booking.*)
    [ "$new" = "$made" ] || { made=$new; copy_certificate; }
    now=$(state "$split" "$to"/* "$limits"/*)
    [ "$now" = "$loaded" ] && continue
    loaded=$now
    # A broken file is refused here, and Nginx keeps the old one
    nginx -t -q && nginx -s reload
  done
) &

exec nginx -g 'daemon off;'
