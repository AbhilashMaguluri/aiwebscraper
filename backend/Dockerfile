# Production Dockerfile for AI Website Knowledge Chatbot Backend
FROM python:3.11-slim

# Prevent Python from writing .pyc files and enable unbuffered output
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    ENV=production

WORKDIR /app

# Install system dependencies required for build & HTTP checks
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements and install Python packages
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Install Playwright Chromium binary and its Linux system dependencies
RUN playwright install --with-deps chromium

# Create data directory for SQLite metadata & FAISS vector store persistence
RUN mkdir -p /app/data

# Copy application source code
COPY app /app/app

EXPOSE 8000

# Run FastAPI backend with Uvicorn, binding dynamically to $PORT
CMD ["sh", "-c", "exec uvicorn app.main:app --host ${HOST:-0.0.0.0} --port ${PORT:-8000}"]
