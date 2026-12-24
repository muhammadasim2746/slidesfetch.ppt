"""SlidesFetch core: SlideShare public deck -> slide images -> PDF/PPTX/ZIP.

How it works:
1. Fetch the public presentation page HTML.
2. SlideShare embeds slide thumbnails from image.slidesharecdn.com with a
   predictable pattern: /<deck>/<quality>/<Title>-<slide>-<width>.jpg
3. Rebuild the high-resolution URL for every slide number, download the
   images, and assemble PDF / PPTX / ZIP from them.
Only public decks work. Private/login-only decks expose no slide images.
"""
import io
import re
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import requests
from PIL import Image

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
IMG_RE = re.compile(
    r"https://image\.slidesharecdn\.com/([^/\"'\\ ]+)/(\d+)/([^/\"'\\ ]+?)-(\d+)-(\d+)\.jpg")
TITLE_RE = re.compile(r'<meta property="og:title" content="([^"]+)"')
AUTHOR_RE = re.compile(r'"author"\s*:\s*"([^"]+)"')


class DeckError(Exception):
    pass


def fetch_deck(url):
    """Return dict: title, author, slide_count, image_urls (HD), thumb_urls."""
    if "slideshare.net" not in url:
        raise DeckError("Not a SlideShare presentation link.")
    url = url.replace("m.slideshare.net", "www.slideshare.net").strip()
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=25)
    except requests.RequestException:
        raise DeckError("Could not reach SlideShare. Try again in a few minutes.")
    if r.status_code == 404:
        raise DeckError("Presentation was not found. Check the link.")
    if r.status_code != 200:
        raise DeckError("SlideShare did not return the presentation page.")
    html = r.text

    matches = IMG_RE.findall(html)
    if not matches:
        raise DeckError(
            "Could not find any slides. The presentation may be private "
            "or login-only — those cannot be downloaded.")

    # The deck's own images share one folder; pick the most common one.
    from collections import Counter
    folder = Counter(m[0] for m in matches).most_common(1)[0][0]
    own = [m for m in matches if m[0] == folder]
    title_slug = Counter(m[2] for m in own).most_common(1)[0][0]
    slide_numbers = sorted({int(m[3]) for m in own})
    count = max(slide_numbers)

    def img_url(n, width):
        quality = 75 if width >= 1024 else 85
        return (f"https://image.slidesharecdn.com/{folder}/{quality}/"
                f"{title_slug}-{n}-{width}.jpg")

    title_m = TITLE_RE.search(html)
    author_m = AUTHOR_RE.search(html)
    return {
        "title": title_m.group(1) if title_m else title_slug.replace("-", " "),
        "author": author_m.group(1) if author_m else "",
        "slide_count": count,
        "hd_urls": [img_url(n, 2048) for n in range(1, count + 1)],
        "sd_urls": [img_url(n, 1024) for n in range(1, count + 1)],
        "thumb_urls": [img_url(n, 320) for n in range(1, count + 1)],
    }


def download_images(urls, fallback_urls=None):
    """Download images in parallel; fall back per-slide if HD missing."""
    def one(pair):
        i, u = pair
        for candidate in (u, (fallback_urls or [None] * len(urls))[i]):
            if not candidate:
                continue
            try:
                r = requests.get(candidate, headers={"User-Agent": UA},
                                 timeout=30)
                if r.status_code == 200 and len(r.content) > 2000:
                    return i, r.content
            except requests.RequestException:
                pass
        return i, None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = dict(pool.map(one, enumerate(urls)))
    images = [results[i] for i in range(len(urls))]
    if any(img is None for img in images):
        missing = [i + 1 for i, img in enumerate(images) if img is None]
        raise DeckError(f"Could not download slide(s): {missing}. Try again.")
    return images


def build_pdf(images):
    pil = [Image.open(io.BytesIO(b)).convert("RGB") for b in images]
    buf = io.BytesIO()
    pil[0].save(buf, "PDF", save_all=True, append_images=pil[1:],
                resolution=150.0)
    return buf.getvalue()


def _to_jpeg(b):
    """SlideShare CDN serves WEBP bytes under .jpg names; normalize."""
    img = Image.open(io.BytesIO(b)).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def build_pptx(images):
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]
    for b in images:
        slide = prs.slides.add_slide(blank)
        slide.shapes.add_picture(io.BytesIO(_to_jpeg(b)), 0, 0,
                                 width=prs.slide_width,
                                 height=prs.slide_height)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def build_zip(images):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for i, b in enumerate(images, 1):
            z.writestr(f"slide-{i:03d}.jpg", _to_jpeg(b))
    return buf.getvalue()


def build_docx(images):
    """Word document with one slide image per page."""
    from docx import Document
    from docx.shared import Inches
    doc = Document()
    for section in doc.sections:
        section.page_width = Inches(11.69)   # A4 landscape-ish
        section.page_height = Inches(8.27)
        section.left_margin = section.right_margin = Inches(0.3)
        section.top_margin = section.bottom_margin = Inches(0.3)
    for i, b in enumerate(images):
        doc.add_picture(io.BytesIO(_to_jpeg(b)), width=Inches(11.0))
        if i < len(images) - 1:
            doc.add_page_break()
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def build_ppsx(images):
    """PowerPoint slideshow: same package as PPTX, opens in show mode."""
    return build_pptx(images)


# One LibreOffice conversion at a time: measured 22 Dec 2026, a 60-slide
# PPT conversion peaks at ~368 MB (plus ~55 MB for the app), so two at
# once would exceed Render free's 512 MB and crash the service.
_CONVERT_LOCK = threading.Lock()


def _libreoffice_convert(data, from_ext, to_ext):
    """Convert via LibreOffice headless (must be installed on server)."""
    import os
    import subprocess
    import tempfile
    with _CONVERT_LOCK, tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, f"slides.{from_ext}")
        with open(src, "wb") as f:
            f.write(data)
        try:
            subprocess.run(
                ["soffice", "--headless", "--convert-to", to_ext,
                 "--outdir", tmp, src],
                check=True, timeout=180, capture_output=True)
        except (subprocess.SubprocessError, FileNotFoundError):
            raise DeckError(
                f"{to_ext.upper()} conversion failed. "
                "LibreOffice must be installed on the server.")
        out = os.path.join(tmp, f"slides.{to_ext}")
        with open(out, "rb") as f:
            return f.read()


def build_ppt(images):
    """Real legacy .ppt (binary) via LibreOffice conversion from PPTX."""
    return _libreoffice_convert(build_pptx(images), "pptx", "ppt")


BUILDERS = {"pdf": build_pdf, "pptx": build_pptx, "ppt": build_ppt,
            "ppsx": build_ppsx, "docx": build_docx, "zip": build_zip}
