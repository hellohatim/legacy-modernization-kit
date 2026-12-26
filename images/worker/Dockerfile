# Base worker: lmk entrypoint, git, and headless agent CLIs when they are installed at build time.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git bash curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/lmk
COPY pyproject.toml README.md ./
COPY lmk ./lmk
RUN pip install --no-cache-dir .
ENV LMK_HEADLESS=1
# Runtimes authenticate with API keys or tokens from the secret store, not an interactive laptop login.
# COPILOT_GITHUB_TOKEN, OPENAI_API_KEY and ANTHROPIC_API_KEY are injected by the Job from lmk-runtime.
CMD ["python", "-m", "lmk.worker", "--help"]
