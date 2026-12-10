#!/usr/bin/env python3
"""Read and check the organization configuration (see README.md, "Configure your organization").

    scripts/organization.py check              # validates the file Atlas would use
    scripts/organization.py get gcp.project    # prints a value, or exits 1 if it is unset

The file is ATLAS_ORGANIZATION_FILE, else organization.json at the repository root.
"""
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import organization  # noqa: E402

EMAIL = re.compile(r"[^@\s]+@[a-z0-9.-]+\.[a-z]{2,}", re.IGNORECASE)
NAME = re.compile(r"[a-z0-9][a-z0-9-]*[a-z0-9]")


def problems():
    found = []
    origin = organization.lookup("publicAppOrigin")
    if origin is not None:
        parts = urlsplit(str(origin))
        if parts.scheme != "https" or not parts.hostname or parts.path or parts.query or parts.fragment:
            found.append("publicAppOrigin must be an https origin without a path or trailing slash")
    email = organization.lookup("supportEmail")
    if email is not None and not EMAIL.fullmatch(str(email)):
        found.append("supportEmail must be an email address")
    if organization.load().get("metaAppReviewed", False) not in (True, False):
        found.append("metaAppReviewed must be true or false")
    ids = organization.lookup("metaSystemUserWorkspaceIds", [])
    if not isinstance(ids, list) or not all(isinstance(item, str) and item.strip() for item in ids):
        found.append("metaSystemUserWorkspaceIds must be a list of workspace IDs")
    for key in ("gcp.project", "gcp.region", "gcp.service", "gcp.metaSystemUserSecret"):
        value = organization.lookup(key)
        if value is not None and not NAME.fullmatch(str(value)):
            found.append(f"{key} must be lowercase letters, digits and hyphens")
    return found


def main(argv):
    if len(argv) == 2 and argv[1] == "check":
        path = organization.source()
        issues = problems()
        for issue in issues:
            print(f"error: {issue}", file=sys.stderr)
        if issues:
            return 1
        print(f"ok: {path or 'no organization file (neutral defaults)'}")
        return 0
    if len(argv) == 3 and argv[1] == "get":
        value = organization.text(argv[2])
        if not value:
            print(f"{argv[2]} is not set in {organization.source() or 'the organization file'}", file=sys.stderr)
            return 1
        print(value)
        return 0
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
