# Per-stack worker: Node toolchain for the react-nestjs-mongo profile on top of the base worker.
FROM lmk-worker:local
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/lmk
