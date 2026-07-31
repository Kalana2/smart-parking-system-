FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ src/
COPY static/ static/
COPY data/ data/
COPY --chmod=755 <<"EOF" /app/entrypoint.sh
#!/bin/sh
export PYTHONPATH=/app/src
exec python -m uvicorn src.main:app --host 0.0.0.0 --port ${PORT:-8002}
EOF

RUN chmod +x /app/entrypoint.sh

EXPOSE 8002

ENTRYPOINT ["/app/entrypoint.sh"]
