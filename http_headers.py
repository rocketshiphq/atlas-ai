"""HTTP header helpers shared by route modules."""
import gzip
from pathlib import Path
from typing import Optional

from starlette.datastructures import Headers
from starlette.responses import FileResponse, HTMLResponse, Response
from starlette.staticfiles import NotModifiedResponse, StaticFiles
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


# These are deployment-owned, public startup assets. Never compress arbitrary
# files, authenticated API data, or pages containing request/session values.
_PUBLIC_STARTUP_ASSETS = frozenset({
    "app.js", "create-forms.js", "data-loaders.js", "dynamic-ad-mode.js",
    "google-drive.js", "launch-history-ui.js", "launch-review.js",
    "preview-modal.js", "queue.js", "state.js", "styles.css", "tailwind.css",
    "ui-components.js", "upload-handler.js", "upload-history.js",
    "workspace-admin.js",
})


def _accepts_gzip(headers: Headers) -> bool:
    if "range" in headers or "if-range" in headers:
        return False
    qualities = {}
    for value in headers.getlist("accept-encoding"):
        for entry in value.split(","):
            coding, *parameters = entry.lower().split(";")
            coding = coding.strip()
            quality = 1.0
            for parameter in parameters:
                name, _, argument = parameter.strip().partition("=")
                if name.strip() == "q":
                    try:
                        quality = float(argument)
                    except ValueError:
                        quality = 0.0
                    if not 0 <= quality <= 1:
                        quality = 0.0
            qualities[coding] = min(qualities.get(coding, 1.0), quality)
    return qualities.get("gzip", qualities.get("*", 0)) > 0


def _gzip(content: bytes) -> bytes:
    # A fixed timestamp makes each encoded representation deterministic.
    return gzip.compress(content, compresslevel=5, mtime=0)


def public_shell_response(html: str, request_headers: Headers) -> HTMLResponse:
    """Only for the fixed frontend template's two public initial views."""
    headers = {"Vary": "Accept-Encoding"}
    if _accepts_gzip(request_headers):
        headers["Content-Encoding"] = "gzip"
        return HTMLResponse(_gzip(html.encode("utf-8")), headers=headers)
    return HTMLResponse(html, headers=headers)


class StartupStaticFiles(StaticFiles):
    """Compress only the named public startup assets, with separate validators."""

    def file_response(self, full_path, stat_result, scope, status_code=200):
        path = Path(full_path)
        if (
            status_code != 200
            or path.parent != Path(self.directory).resolve()
            or path.name not in _PUBLIC_STARTUP_ASSETS
        ):
            return super().file_response(full_path, stat_result, scope, status_code)

        method = scope["method"]
        request_headers = Headers(scope=scope)
        response = FileResponse(
            full_path, stat_result=stat_result, method=method, status_code=status_code,
        )
        response.headers.add_vary_header("Accept-Encoding")
        encoded = _accepts_gzip(request_headers)
        if encoded:
            # Keep the original FileResponse ETag for identity, and use a
            # different validator for gzip (strong validators identify bytes).
            base_etag = response.headers["etag"].strip('"')
            response.headers["etag"] = f'"{base_etag}-gzip"'

        # If-None-Match takes precedence over If-Modified-Since. Handle weak and
        # multiple validators while retaining the original identity ETag value.
        if "if-none-match" in request_headers:
            validators = request_headers["if-none-match"].split(",")
            etag = response.headers["etag"].strip('"')
            not_modified = any(
                tag.strip() == "*" or tag.strip().removeprefix("W/").strip('"') == etag
                for tag in validators
            )
        else:
            not_modified = self.is_not_modified(response.headers, request_headers)
        if not_modified:
            return NotModifiedResponse(response.headers)
        if not encoded:
            return response

        body = _gzip(path.read_bytes())
        response.headers["content-encoding"] = "gzip"
        response.headers["content-length"] = str(len(body))
        return Response(
            body if method == "GET" else b"",
            headers=response.headers,
            status_code=status_code,
        )
