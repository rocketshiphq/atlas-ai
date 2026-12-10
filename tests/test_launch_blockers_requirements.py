"""Regression test for Phase 15 (#32): the Docker requirements.txt is trimmed.

requirements.txt is what the Dockerfile installs. It carried heavy unused deps
(flask, celery, redis, sqlalchemy, alembic, psycopg2, python-jose, passlib,
pydantic-settings) that bloat the image, and relied on flask to transitively
provide itsdangerous (which Starlette's SessionMiddleware needs). This guards the
trimmed, correct set so bloat cannot creep back and the boot dep stays explicit.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "requirements.txt"

# Confirmed unused across the whole .py tree (no import references).
FORBIDDEN = [
    "flask", "celery", "redis", "sqlalchemy", "alembic",
    "psycopg2", "python-jose", "passlib", "pydantic-settings",
]
# Directly imported or a required runtime/boot dependency.
REQUIRED = [
    "fastapi", "uvicorn", "httpx", "pydantic", "python-multipart",
    "python-dotenv", "itsdangerous", "firebase-admin", "cryptography",
]


class RequirementsTrimmedTest(unittest.TestCase):
    def setUp(self):
        self.lines = [
            line.strip().lower()
            for line in REQUIREMENTS.read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.names = [line.split("==")[0].split("[")[0] for line in self.lines]

    def test_no_unused_heavy_deps(self):
        for dep in FORBIDDEN:
            self.assertNotIn(
                dep, self.names,
                f"requirements.txt lists unused heavy dep '{dep}' — bloats the image",
            )

    def test_itsdangerous_is_explicit(self):
        # SessionMiddleware needs itsdangerous; it was only present transitively
        # via flask, so removing flask requires listing it explicitly.
        self.assertIn("itsdangerous", self.names)

    def test_required_deps_present(self):
        for dep in REQUIRED:
            self.assertIn(dep, self.names, f"requirements.txt is missing required dep '{dep}'")



if __name__ == "__main__":
    unittest.main()
