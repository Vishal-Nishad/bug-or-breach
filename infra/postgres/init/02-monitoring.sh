#!/bin/bash
# A login for monitoring. It can read statistics, but no guests, rooms or bookings.
# Postgres runs this only for a new database. For an existing one, run it by hand:
#   docker compose exec postgres bash /docker-entrypoint-initdb.d/02-monitoring.sh
set -e

psql -v ON_ERROR_STOP=1 -v password="$MONITORING_DB_PASSWORD" --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
CREATE ROLE monitoring LOGIN PASSWORD :'password' CONNECTION LIMIT 5;
GRANT pg_monitor TO monitoring;
SQL
