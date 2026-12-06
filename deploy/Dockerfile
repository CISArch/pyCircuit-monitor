# 前端构建：产出 frontend/dist 静态资源
FROM node:24-alpine AS frontend
WORKDIR /app/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/index.html frontend/tsconfig.json frontend/tsconfig.app.json frontend/tsconfig.node.json ./
COPY frontend/vite.config.ts ./
COPY frontend/src ./src
COPY frontend/public ./public
RUN npm run build

# 运行时：Python API + 静态前端（P0 轻量镜像，执行工具链镜像后续单独构建）
FROM python:3.11-slim
WORKDIR /app

COPY pyproject.toml ./
COPY monitor ./monitor
RUN pip install --no-cache-dir --timeout 120 --retries 5 fastapi uvicorn pyyaml

COPY --from=frontend /app/frontend/dist ./frontend/dist

ENV MONITOR_FRONTEND_DIST=/app/frontend/dist
EXPOSE 8000
CMD ["uvicorn", "monitor.app:app", "--host", "0.0.0.0", "--port", "8000"]
