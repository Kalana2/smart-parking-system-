ARG PYTHON_IMAGE=python:3.11-slim
FROM ${PYTHON_IMAGE}

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.13.0 torchvision==0.28.0

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
RUN pip uninstall -y opencv-python && pip install --no-cache-dir --force-reinstall opencv-python-headless==5.0.0.93

COPY src /app

# Not root. uid 1000 so files written to bind mounts (slot-service data/) belong to the usual host user;
# a home for model caches (EasyOCR, Ultralytics).
RUN useradd --create-home --uid 1000 app
USER app

EXPOSE 8001

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8001"]
