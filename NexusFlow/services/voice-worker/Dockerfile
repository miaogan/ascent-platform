ARG BASE_IMAGE=python:3.11-slim
FROM ${BASE_IMAGE}

WORKDIR /app
COPY voice_worker.py /app/voice_worker.py
COPY voice_training.py /app/voice_training.py
RUN python -m pip install --no-cache-dir numpy soundfile

ENTRYPOINT ["python", "/app/voice_worker.py"]
