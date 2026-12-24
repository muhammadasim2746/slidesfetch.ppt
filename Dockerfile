FROM python:3.12-slim

# LibreOffice is only for the real legacy .ppt conversion.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libreoffice-impress \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py downloader.py ./

# Templates folder GitHub upload mein reh gaya tha, is liye woh COPY
# build fail karta tha. Ye service sirf PPT API hai, main website Hostinger
# par hai, to choti placeholder templates Dockerfile mein hi bana do.
RUN mkdir -p templates \
 && for f in index formats about contact privacy dmca; do \
      printf '<!doctype html><title>SlideShare Downloader</title><p>SlideShare Downloader PPT service. Main website: <a href="https://slidesfetch.com">slidesfetch.com</a></p>' > "templates/$f.html"; \
    done

# Railway/Render $PORT dete hain. One worker keeps memory low.
CMD ["sh", "-c", "gunicorn -w 1 --threads 4 --timeout 180 -b 0.0.0.0:${PORT:-8000} app:app"]
