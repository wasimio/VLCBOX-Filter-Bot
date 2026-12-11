# Don't Remove Credit @vlcbox
# Subscribe YouTube Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

import logging
import mimetypes
import os
import urllib.parse
import jinja2
from info import *
from VLCBox.bot import VLCBoxBot
from VLCBox.server.exceptions import FIleNotFound, InvalidHash
from VLCBox.util.file_properties import get_file_ids
from VLCBox.util.human_readable import humanbytes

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


def _resolve_media_metadata(file_data, file_id: int) -> tuple[str, str, str]:
    """Return (safe_filename, resolved_mime_type, file_extension_badge)."""
    raw_name = getattr(file_data, "file_name", "") or ""
    mime_type = getattr(file_data, "mime_type", "") or ""

    ext = os.path.splitext(raw_name)[1].lower() if raw_name else ""
    if not mime_type or mime_type == "application/octet-stream":
        guessed = EXTRA_MIME_TYPES.get(ext) or (mimetypes.guess_type(raw_name)[0] if raw_name else None)
        if guessed:
            mime_type = guessed

    if not raw_name:
        subtype = mime_type.split("/", 1)[1].split(";")[0].strip() if "/" in mime_type else "bin"
        raw_name = f"VLCBox_{file_id}.{subtype}"
        ext = f".{subtype}"

    ext_badge = ext.lstrip(".").upper() if ext else ""
    return raw_name, (mime_type or "application/octet-stream"), ext_badge


async def render_page(id, secure_hash, src=None):
    file_data = await get_file_ids(VLCBoxBot, int(LOG_CHANNEL), int(id))
    if not file_data:
        raise FIleNotFound

    if not secure_hash or file_data.unique_id[:6] != secure_hash:
        logging.debug(f"link hash: {secure_hash} - {file_data.unique_id[:6]}")
        logging.debug(f"Invalid hash for message with - ID {id}")
        raise InvalidHash

    safe_raw_name, mime_type, file_ext = _resolve_media_metadata(file_data, int(id))
    encoded_name = urllib.parse.quote_plus(safe_raw_name)
    relative_path = f"/{id}/{encoded_name}?hash={secure_hash}"
    src = urllib.parse.urljoin(URL, relative_path.lstrip("/"))

    tag = mime_type.split("/")[0].strip() if "/" in mime_type else ""
    file_size = humanbytes(file_data.file_size) or "Unknown size"

    if tag in ["video", "audio"]:
        template_file = "VLCBox/template/req.html"
    else:
        template_file = "VLCBox/template/dl.html"

    with open(template_file, encoding="utf-8") as f:
        template = jinja2.Template(f.read(), autoescape=True)

    file_name = safe_raw_name.replace("_", " ")

    return template.render(
        file_name=file_name,
        raw_file_name=safe_raw_name,
        file_url=src,
        stream_path=relative_path,
        file_size=file_size,
        raw_file_size=getattr(file_data, "file_size", 0) or 0,
        file_unique_id=file_data.unique_id,
        mime_type=mime_type,
        media_tag=tag if tag in ("video", "audio") else "video",
        file_ext=file_ext,
    )
