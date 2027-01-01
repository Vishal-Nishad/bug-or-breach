#!/bin/bash
# The event service has its own database and login. It cannot read guests, proposals or investigations.
# Postgres runs this only for a new database. For an existing one, run it by hand:
#   docker compose exec postgres bash /docker-entrypoint-initdb.d/05-events.sh
set -e

psql -v ON_ERROR_STOP=1 -v password="$EVENTS_DB_PASSWORD" --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
CREATE ROLE events LOGIN PASSWORD :'password' CONNECTION LIMIT 20;
CREATE DATABASE events OWNER events;
CREATE DATABASE events_test OWNER events;
SQL
