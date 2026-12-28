#!/usr/bin/env sh
# Insert sample registered vehicles into the running compose postgres. Safe to re-run.
set -eu
cd "$(dirname "$0")/../.."
docker compose exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
INSERT INTO vehicles (plate_number, owner_name, vehicle_type) VALUES
    ('ABC1234', 'John Silva', 'car'),
    ('CAB5678', 'Nimal Perera', 'van'),
    ('BHA9012', 'Kamala Fernando', 'motorcycle')
ON CONFLICT (plate_number) DO NOTHING;
SQL
