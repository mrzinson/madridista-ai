# Madridista AI - Production Dockerfile (Render & Cloud Ready)
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install system dependencies + DejaVu fonts for Pillow quote cards & watermarks
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# Install python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source
COPY . .

# Create runtime directories
RUN mkdir -p /app/data /app/data/media

EXPOSE 8080

# Default entrypoint starts Telegram bot, APScheduler, and FastAPI Mini App Dashboard
CMD ["python", "-m", "app.main"]
