#!/bin/sh
# Certificates for HTTPS on this computer. They are only for development.
# On Linux or a Mac: sh scripts/generate-dev-certs.sh. On Windows, generate-dev-certs.ps1 runs the same file.
set -e

if [ "$1" != inside ]; then
  cd "$(dirname "$0")/.."
  mkdir -p infra/nginx/certs
  exec docker run --rm -v "$PWD/infra/nginx/certs:/certs" -v "$PWD/scripts/generate-dev-certs.sh:/make.sh:ro" alpine:3.22 sh /make.sh inside
fi

apk add --no-cache openssl > /dev/null
names='subjectAltName=DNS:booking.test,DNS:localhost,IP:127.0.0.1'
openssl req -x509 -nodes -days 365 -newkey rsa:2048 -keyout /certs/booking.key -out /certs/booking.crt \
  -subj '/CN=booking.test' -addext "$names" -addext 'keyUsage=critical,digitalSignature,keyEncipherment,keyCertSign'
cp /certs/booking.crt /certs/localhost.crt
cp /certs/booking.key /certs/localhost.key
# Only for the fault certificate-expired in chaos/break.py
openssl req -x509 -CA /certs/booking.crt -CAkey /certs/booking.key -key /certs/booking.key \
  -not_before 20250101000000Z -not_after 20260101000000Z -out /certs/expired.crt \
  -subj '/O=Booking/CN=booking.test' -addext 'basicConstraints=critical,CA:FALSE' -addext "$names"
