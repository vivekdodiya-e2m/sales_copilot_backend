#!/usr/bin/env sh
set -eu

echo "[entrypoint] Waiting for PostgreSQL database..."
python - <<'PY'
import os, sys, time
import psycopg

url = os.environ.get("DATABASE_URL", "")
conn_url = url.replace("postgresql+psycopg://", "postgresql://").replace("postgres://", "postgresql://")

if conn_url.startswith("postgresql://"):
    for attempt in range(1, 31):
        try:
            with psycopg.connect(conn_url, connect_timeout=3) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
            print("[entrypoint] PostgreSQL is ready.")
            break
        except Exception as exc:
            print(f"[entrypoint] Waiting for PostgreSQL ({attempt}/30): {exc}")
            time.sleep(1.5)
    else:
        print("[entrypoint] ERROR: PostgreSQL did not become ready in time.", file=sys.stderr)
        sys.exit(1)
PY

echo "[entrypoint] Running Alembic migrations..."
alembic upgrade head

if [ "${AUTO_SEED:-true}" = "true" ]; then
    echo "[entrypoint] Running idempotent seed loader..."
    python /app/seed/load_seed.py
fi

echo "[entrypoint] Starting Uvicorn on port ${PORT:-8000}..."
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
