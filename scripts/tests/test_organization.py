import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import organization  # noqa: E402

spec = importlib.util.spec_from_file_location("organization_cli", ROOT / "scripts" / "organization.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


def use(monkeypatch, tmp_path, data):
    path = tmp_path / "organization.json"
    path.write_text(json.dumps(data))
    monkeypatch.setenv("ATLAS_ORGANIZATION_FILE", str(path))
    organization._load.cache_clear()


def test_example_configuration_is_valid(monkeypatch):
    monkeypatch.setenv("ATLAS_ORGANIZATION_FILE", str(ROOT / "organization.example.json"))
    assert cli.problems() == []
    assert organization.brand() == "Atlas by Example Co"


def test_without_a_file_every_value_is_neutral(monkeypatch):
    monkeypatch.setenv("ATLAS_ORGANIZATION_FILE", "")
    assert organization.load() == {}
    assert organization.brand() == "Atlas"
    assert organization.support_email() == ""
    assert organization.text("metaSystemUserWorkspaceIds") == ""
    assert cli.problems() == []


def test_lists_join_and_dotted_keys_resolve(monkeypatch, tmp_path):
    use(monkeypatch, tmp_path, {"metaSystemUserWorkspaceIds": ["a", "b"], "gcp": {"project": "p-1"}})
    assert organization.text("metaSystemUserWorkspaceIds") == "a,b"
    assert organization.text("gcp.project") == "p-1"
    assert organization.lookup("gcp.region", "fallback") == "fallback"


def test_check_rejects_malformed_values(monkeypatch, tmp_path):
    use(monkeypatch, tmp_path, {
        "publicAppOrigin": "http://atlas.example.com/",
        "supportEmail": "nobody",
        "metaAppReviewed": "yes",
        "metaSystemUserWorkspaceIds": "examplehq",
        "gcp": {"project": "Bad Project"},
    })
    found = cli.problems()
    for key in ("publicAppOrigin", "supportEmail", "metaAppReviewed", "metaSystemUserWorkspaceIds", "gcp.project"):
        assert any(problem.startswith(key) for problem in found), (key, found)


def test_get_prints_a_value_or_fails(monkeypatch, tmp_path, capsys):
    use(monkeypatch, tmp_path, {"gcp": {"service": "atlas"}})
    assert cli.main(["organization.py", "get", "gcp.service"]) == 0
    assert capsys.readouterr().out.strip() == "atlas"
    assert cli.main(["organization.py", "get", "gcp.project"]) == 1
