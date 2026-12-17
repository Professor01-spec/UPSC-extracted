"""Render a private page from a reviewed PDF. No client-provided URL."""
import asyncio
import time
import threading
from collections import OrderedDict
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.parse import urlsplit
from fastapi import HTTPException
from fastapi.responses import Response
from verified_catalog import REVIEWED

_cache = OrderedDict()
_lock = threading.Lock()
_limit = 16 * 1024 * 1024


class SameHost(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if dest.scheme != "https" or dest.netloc != urlsplit(req.full_url).netloc:
            raise ValueError("Unexpected redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def render(url, number, uid):
    import pymupdf
    with _lock:
        stamp, data = _cache.get(url, (0, None))
        if not data or time.monotonic() - stamp > 600:
            with build_opener(SameHost).open(Request(url, headers={"Accept":"application/pdf"}), timeout=8) as stream:
                data = stream.read(_limit + 1)
            if len(data)>_limit or b"%PDF-" not in data[:1024]:
                raise ValueError("Invalid PDF")
            _cache[url] = time.monotonic(), data
            if len(_cache)>4:
                _cache.popitem(last=False)
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if not 1 <= number <= len(doc):
                raise HTTPException(404)
            page = doc[number-1]
            scale = min(2.2, 1450/max(page.rect.width,page.rect.height))
            page.insert_text((18, 18), f"Private preview / {uid}", fontsize=8, fill_opacity=.45)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale,scale), colorspace=pymupdf.csRGB)
            return pix.tobytes("jpeg", jpg_quality=87), len(doc)


async def preview(code, number, uid):
    url = REVIEWED.get(code, {}).get("pdf")
    if not url or number < 1:
        raise HTTPException(404)
    try:
        data, total = await asyncio.wait_for(asyncio.to_thread(render,url,number,uid), 15)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, "Brochure temporarily unavailable") from None
    return Response(data, media_type="image/jpeg",headers={
        "Cache-Control":"private, no-store", "X-Page-Count":str(total),
        "X-Content-Type-Options":"nosniff","Content-Disposition":"inline"})
