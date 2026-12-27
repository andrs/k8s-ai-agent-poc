#!/bin/sh
set -e
python - <<'PY'
import os, sys, time
missing = [v for v in ("AWS_REGION", "MODEL_ID", "DATABASE_URL") if not os.getenv(v)]
if missing:
    sys.exit(f"Missing required env vars: {missing}")
import psycopg
for attempt in range(30):  # Postgres may still be starting
    try:
        psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=3).close()
        break
    except psycopg.OperationalError as e:
        error = str(e).strip()
        time.sleep(2)
else:
    sys.exit(f"Postgres is unreachable: {error}")
PY
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
