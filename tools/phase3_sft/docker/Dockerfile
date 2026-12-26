FROM pytorch/pytorch:2.6.0-cuda12.4-cudnn9-runtime

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential git curl ca-certificates && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Pinned Unsloth + Gemma 4 stack (rebuilt explicitly via Cloud Build, never on A100 runtime).
# unsloth==2026.12.16 resolves compatible unsloth_zoo, transformers, peft, trl, and bitsandbytes.
RUN pip uninstall -y torchaudio || true && \
    pip install --upgrade pip && \
    pip install --extra-index-url https://download.pytorch.org/whl/cu126 \
    "torch==2.14.1+cu126" \
    "torchvision" \
    "unsloth==2026.12.16" \
    "google-cloud-storage>=3.0.0" \
    "hf_transfer>=0.1.9" && \
    pip freeze > /app/pip-freeze.txt

COPY tools/phase3_sft /app/tools/phase3_sft
ENTRYPOINT ["python", "-m", "tools.phase3_sft.train_sft"]
