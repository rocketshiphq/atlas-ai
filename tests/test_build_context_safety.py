from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REQUIRED_EXCLUSIONS = {
    ".git",
    ".env",
    ".env.*",
    ".venv",
    "venv",
    "*.log",
    "sessions.json",
    "uploads",
    "test_images",
    "service-account-key.json",
    "*service-account*.json",
    "credentials*.json",
    "token*.json",
    "*.pem",
    "*.key",
}


def test_cloud_and_docker_build_contexts_exclude_local_secrets_and_state():
    for filename in (".dockerignore", ".gcloudignore"):
        lines = {
            line.strip()
            for line in (ROOT / filename).read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        assert REQUIRED_EXCLUSIONS <= lines, filename
        assert not any(line.startswith("!") for line in lines), filename


def test_dockerfile_uses_the_filtered_context_without_secret_copy_steps():
    dockerfile = (ROOT / "Dockerfile").read_text()

    assert "COPY . ." in dockerfile
    assert "ADD . ." not in dockerfile
    assert "sessions.json" not in dockerfile
    assert ".env" not in dockerfile
