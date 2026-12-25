#!/bin/bash
# The agent saves its investigations in its own database. Its login cannot read guests or proposals.
# Postgres runs this only for a new database. For an existing one, run it by hand:
#   docker compose exec postgres bash /docker-entrypoint-initdb.d/04-agent.sh
set -e

psql -v ON_ERROR_STOP=1 -v password="$AGENT_DB_PASSWORD" --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
CREATE ROLE agent LOGIN PASSWORD :'password' CONNECTION LIMIT 20;
CREATE DATABASE agent OWNER agent;
CREATE DATABASE agent_test OWNER agent;
SQL
