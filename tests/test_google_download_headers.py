from http_headers import content_disposition_attachment


def test_content_disposition_supports_em_dash_filename():
    header = content_disposition_attachment("Variants of B6_V6 — Shame Features.mp4")

    header.encode("latin-1")
    assert 'filename="Variants of B6_V6 _ Shame Features.mp4"' in header
    assert "filename*=UTF-8''Variants%20of%20B6_V6%20%E2%80%94%20Shame%20Features.mp4" in header


def test_content_disposition_sanitizes_separator_characters():
    header = content_disposition_attachment('folder/"creative".png')

    header.encode("latin-1")
    assert 'filename="folder__creative_.png"' in header
    assert "filename*=UTF-8''folder%2F%22creative%22.png" in header
