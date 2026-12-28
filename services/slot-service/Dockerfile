FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ src/
COPY static/ static/
COPY data/ data/

# Outside /app so the dev compose source mount does not hide it.
COPY --chmod=755 <<"EOF" /usr/local/bin/entrypoint.sh
#!/bin/sh
export PYTHONPATH=/app/src
exec python -m uvicorn --factory src.main:build_app --host 0.0.0.0 --port ${PORT:-8002}
EOF

EXPOSE 8002

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
