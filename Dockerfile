FROM python:3.12-slim

# LibreOffice is only for the real legacy .ppt conversion.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libreoffice-impress \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py downloader.py ./
COPY templates ./templates

# Render sets $PORT. One worker keeps memory low on the 512 MB free plan.
CMD ["sh", "-c", "gunicorn -w 1 --threads 4 --timeout 180 -b 0.0.0.0:${PORT:-8000} app:app"]
