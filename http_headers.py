"""HTTP header helpers shared by route modules."""
from typing import Optional
from urllib.parse import quote


def content_disposition_attachment(filename: Optional[str]) -> str:
    """Build a Content-Disposition attachment header safe for Starlette."""
    original = filename or "download"
    ascii_name = "".join(
        char if 32 <= ord(char) < 127 and char not in {'"', "\\", "/", "\r", "\n"} else "_"
        for char in original
    ).strip() or "download"
    utf8_name = quote(original, safe="")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{utf8_name}'
