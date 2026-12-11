# Don't Remove Credit @vlcbox
# Subscribe YouTube Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

import asyncio
import html
import logging
import mimetypes
import re
import secrets
import urllib.parse
from aiohttp import client_exceptions, web
from aiohttp.http_exceptions import BadStatusLine
from info import *
from VLCBox import StartTime, __version__
from VLCBox.bot import multi_clients, work_loads, VLCBoxBot
from VLCBox.server.exceptions import FIleNotFound, InvalidHash
from VLCBox.util.custom_dl import ByteStreamer
from VLCBox.util.render_template import render_page

routes = web.RouteTableDef()

EXTRA_MIME_TYPES = {
    ".mkv": "video/x-matroska",
    ".m4v": "video/mp4",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".avi": "video/x-msvideo",
    ".ts": "video/mp2t",
    ".3gp": "video/3gpp",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
}


class RangeNotSatisfiableError(Exception):
    """Raised when an HTTP Range header cannot be satisfied for the target file."""


def _extract_id_and_hash(request: web.Request) -> tuple[int, str]:
    """Parse message ID and 6-character security hash from /watch/ or direct stream URLs."""
    path = request.match_info["path"]
    compact_match = re.search(r"^([a-zA-Z0-9_-]{6})(\d+)$", path)
    if compact_match:
        return int(compact_match.group(2)), compact_match.group(1)

    path_match = re.search(r"^(\d+)(?:/\S+)?$", path)
    if not path_match:
        raise FIleNotFound

    file_id = int(path_match.group(1))
    secure_hash = request.rel_url.query.get("hash")
    if not secure_hash:
        raise InvalidHash
    return file_id, secure_hash


def _parse_range_header(range_header: str, file_size: int) -> tuple[int, int, bool]:
    """
    Parse an HTTP Range header into (from_bytes, until_bytes, is_partial).
    Follows RFC 9110 byte-range semantics including suffix ranges (bytes=-N).
    """
    if not range_header:
        if file_size <= 0:
            return 0, -1, False
        return 0, file_size - 1, False

    raw_range = range_header.strip()
    if not raw_range.lower().startswith("bytes="):
        if file_size <= 0:
            return 0, -1, False
        return 0, file_size - 1, False

    if file_size <= 0:
        raise RangeNotSatisfiableError

    spec = raw_range[6:].strip()
    if not spec or "," in spec:
        raise RangeNotSatisfiableError

    if "-" not in spec:
        raise RangeNotSatisfiableError

    start_str, end_str = spec.split("-", 1)
    start_str = start_str.strip()
    end_str = end_str.strip()

    if not start_str and not end_str:
        raise RangeNotSatisfiableError

    if not start_str:
        # Suffix byte range: bytes=-N (final N bytes)
        if not end_str.isdigit():
            raise RangeNotSatisfiableError
        suffix_length = int(end_str)
        if suffix_length <= 0:
            raise RangeNotSatisfiableError
        from_bytes = max(0, file_size - suffix_length)
        until_bytes = file_size - 1
        return from_bytes, until_bytes, True

    if not start_str.isdigit():
        raise RangeNotSatisfiableError
    from_bytes = int(start_str)

    if end_str:
        if not end_str.isdigit():
            raise RangeNotSatisfiableError
        until_bytes = int(end_str)
    else:
        until_bytes = file_size - 1

    if from_bytes < 0 or from_bytes >= file_size or until_bytes < from_bytes:
        raise RangeNotSatisfiableError

    until_bytes = min(until_bytes, file_size - 1)
    return from_bytes, until_bytes, True


def _resolve_mime_and_name(file_id) -> tuple[str, str]:
    """Determine a reliable MIME type and safe filename for the media item."""
    mime_type = getattr(file_id, "mime_type", "") or ""
    file_name = getattr(file_id, "file_name", "") or ""

    if file_name:
        ext = ""
        if "." in file_name:
            ext = "." + file_name.rsplit(".", 1)[-1].lower()
        if not mime_type or mime_type == "application/octet-stream":
            mime_type = (
                EXTRA_MIME_TYPES.get(ext)
                or mimetypes.guess_type(file_name)[0]
                or mime_type
                or "application/octet-stream"
            )
    else:
        ext = ""
        if mime_type and "/" in mime_type:
            subtype = mime_type.split("/", 1)[1].split(";")[0].strip()
            ext = f".{subtype}" if subtype else ".bin"
        else:
            mime_type = "application/octet-stream"
            ext = ".bin"
        file_name = f"{secrets.token_hex(2)}{ext}"

    return mime_type, file_name


def _build_content_disposition(disposition: str, file_name: str) -> str:
    """Build an RFC 6266 compliant Content-Disposition header safe for Unicode filenames."""
    clean_name = file_name.replace("\r", "").replace("\n", "").replace('"', "'")
    ascii_fallback = clean_name.encode("ascii", "ignore").decode("ascii").strip() or "media_file"
    utf8_encoded = urllib.parse.quote(clean_name, safe="")
    return f"{disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{utf8_encoded}"


def _render_error_page(status: int, title: str, message: str) -> web.Response:
    """Render a branded dark error page for /watch/ routes when a link is invalid or unavailable."""
    safe_title = html.escape(title)
    safe_message = html.escape(message)
    body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta name="color-scheme" content="dark">
  <title>{safe_title} | VLCBox</title>
  <style>
    :root {{ color-scheme: dark; }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      min-height: 100dvh;
      display: grid;
      place-items: center;
      padding: 24px;
      background: radial-gradient(circle at 50% 0%, rgba(124, 92, 252, 0.14), transparent 55%), #08090D;
      color: #FFFFFF;
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}
    .card {{
      width: 100%;
      max-width: 460px;
      background: #111318;
      border: 1px solid rgba(255, 255, 255, 0.08);
      border-radius: 20px;
      padding: 32px;
      text-align: center;
      box-shadow: 0 24px 60px rgba(0, 0, 0, 0.55);
    }}
    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 6px 12px;
      border-radius: 999px;
      background: rgba(239, 68, 68, 0.12);
      border: 1px solid rgba(239, 68, 68, 0.3);
      color: #FCA5A5;
      font-size: 12px;
      font-weight: 600;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      margin-bottom: 18px;
    }}
    h1 {{ font-size: 22px; font-weight: 700; margin-bottom: 10px; }}
    p {{ color: #A1A1AA; font-size: 14px; line-height: 1.6; margin-bottom: 24px; }}
    .actions {{ display: flex; gap: 12px; justify-content: center; flex-wrap: wrap; }}
    .btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      min-height: 42px;
      padding: 0 18px;
      border-radius: 12px;
      font-size: 14px;
      font-weight: 600;
      text-decoration: none;
      cursor: pointer;
      border: 1px solid rgba(255, 255, 255, 0.1);
      color: #FFFFFF;
      background: rgba(255, 255, 255, 0.05);
    }}
    .btn-primary {{
      background: #7C5CFC;
      border-color: #7C5CFC;
    }}
  </style>
</head>
<body>
  <main class="card">
    <div class="badge">Error {status}</div>
    <h1>{safe_title}</h1>
    <p>{safe_message}</p>
    <div class="actions">
      <button type="button" class="btn btn-primary" onclick="window.location.reload()">Retry</button>
      <a href="https://t.me/vlcbox" class="btn">VLCBox Channel</a>
    </div>
  </main>
</body>
</html>"""
    return web.Response(status=status, text=body, content_type="text/html")


@routes.get("/", allow_head=True)
async def root_route_handler(request):
    return web.json_response("VLCBoxFilterBot")


@routes.get(r"/watch/{path:\S+}", allow_head=True)
async def watch_handler(request: web.Request):
    try:
        id, secure_hash = _extract_id_and_hash(request)
        return web.Response(text=await render_page(id, secure_hash), content_type="text/html")
    except InvalidHash:
        return _render_error_page(
            403,
            "Invalid or Expired Link",
            "This streaming link could not be verified. Please request a fresh link from the bot.",
        )
    except FIleNotFound:
        return _render_error_page(
            404,
            "Video Unavailable",
            "The requested media file was not found or is no longer available on the server.",
        )
    except (
        BadStatusLine,
        ConnectionResetError,
        ConnectionAbortedError,
        BrokenPipeError,
        client_exceptions.ClientConnectionResetError,
        asyncio.CancelledError,
    ):
        return web.Response(status=499)
    except Exception as e:
        logging.critical(e.with_traceback(None))
        return _render_error_page(
            500,
            "Playback Service Error",
            "We encountered a temporary error loading this stream. Please try again shortly.",
        )


@routes.get(r"/{path:\S+}", allow_head=True)
async def stream_handler(request: web.Request):
    try:
        id, secure_hash = _extract_id_and_hash(request)
        return await media_streamer(request, id, secure_hash)
    except InvalidHash as e:
        raise web.HTTPForbidden(text=e.message)
    except FIleNotFound as e:
        raise web.HTTPNotFound(text=e.message)
    except (
        BadStatusLine,
        ConnectionResetError,
        ConnectionAbortedError,
        BrokenPipeError,
        client_exceptions.ClientConnectionResetError,
        asyncio.CancelledError,
    ):
        return web.Response(status=499)
    except Exception as e:
        logging.critical(e.with_traceback(None))
        raise web.HTTPInternalServerError(text=str(e))


class_cache = {}


async def media_streamer(request: web.Request, id: int, secure_hash: str):
    range_header = request.headers.get("Range", "")

    index = min(work_loads, key=work_loads.get)
    faster_client = multi_clients[index]

    if MULTI_CLIENT:
        logging.info(f"Client {index} is now serving {request.remote}")

    if faster_client in class_cache:
        tg_connect = class_cache[faster_client]
        logging.debug(f"Using cached ByteStreamer object for client {index}")
    else:
        logging.debug(f"Creating new ByteStreamer object for client {index}")
        tg_connect = ByteStreamer(faster_client)
        class_cache[faster_client] = tg_connect

    logging.debug("before calling get_file_properties")
    file_id = await tg_connect.get_file_properties(id)
    logging.debug("after calling get_file_properties")

    if file_id.unique_id[:6] != secure_hash:
        logging.debug(f"Invalid hash for message with ID {id}")
        raise InvalidHash

    file_size = getattr(file_id, "file_size", 0) or 0

    try:
        from_bytes, until_bytes, is_partial = _parse_range_header(range_header, file_size)
    except RangeNotSatisfiableError:
        return web.Response(
            status=416,
            text="416: Range Not Satisfiable",
            headers={
                "Content-Range": f"bytes */{file_size}",
                "Accept-Ranges": "bytes",
            },
        )

    mime_type, file_name = _resolve_mime_and_name(file_id)

    dl_param = (request.rel_url.query.get("dl") or request.rel_url.query.get("download") or "").lower()
    inline_param = (request.rel_url.query.get("inline") or request.rel_url.query.get("stream") or "").lower()
    fetch_dest = request.headers.get("Sec-Fetch-Dest", "").lower()

    if dl_param in ("1", "true", "yes"):
        disposition = "attachment"
    elif inline_param in ("1", "true", "yes") or fetch_dest in ("video", "audio"):
        disposition = "inline"
    else:
        disposition = "attachment"

    req_length = (until_bytes - from_bytes + 1) if file_size > 0 else 0
    headers = {
        "Content-Type": mime_type,
        "Content-Length": str(req_length),
        "Content-Disposition": _build_content_disposition(disposition, file_name),
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, no-transform",
        "X-Content-Type-Options": "nosniff",
    }
    if is_partial:
        headers["Content-Range"] = f"bytes {from_bytes}-{until_bytes}/{file_size}"

    status_code = 206 if is_partial else 200

    if request.method == "HEAD" or file_size <= 0:
        return web.Response(status=status_code, headers=headers)

    chunk_size = 1024 * 1024
    start_chunk = from_bytes // chunk_size
    end_chunk = until_bytes // chunk_size
    offset = start_chunk * chunk_size
    first_part_cut = from_bytes - offset
    last_part_cut = (until_bytes % chunk_size) + 1
    part_count = end_chunk - start_chunk + 1

    body = tg_connect.yield_file(
        file_id, index, offset, first_part_cut, last_part_cut, part_count, chunk_size
    )

    return web.Response(
        status=status_code,
        body=body,
        headers=headers,
    )
