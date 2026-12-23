"""The public startup representations negotiate compression independently."""
from unittest.mock import patch

from fastapi.testclient import TestClient

import app_simple
from routes import meta_oauth


def test_shell_gzip_matches_identity_and_is_not_reflective():
    client = TestClient(app_simple.app)
    for path, session_token in (("/login", None), ("/", "synthetic-access-token")):
        with patch.object(app_simple, "get_session_data", return_value=session_token):
            identity = client.get(path, headers={"Accept-Encoding": "identity"})
            compressed = client.get(path + "?reflected=synthetic-query", headers={"Accept-Encoding": "gzip"})
        assert compressed.status_code == identity.status_code == 200
        assert compressed.content == identity.content
        assert compressed.headers["content-encoding"] == "gzip"
        assert "accept-encoding" in compressed.headers["vary"].lower()
        assert "accept-encoding" in identity.headers["vary"].lower()
        assert int(compressed.headers["content-length"]) < int(identity.headers["content-length"])
        assert compressed.headers.get("cache-control") == identity.headers.get("cache-control")
        assert b"synthetic-query" not in compressed.content
        assert b"synthetic-access-token" not in compressed.content


def test_static_content_and_validators_for_both_representations():
    client = TestClient(app_simple.app)
    path = "/static/app.js?v=startup-v1"
    identity = client.get(path, headers={"Accept-Encoding": "identity"})
    encoded = client.get(path, headers={"Accept-Encoding": "gzip"})
    assert encoded.status_code == identity.status_code == 200
    assert encoded.content == identity.content
    assert encoded.headers["content-encoding"] == "gzip"
    assert "content-encoding" not in identity.headers
    assert int(encoded.headers["content-length"]) < int(identity.headers["content-length"])
    assert encoded.headers["etag"] != identity.headers["etag"]
    assert encoded.headers["last-modified"] == identity.headers["last-modified"]
    assert encoded.headers["content-type"] == identity.headers["content-type"]
    for name in ("cache-control", "expires"):
        assert encoded.headers.get(name) == identity.headers.get(name)

    for coding, response in (("gzip", encoded), ("identity", identity)):
        assert "accept-encoding" in response.headers["vary"].lower()
        head = client.head(path, headers={"Accept-Encoding": coding})
        assert head.content == b""
        assert head.headers["etag"] == response.headers["etag"]
        assert head.headers["content-length"] == response.headers["content-length"]
        assert head.headers.get("content-encoding") == response.headers.get("content-encoding")
        not_modified = client.get(path, headers={
            "Accept-Encoding": coding, "If-None-Match": response.headers["etag"],
        })
        assert not_modified.status_code == 304
        assert not_modified.headers["etag"] == response.headers["etag"]
        assert "accept-encoding" in not_modified.headers["vary"].lower()
        assert not_modified.content == b""

    switched = client.get(path, headers={
        "Accept-Encoding": "gzip", "If-None-Match": identity.headers["etag"],
        "If-Modified-Since": identity.headers["last-modified"],
    })
    assert switched.status_code == 200
    assert switched.headers["etag"] == encoded.headers["etag"]


def test_gzip_negotiation_respects_explicit_refusal_and_range_requests():
    client = TestClient(app_simple.app)
    for path in ("/login", "/static/styles.css"):
        identity = client.get(path, headers={"Accept-Encoding": "identity"})
        for coding in ("", "br", "gzip;q=0", "GZIP; Q=0, *;q=1", "gzip;q=invalid"):
            response = client.get(path, headers={"Accept-Encoding": coding})
            assert "content-encoding" not in response.headers
            assert response.content == identity.content
        for coding in ("GZip; q=0.5", "br, *;q=0.5"):
            response = client.get(path, headers={"Accept-Encoding": coding})
            assert response.headers["content-encoding"] == "gzip"
            assert response.content == identity.content

    path = "/static/styles.css"
    range_headers = {"Range": "bytes=0-10"}
    plain_range = client.get(path, headers={**range_headers, "Accept-Encoding": "identity"})
    gzip_range = client.get(path, headers={**range_headers, "Accept-Encoding": "gzip"})
    assert gzip_range.status_code == plain_range.status_code
    assert gzip_range.content == plain_range.content
    assert gzip_range.headers.get("content-range") == plain_range.headers.get("content-range")
    assert gzip_range.headers["etag"] == plain_range.headers["etag"]
    assert "content-encoding" not in gzip_range.headers


def test_auth_api_claim_and_other_static_responses_are_not_compressed():
    client = TestClient(app_simple.app, headers={"Accept-Encoding": "gzip"})
    with patch.object(meta_oauth, "get_session_data", return_value="synthetic-access-token"), \
            patch.object(meta_oauth, "csrf_token_for_response", return_value="synthetic-csrf"), \
            patch.object(meta_oauth, "workspace_status_payload", return_value={"capabilities": {}}):
        status = client.get("/api/meta/status")
    assert status.json()["csrf_token"] == "synthetic-csrf"
    assert "content-encoding" not in status.headers

    with patch.object(app_simple, "get_session_id", return_value="synthetic-session"), \
            patch.object(app_simple, "csrf_token_for_response", return_value="synthetic-csrf"):
        claim = client.get("/claim")
    assert b"synthetic-csrf" in claim.content
    assert claim.headers["cache-control"] == "no-store"
    assert "content-encoding" not in claim.headers

    for path in ("/static/favicon.svg", "/static/missing.js", "/api/missing", "/"):
        assert "content-encoding" not in client.get(path, follow_redirects=False).headers


def test_public_shell_uses_precompiled_tailwind():
    client = TestClient(app_simple.app)
    path = '/static/tailwind.css?v=3.4.17-1'
    for route, token in (('/login', None), ('/', 'synthetic-access-token')):
        with patch.object(app_simple, 'get_session_data', return_value=token):
            page = client.get(route)
        assert f'href="{path}"' in page.text
        assert 'cdn.tailwindcss.com' not in page.text
        assert page.text.index('/static/styles.css') < page.text.index(path)

    stylesheet = client.get(path, headers={'Accept-Encoding': 'gzip'})
    assert stylesheet.status_code == 200
    assert stylesheet.headers['content-type'].startswith('text/css')
    assert stylesheet.headers['content-encoding'] == 'gzip'
    # Initial visibility, responsive layout, and utilities created in JS.
    for selector in ('.hidden{display:none}', '.md\\:text-4xl', '.min-h-\\[80px\\]', '.text-\\[11px\\]'):
        assert selector in stylesheet.text
