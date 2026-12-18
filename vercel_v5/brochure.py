"""Private raster previews from reviewed files only. No public PDF route."""
import asyncio
import hashlib
import threading
import time
from collections import OrderedDict
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.parse import urlsplit
from fastapi import HTTPException
from fastapi.responses import Response
from verified_catalog import REVIEWED

_cache = OrderedDict()
_lock = threading.Lock()
_downloads = threading.BoundedSemaphore(3)
_limit = 82 * 1024 * 1024


class SameHost(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        origin = urlsplit(req.full_url).netloc
        canonical = (origin, dest.netloc) == ("www.visionias.in", "visionias.in")
        if dest.scheme != "https" or (dest.netloc != origin and not canonical):
            raise ValueError("Unexpected redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(spec):
    url = spec["url"]
    if urlsplit(url).scheme != "https":
        raise ValueError("Untrusted protocol")
    with _lock:
        hit = _cache.get(spec["sha"])
        if hit and time.monotonic() - hit[0] < 900:
            _cache.move_to_end(spec["sha"])
            return hit[1]
    with _downloads:
        request = Request(url, headers={"Accept":"application/pdf","User-Agent":"Mozilla/5.0"})
        with build_opener(SameHost).open(request, timeout=20) as stream:
            data = stream.read(_limit + 1)
        if len(data)>_limit or b"%PDF-" not in data[:1024]:
            raise ValueError("Invalid PDF")
        if hashlib.sha256(data).hexdigest()!=spec["sha"]:
            raise ValueError("Source changed. Review required.")
    with _lock:
        _cache[spec["sha"]] = time.monotonic(), data
        while sum(len(pair[1]) for pair in _cache.values())>128*1024*1024:
            _cache.popitem(last=False)
    return data


def render(spec, number, uid):
    import pymupdf
    data = fetch(spec)
    with _lock, pymupdf.open(stream=data, filetype="pdf") as doc:
        if not 1 <= number <= min(len(doc), spec["pages"]):
            raise HTTPException(404)
        page = doc[number-1]
        scale = min(3, 1600/max(page.rect.width,page.rect.height))
        mark = hashlib.sha256(f"{uid}/{spec['sha']}".encode()).hexdigest()[:10]
        page.insert_text((16,16), f"Private preview / {mark}", fontsize=8, fill_opacity=.48)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale,scale), colorspace=pymupdf.csRGB)
        return pix.tobytes("jpeg", jpg_quality=87)


async def preview(code, number, uid, variant=0):
    docs = REVIEWED.get(code, {}).get("documents", [])
    if not 0 <= variant < len(docs) or not 1 <= number <= docs[variant]["pages"]:
        raise HTTPException(404)
    spec = docs[variant]
    try:
        data = await asyncio.wait_for(asyncio.to_thread(render,spec,number,uid), 32)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, "Brochure temporarily unavailable") from None
    return Response(data, media_type="image/jpeg", headers={
        "Cache-Control":"private, no-store", "X-Page-Count":str(spec["pages"]),
        "X-Content-Type-Options":"nosniff","Content-Disposition":"inline"})
