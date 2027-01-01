# Runs the whole app on your own computer: docker compose up
# (On AWS the same code runs as Lambda functions, see tools/build_lambda.sh.)

# Step 1: build the web pages
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Step 2: the Python app, which also serves those pages
FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ backend/
COPY data/ data/
COPY --from=web /web/dist frontend/dist
RUN useradd --no-create-home app && mkdir uploads && chown app uploads
USER app
ENV PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["sh", "-c", "python -m backend.app.migrate && exec uvicorn backend.app.main:app --host 0.0.0.0 --port 8000"]
