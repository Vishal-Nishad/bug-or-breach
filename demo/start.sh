#!/bin/bash
# The live demo on Linux, for example in a GitHub Codespace:
#   bash demo/start.sh build     once: passwords, certificates and images, about 10 minutes
#   bash demo/start.sh           start everything. Ctrl+C ends the page and repairs what was broken
set -euo pipefail
cd "$(dirname "$0")/.."

SERVICES="nginx outbox-relay celery_worker mailhog mcp-server web agent event-service agent-relay approval-relay
  kafka-exporter postgres-exporter redis-exporter network-analyzer"

if [ ! -f .env ]; then # new passwords for each computer. Letters and digits only, see .env.example
  while IFS= read -r line; do
    if [[ $line == *=change_me || $line == *_change_me ]]; then line="${line%%=*}=$(openssl rand -hex 16)"; fi
    printf '%s\n' "$line"
  done < .env.example > .env
  chmod 600 .env
fi
if [ ! -f infra/nginx/certs/booking.crt ]; then sh scripts/generate-dev-certs.sh; fi

if [ "${1:-}" = build ]; then
  # Also everything that these services need, or the first start downloads and builds the rest while somebody waits
  ALL="$SERVICES locust way-v1 way-v2 way-redis way-postgres"
  docker compose --profile chaos pull --ignore-buildable --include-deps $ALL
  docker compose --profile chaos build --with-dependencies $ALL
  docker build --target demo --output web/dist-demo web
  exit
fi

if [ -z "${GROQ_API_KEY:-}" ] && ! grep -q '^GROQ_API_KEY=.' .env; then
  echo "There is no key for the AI. Add the secret GROQ_API_KEY for this Codespace, or write it into .env" >&2
  exit 1
fi
docker compose up -d $SERVICES
exec python3 demo/server.py
