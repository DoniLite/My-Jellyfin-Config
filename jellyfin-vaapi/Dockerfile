FROM jellyfin/jellyfin:latest

RUN apt-get update && apt-get install -y --no-install-recommends \
        mesa-va-drivers \
        mesa-opencl-icd \
        clinfo \
    && rm -rf /var/lib/apt/lists/*