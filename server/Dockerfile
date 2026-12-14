# WEBNOTE server image for Railway (or any Docker host). Build context: this folder.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/opt/hf \
    PIPER_VOICE=/opt/piper/en_US-lessac-medium.onnx \
    WHISPER_MODEL=base.en

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# Bake the speech models into the image, so a fresh start does not download them.
RUN python -m piper_tts.download_voices --download-dir /opt/piper en_US-lessac-medium \
 && python -c "from faster_whisper import WhisperModel; WhisperModel('base.en', device='cpu', compute_type='int8')"

COPY . .

# Railway sets PORT. Data files go to the volume named by WEBNOTE_DATA_DIR (see storage.py).
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
