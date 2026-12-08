ARG BASE_IMAGE=python:3.11-slim
FROM ${BASE_IMAGE}

ARG PIP_INDEX_URL=https://pypi.org/simple
ARG INSTALL_CUDA12_RUNTIME=0
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LD_LIBRARY_PATH=/usr/local/nvidia/lib:${LD_LIBRARY_PATH} \
    WHISPER_HOST=0.0.0.0 \
    WHISPER_PORT=9900 \
    WHISPER_MODEL_DIR=/models/large-v3-turbo

WORKDIR /app
COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" -r requirements.txt
RUN if [ "${INSTALL_CUDA12_RUNTIME}" = "1" ]; then \
      pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" \
        nvidia-cublas-cu12==12.4.5.8 \
        nvidia-cudnn-cu12==9.1.0.70 \
      && mkdir -p /usr/local/nvidia/lib \
      && find "$(python3 -c 'import site; print(site.getsitepackages()[0])')/nvidia" \
        -type f -name '*.so.*' -exec ln -sf {} /usr/local/nvidia/lib/ \;; \
    fi
COPY app ./app

RUN addgroup --system --gid 10001 app \
    && adduser --system --uid 10001 --ingroup app app
USER app
EXPOSE 9900

HEALTHCHECK --interval=15s --timeout=5s --start-period=40s --retries=5 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9900/readyz', timeout=3)"

ENTRYPOINT ["python3", "-m", "app.server"]
