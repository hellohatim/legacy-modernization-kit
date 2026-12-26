# Control API, console and orchestrator share this image.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/lmk
COPY pyproject.toml README.md ./
COPY lmk ./lmk
RUN pip install --no-cache-dir ".[server]"
ENV LMK_HEADLESS=1
EXPOSE 8080
CMD ["python", "-m", "lmk.api", "--host", "0.0.0.0", "--port", "8080", "--workspace", "/workspace"]
