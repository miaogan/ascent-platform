FROM python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.org/simple
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WHISPER_HOST=0.0.0.0 \
    WHISPER_PORT=9900 \
    WHISPER_MODEL_DIR=/models/large-v3-turbo

WORKDIR /app
COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" -r requirements.txt
COPY app ./app

RUN addgroup --system --gid 10001 app \
    && adduser --system --uid 10001 --ingroup app app
USER app
EXPOSE 9900

HEALTHCHECK --interval=15s --timeout=5s --start-period=40s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9900/readyz', timeout=3)"

ENTRYPOINT ["python", "-m", "app.server"]
