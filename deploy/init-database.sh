#!/bin/sh
# Creates the database and its two roles. Runs once, when the Postgres volume is empty.
# `platform_owner` owns the tables and runs migrations. `app` serves traffic and is bound by row-level security.
set -eu
owner_password=$(cat /run/secrets/db_owner_password)
app_password=$(cat /run/secrets/db_app_password)
psql -v ON_ERROR_STOP=1 -v owner="$owner_password" -v app="$app_password" -U "$POSTGRES_USER" <<'SQL'
CREATE ROLE platform_owner LOGIN PASSWORD :'owner';
CREATE ROLE app LOGIN PASSWORD :'app';
CREATE DATABASE platform OWNER platform_owner;
\connect platform
CREATE EXTENSION vector;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CREATE, USAGE ON SCHEMA public TO platform_owner;
SQL
