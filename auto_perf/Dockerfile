FROM ubuntu:26.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        git \
        python3 \
        python3-venv \
        python3-pip \
        build-essential \
        cmake \
        ninja-build \
        ccache \
        clang \
        verilator \
        yosys \
        jq \
        llvm-19-dev \
        libmlir-19-dev \
        mlir-19-tools \
        libzstd-dev \
        libedit-dev \
        libcurl4-openssl-dev \
    && rm -rf /var/lib/apt/lists/*

# Vivado 2026.2 batch runtime: X11 libs + a generated en_US.UTF-8 locale
# (the launcher hardcodes LC_ALL=en_US.UTF-8 and aborts without it).
RUN apt-get update && apt-get install -y --no-install-recommends \
        locales \
        libx11-6 \
        libxext6 \
        libxrender1 \
        libxtst6 \
        libxi6 \
        libfontconfig1 \
        libcairo2 \
        libpixman-1-0 \
        libfreetype6 \
        libpng16-16 \
        libsm6 \
        libice6 \
        libglib2.0-0 \
        libncurses6 \
        libtinfo6 \
        procps \
    && locale-gen en_US.UTF-8 \
    && rm -rf /var/lib/apt/lists/*

# Use the image-builtin `ubuntu` user (uid 1000, matches typical host uid)
# so bind-mounted repo files and the .env (0600, host uid) stay readable.
RUN mkdir -p /home/ubuntu/.local/state/auto-perf \
                /home/ubuntu/.cache/auto-perf

USER ubuntu
WORKDIR /app/auto_perf

COPY --chown=ubuntu:ubuntu pyproject.toml uv.lock ./
COPY --chown=ubuntu:ubuntu src ./src

RUN python3 -m venv /home/ubuntu/.venv \
    && /home/ubuntu/.venv/bin/pip install --no-cache-dir \
        --index-url https://pypi.tuna.tsinghua.edu.cn/simple \
        --timeout 60 --retries 5 -e .

ENV PATH="/home/ubuntu/.venv/bin:${PATH}" \
    LANG=en_US.UTF-8 \
    LC_ALL=en_US.UTF-8 \
    LLVM_DIR=/usr/lib/llvm-19/lib/cmake/llvm \
    MLIR_DIR=/usr/lib/llvm-19/lib/cmake/mlir \
    CMAKE_PREFIX_PATH=/usr/lib/llvm-19 \
    LD_LIBRARY_PATH=/usr/lib/llvm-19/lib \
    AUTO_PERF_CXX=clang++

ENTRYPOINT ["python", "main.py"]
