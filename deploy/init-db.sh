#!/bin/sh

(
  set -eu
  psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    --set=ON_ERROR_STOP=1 --set=app_password="$POSTGRES_APP_PASSWORD" <<'SQL'
CREATE ROLE history_app LOGIN PASSWORD :'app_password';
CREATE DATABASE history_shorts OWNER history_app;
SQL
)
