import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("export", Path(__file__).resolve().parents[1] / "export-open-source.py")
export = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export)


def test_allowlist_keeps_private_material_out():
    for name in ("organization.json", "scripts/export-denylist.txt", ".env", ".env.local", "docs/INTERNAL.md",
                 "docs/CODE_REVIEW_2026-07-10.md", "roadmap.md", "server.log", "sessions.json", "uploads/a.mp4",
                 ".venv/bin/python", "service-account.pem", "scripts/some_one_off_campaign.py"):
        assert not export.included(name), name
    for name in ("README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "organization.example.json", ".env.example",
                 "app_simple.py", "organization.py", "routes/meta_ads.py", "persistence/workspaces.py",
                 "static/app.js", "templates/index.html", "tests/organization.json", "tests/test_exact_clone.py",
                 "scripts/organization.py", "scripts/deploy_production.sh"):
        assert export.included(name), name


def test_markers_cover_every_configured_value(monkeypatch):
    config = b'{"organizationName": "Corp Example", "supportEmail": "help@corp.example", "metaAppReviewed": true,' \
             b' "publicAppOrigin": "https://atlas.corp.example", "metaSystemUserWorkspaceIds": ["corphq"],' \
             b' "gcp": {"project": "corp-project-1", "region": "us-central1"}}'
    monkeypatch.setattr(export, "blob", lambda commit, name: {"organization.json": config,
                                                               "scripts/export-denylist.txt": b"# people\nAlice\n"}.get(name))
    found = export.markers("HEAD")
    hits = lambda text: {key for key, pattern in found if pattern.search(text)}
    assert hits("Atlas by Corp Example") == {"organizationName"}
    assert "supportEmail" in hits("mail help@corp.example")
    assert "publicAppOrigin" in hits("open atlas.corp.example/x")
    assert hits('ids = "corphq"') == {"metaSystemUserWorkspaceIds"}
    assert hits("deploy to corp-project-1") == {"gcp.project"}
    assert hits("Thanks, alice!") == {"denylist"}
    assert not hits("region us-central1, reviewed: true")


def test_private_edition_blocks_are_removed_and_markers_must_balance():
    begin, end = "PRIVATE-EDITION-" + "BEGIN", "PRIVATE-EDITION-" + "END"
    source = f"keep\n<!-- {begin} feature -->\nsecret()\n<!-- {end} -->\nalso keep\n".encode()
    assert export.strip_private("a.html", source) == b"keep\nalso keep\n"
    assert export.strip_private("a.py", b"untouched\r\n") == b"untouched\r\n"
    for broken in (f"# {begin}\nx\n", f"# {end}\n", f"# {begin}\n# {begin}\n# {end}\n"):
        try:
            export.strip_private("a.py", broken.encode())
        except ValueError:
            continue
        raise AssertionError(broken)
