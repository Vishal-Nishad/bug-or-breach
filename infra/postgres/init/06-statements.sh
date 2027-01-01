#!/bin/bash
# Lets monitoring see how long Postgres itself works on a command. So a slow network does not look like a slow database.
# Postgres runs this only for a new database. For an existing one, run it by hand:
#   docker compose exec postgres bash /docker-entrypoint-initdb.d/06-statements.sh
set -e

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -c 'CREATE EXTENSION IF NOT EXISTS pg_stat_statements'
