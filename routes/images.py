from __future__ import annotations

import os

from flask import Blueprint, request, jsonify, Response
import requests

from images import remove_bg_from_url

bp = Blueprint("images", __name__)


@bp.route("/api/image/proxy", methods=["GET"])
def image_proxy():
    """Fetch a supplier image server-side and stream it to the browser.
    Accepts ?url=<encoded_url>. Strips referrer headers to avoid hotlink blocks.
    """
    import urllib.parse as _urlparse
    raw = (request.args.get("url") or "").strip()
    if not raw:
        return Response("url param required", status=400)
    url = _urlparse.unquote(raw)
    if not url.startswith(("http://", "https://")):
        return Response("invalid url", status=400)

    # Only proxy actual image files — reject fonts, scripts, stylesheets, etc.
    _IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp", ".tiff", ".tif"}
    path_part = _urlparse.urlparse(url).path.lower().split("?")[0]
    ext = os.path.splitext(path_part)[1]
    if ext and ext not in _IMAGE_EXTS:
        return Response(f"not an image: {ext}", status=400)

    # Cache-bust referrer issues and impersonate a browser
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Referer": "",
    }
    try:
        resp = requests.get(url, headers=headers, timeout=(4, 12), stream=True)
        content_type = resp.headers.get("Content-Type", "image/jpeg")
        # Stream back in chunks so large images don't buffer fully in memory
        def generate():
            for chunk in resp.iter_content(chunk_size=8192):
                if chunk:
                    yield chunk
        return Response(
            generate(),
            status=resp.status_code,
            content_type=content_type,
            headers={
                "Cache-Control": "public, max-age=86400",
                "Access-Control-Allow-Origin": "*",
            },
        )
    except Exception as e:
        return Response(f"Proxy error: {e}", status=502)


@bp.route("/api/image/remove-bg", methods=["POST"])
def image_remove_bg():
    payload = request.get_json(silent=True) or {}
    image_url = (payload.get("imageUrl") or "").strip()
    if not image_url:
        return jsonify({"message": "imageUrl required"}), 400
    try:
        result = remove_bg_from_url(image_url)
        if not result:
            return jsonify({"error": "BG removal failed"}), 500
        return jsonify({"dataUri": result}), 200
    except Exception as e:
        print(f"[remove-bg] error: {e}", flush=True)
        return jsonify({"error": str(e)[:200]}), 500
