"""Tests use a synthetic organization configuration, never the deployment's organization.json."""
import os
from pathlib import Path

os.environ["ATLAS_ORGANIZATION_FILE"] = str(Path(__file__).with_name("organization.json"))
