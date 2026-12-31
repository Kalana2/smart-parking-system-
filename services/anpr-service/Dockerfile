ARG PYTHON_IMAGE=python:3.11-slim
FROM ${PYTHON_IMAGE}

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.13.0 torchvision==0.28.0

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
RUN pip uninstall -y opencv-python && pip install --no-cache-dir --force-reinstall opencv-python-headless==5.0.0.93

COPY src/ src/

# Outside /app so the dev compose source mount does not hide it.
COPY --chmod=755 <<"EOF" /usr/local/bin/entrypoint.sh
#!/bin/sh
export PYTHONPATH=/app/src
exec python -m uvicorn src.main:app --host 0.0.0.0 --port ${PORT:-8003}
EOF

# Not root. uid 1000 so files written to bind mounts (slot-service data/) belong to the usual host user;
# a home for model caches (EasyOCR, Ultralytics).
RUN useradd --create-home --uid 1000 app
USER app

EXPOSE 8003

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
