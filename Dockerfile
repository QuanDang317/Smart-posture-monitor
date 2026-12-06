FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    YOLO_CONFIG_DIR=/tmp/Ultralytics \
    TORCH_HOME=/tmp/torch \
    MPLCONFIGDIR=/tmp/matplotlib \
    ALLOWED_ORIGINS=http://localhost:8000,http://127.0.0.1:8000

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 --shell /bin/bash appuser

COPY requirements.txt .
RUN pip install --default-timeout=100 --retries 5 --index-url https://download.pytorch.org/whl/cpu torch torchvision \
    && pip install --default-timeout=100 --retries 5 -r requirements.txt

COPY --chown=appuser:appuser app ./app
COPY --chown=appuser:appuser src ./src
COPY --chown=appuser:appuser models ./models

RUN mkdir -p /tmp/Ultralytics /tmp/torch /tmp/matplotlib \
    && chown -R appuser:appuser /tmp/Ultralytics /tmp/torch /tmp/matplotlib /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/info', timeout=3)" || exit 1

CMD ["uvicorn", "app.app:app", "--host", "0.0.0.0", "--port", "8000"]
