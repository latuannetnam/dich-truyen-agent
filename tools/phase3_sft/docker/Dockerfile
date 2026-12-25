FROM pytorch/pytorch:2.6.0-cuda12.4-cudnn9-runtime

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential git curl ca-certificates && rm -rf /var/lib/apt/lists/*

# Pinned Unsloth + Gemma 4 stack (rebuilt explicitly via Cloud Build, never on A100 runtime).
# Capture exact `pip freeze` lock after the first Cloud Build canary image.
RUN pip install --upgrade pip && pip install \
    "unsloth==2026.4.4" \
    "transformers>=4.57.0,<5.0.0" \
    "peft>=0.15.0,<0.18.0" \
    "trl>=0.16.0,<0.20.0" \
    "bitsandbytes>=0.45.5" \
    "accelerate>=1.5.0" \
    "datasets>=3.4.0" \
    "safetensors>=0.5.3" \
    "google-cloud-storage>=3.0.0"

WORKDIR /app
COPY tools/phase3_sft /app/tools/phase3_sft
ENTRYPOINT ["python", "-m", "tools.phase3_sft.train_sft"]
