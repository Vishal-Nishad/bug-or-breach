#!/bin/bash
# The approval service has its own database and login. It cannot read guests, rooms or bookings.
# Postgres runs this only for a new database. For an existing one, run it by hand:
#   docker compose exec postgres bash /docker-entrypoint-initdb.d/03-approvals.sh
set -e

psql -v ON_ERROR_STOP=1 -v password="$APPROVALS_DB_PASSWORD" --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
CREATE ROLE approvals LOGIN PASSWORD :'password' CONNECTION LIMIT 20;
CREATE DATABASE approvals OWNER approvals;
CREATE DATABASE approvals_test OWNER approvals;
SQL
