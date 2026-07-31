ARG PYTHON_IMAGE=python:3.11-slim
FROM ${PYTHON_IMAGE}

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch torchvision

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
RUN pip uninstall -y opencv-python && pip install --no-cache-dir --force-reinstall opencv-python-headless

COPY src/ src/

COPY --chmod=755 <<"EOF" /app/entrypoint.sh
#!/bin/sh
export PYTHONPATH=/app/src
exec python -m uvicorn src.main:app --host 0.0.0.0 --port ${PORT:-8003}
EOF

EXPOSE 8003

ENTRYPOINT ["/app/entrypoint.sh"]
