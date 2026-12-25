"""SlidesFetch PPT service (Render): legacy PPT for slidesfetch.com.
Main site Hostinger par fast rehti hai; sirf PPT yahan banta hai.

Run locally:  pip install -r requirements.txt && python app.py
Production:   gunicorn -w 2 -b 0.0.0.0:8000 app:app   (behind nginx/HTTPS)
"""
import re
import threading
import time
from collections import defaultdict

from flask import Flask, jsonify, render_template, request, send_file
import io

import downloader

app = Flask(__name__)

# Sirf apni website ko browser se call karne do.
ALLOWED_ORIGINS = {"https://slidesfetch.com", "https://www.slidesfetch.com"}
# PPT conversion bhaari hai: ek waqt mein sirf ek (512 MB free plan).
_ppt_lock = threading.Lock()


@app.after_request
def add_cors(resp):
    origin = request.headers.get("Origin", "")
    if origin in ALLOWED_ORIGINS:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Vary"] = "Origin"
    return resp


@app.route("/healthz")
def healthz():
    return jsonify(ok=True, service="slidesfetch-ppt")

# Simple per-IP rate limit: 20 requests / 10 minutes.
_hits = defaultdict(list)


def rate_limited(ip):
    now = time.time()
    _hits[ip] = [t for t in _hits[ip] if now - t < 600]
    if len(_hits[ip]) >= 20:
        return True
    _hits[ip].append(now)
    return False


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/slideshare-download-formats")
def formats():
    return render_template("formats.html")


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/contact")
def contact():
    return render_template("contact.html")


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


@app.route("/dmca")
def dmca():
    return render_template("dmca.html")


@app.route("/robots.txt")
def robots():
    body = ("User-agent: *\nAllow: /\nDisallow: /api/\n"
            "Sitemap: https://slidesfetch.com/sitemap.xml\n")
    return body, 200, {"Content-Type": "text/plain"}


@app.route("/sitemap.xml")
def sitemap():
    urls = ["/", "/slideshare-download-formats", "/about", "/contact",
            "/privacy", "/dmca"]
    items = "".join(
        f"<url><loc>https://slidesfetch.com{u}</loc></url>" for u in urls)
    body = ('<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"{items}</urlset>")
    return body, 200, {"Content-Type": "application/xml"}


def parse_selected(raw, slide_count=None):
    """Optional specific-slides selection: 1-based CSV e.g. '1,3,5'.
    Returns sorted unique 0-based indices, or None for all slides.
    Raises ValueError on anything invalid."""
    if raw is None or str(raw).strip() == "":
        return None
    raw = str(raw).strip()
    if len(raw) > 1200 or not re.fullmatch(r"\d+(,\d+)*", raw):
        raise ValueError("Invalid slide selection.")
    limit = slide_count if slide_count is not None else 200
    picked = sorted({int(x) - 1 for x in raw.split(",")})
    if not picked or picked[0] < 0 or picked[-1] >= limit:
        raise ValueError("Invalid slide selection.")
    return picked


@app.route("/api/fetch", methods=["POST"])
def fetch():
    """Deck metadata for slidesfetch.com (Hostinger IP blocked by
    SlideShare live 25 Dec 2026, so the site falls back to fetching
    the deck through this service). Returns title/author/count and
    hd/mid/sd/thumb image URL lists; the site builds files itself."""
    if rate_limited(request.remote_addr):
        return jsonify(error="Too many requests. Wait a few minutes."), 429
    url = (request.get_json(silent=True) or {}).get("url", "")
    try:
        deck = downloader.fetch_deck(url)
    except downloader.DeckError as e:
        return jsonify(error=str(e)), 400
    return jsonify(title=deck["title"], author=deck["author"],
                   slide_count=deck["slide_count"],
                   hd_urls=deck["hd_urls"], mid_urls=deck["mid_urls"],
                   sd_urls=deck["sd_urls"],
                   thumb_urls=deck["thumb_urls"])


@app.route("/api/preview", methods=["POST"])
def preview():
    if rate_limited(request.remote_addr):
        return jsonify(error="Too many requests. Wait a few minutes."), 429
    url = (request.get_json(silent=True) or {}).get("url", "")
    try:
        deck = downloader.fetch_deck(url)
    except downloader.DeckError as e:
        return jsonify(error=str(e)), 400
    return jsonify(title=deck["title"], author=deck["author"],
                   slide_count=deck["slide_count"],
                   thumbnail=deck["thumb_urls"][0],
                   thumbnails=deck["thumb_urls"])


@app.route("/api/download")
def download():
    if rate_limited(request.remote_addr):
        return jsonify(error="Too many requests. Wait a few minutes."), 429
    url = request.args.get("url", "")
    fmt = request.args.get("format", "pdf").lower()
    quality = request.args.get("quality", "hd").lower()
    if fmt not in downloader.BUILDERS:
        return jsonify(error="Unknown format."), 400
    try:
        selected = parse_selected(request.args.get("slides"))
    except ValueError:
        return jsonify(error="Invalid slide selection. Tick the slides "
                             "you want and try again."), 400
    if fmt == "ppt" and not _ppt_lock.acquire(blocking=False):
        return jsonify(error="PPT converter is busy with another file. "
                             "Wait a minute and try again."), 429
    try:
        deck = downloader.fetch_deck(url)
        if selected is not None and selected[-1] >= deck["slide_count"]:
            raise downloader.DeckError(
                "Invalid slide selection. Tick the slides you want "
                "and try again.")
        urls = deck["hd_urls"] if quality == "hd" else deck["sd_urls"]
        fallback = deck["mid_urls"] if quality == "hd" else deck["sd_urls"]
        if selected is not None:
            urls = [urls[i] for i in selected]
            fallback = [fallback[i] for i in selected]
        images = downloader.download_images(urls, fallback)
        data = downloader.BUILDERS[fmt](images)
    except downloader.DeckError as e:
        return jsonify(error=str(e)), 400
    finally:
        if fmt == "ppt" and _ppt_lock.locked():
            _ppt_lock.release()
    safe = re.sub(r"[^A-Za-z0-9 _-]", "", deck["title"]).strip() or "slides"
    mimes = {"pdf": "application/pdf",
             "pptx": "application/vnd.openxmlformats-officedocument."
                     "presentationml.presentation",
             "ppsx": "application/vnd.openxmlformats-officedocument."
                     "presentationml.slideshow",
             "ppt": "application/vnd.ms-powerpoint",
             "docx": "application/vnd.openxmlformats-officedocument."
                     "wordprocessingml.document",
             "zip": "application/zip"}
    return send_file(io.BytesIO(data), mimetype=mimes[fmt],
                     as_attachment=True,
                     download_name=f"{safe}.{fmt}")



@app.route("/api/ppt-from-urls", methods=["POST"])
def ppt_from_urls():
    """PPT from slide image URLs sent by slidesfetch.com.

    SlideShare blocks this service's IP for the presentation page
    (live 25 Dec 2026), so the website fetches the deck itself
    (Google Translate route) and sends only CDN image URLs here.
    Only image.slidesharecdn.com URLs are accepted."""
    if rate_limited(request.remote_addr):
        return jsonify(error="Too many requests. Wait a few minutes."), 429
    data = request.get_json(silent=True) or {}
    urls = data.get("urls") or []
    fallback = data.get("fallback") or []
    title = str(data.get("title") or "slides")
    def ok(u):
        return (isinstance(u, str)
                and re.fullmatch(r"https://image\.slidesharecdn\.com/[^\s\"']+", u)
                is not None)
    if (not isinstance(urls, list) or not 1 <= len(urls) <= 200
            or not all(ok(u) for u in urls)):
        return jsonify(error="Invalid slide list."), 400
    if (not isinstance(fallback, list) or len(fallback) != len(urls)
            or not all(ok(u) for u in fallback)):
        fallback = urls
    if not _ppt_lock.acquire(blocking=False):
        return jsonify(error="PPT converter is busy with another file. "
                             "Wait a minute and try again."), 429
    try:
        images = downloader.download_images(urls, fallback)
        ppt = downloader.build_ppt(images)
    except downloader.DeckError as e:
        return jsonify(error=str(e)), 400
    finally:
        if _ppt_lock.locked():
            _ppt_lock.release()
    safe = re.sub(r"[^A-Za-z0-9 _-]", "", title).strip() or "slides"
    return send_file(io.BytesIO(ppt),
                     mimetype="application/vnd.ms-powerpoint",
                     as_attachment=True, download_name=f"{safe}.ppt")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
