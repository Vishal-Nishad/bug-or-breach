#!/bin/bash
# The search index of the runbooks. Everything in it is made from the files, so it can be deleted at any time.
# The login `runbooks` builds the index. The MCP server gets only `runbooks_reader`, which can read and nothing else.
# Postgres runs this only for a new database.
set -e

psql -v ON_ERROR_STOP=1 -v password="$RUNBOOKS_READER_PASSWORD" --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
CREATE EXTENSION vector;
CREATE ROLE runbooks_reader LOGIN PASSWORD :'password' CONNECTION LIMIT 10;
ALTER ROLE runbooks_reader SET statement_timeout = '3s';
ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO runbooks_reader;

-- For the tests. This login owns an empty database and nothing else, so its password is no secret.
CREATE ROLE runbooks_test LOGIN PASSWORD 'runbooks_test' CONNECTION LIMIT 10;
CREATE DATABASE runbooks_test OWNER runbooks_test;
\connect runbooks_test
CREATE EXTENSION vector;
SQL
