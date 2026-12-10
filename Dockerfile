FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y imagemagick ffmpeg

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Hypercorn (not uvicorn) because Cloud Run's HTTP/1 ingress caps request
# bodies at 32MB, which rejects large video uploads at Google's edge with an
# HTML 413 before they reach the app. The service runs with --use-http2 (h2c),
# which lifts the cap, and hypercorn speaks h2c prior-knowledge; uvicorn is
# HTTP/1-only.
CMD ["sh", "-c", "hypercorn app_simple:app --bind 0.0.0.0:${PORT:-8000}"]