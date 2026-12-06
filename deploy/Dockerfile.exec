# Execution image: reuse the runner image that already carries the toolchain
# (LLVM/MLIR, Verilator, RISC-V gcc) and only add the monitor backend + SPA.
FROM auto-perf-v2:latest

ARG HTTP_PROXY
ARG HTTPS_PROXY
ARG http_proxy
ARG https_proxy

USER ubuntu
RUN /home/ubuntu/.venv/bin/pip install --no-cache-dir --timeout 120 --retries 5 \
    fastapi "uvicorn[standard]" python-multipart

USER root
COPY --chown=ubuntu:ubuntu monitor /app/monitor
COPY --chown=ubuntu:ubuntu frontend/dist /app/frontend/dist
USER ubuntu

WORKDIR /app
ENV PYTHONPATH=/app
ENV MONITOR_FRONTEND_DIST=/app/frontend/dist
EXPOSE 8000
ENTRYPOINT []
CMD ["/home/ubuntu/.venv/bin/python", "-m", "uvicorn", "monitor.app:app", "--host", "0.0.0.0", "--port", "8000"]
