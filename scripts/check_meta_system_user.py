#!/usr/bin/env python3
"""Report what the Atlas Meta system-user token can reach.

Reads the token from Secret Manager (or META_SYSTEM_USER_TOKEN in the
environment), validates it, and lists each ad account with the Pages the
system user can advertise with on it. The token value is never printed.

Exit codes: 0 ok, 1 token invalid/unreachable, 2 a --require check failed.

Usage:
  scripts/check_meta_system_user.py [--project P] [--secret S]
      [--require act_ID:PAGE_ID ...]
"""
import argparse
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import organization  # noqa: E402

API = "https://graph.facebook.com/v23.0"


def graph(path, token, **params):
    params["access_token"] = token
    url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            return json.load(exc)
        except Exception:
            return {"error": {"code": exc.code, "message": str(exc)}}


def load_token(args):
    token = (os.environ.get("META_SYSTEM_USER_TOKEN") or "").strip()
    if token:
        return token
    if not args.project or not args.secret:
        sys.exit("Set --project and --secret, or gcp.project and gcp.metaSystemUserSecret in the organization file.")
    out = subprocess.run(
        ["gcloud", "secrets", "versions", "access", "latest",
         "--secret", args.secret, "--project", args.project],
        check=True, capture_output=True, text=True,
    )
    return out.stdout.strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", default=organization.text("gcp.project") or None)
    ap.add_argument("--secret", default=organization.text("gcp.metaSystemUserSecret") or None)
    ap.add_argument("--require", action="append", default=[],
                    help="act_ID:PAGE_ID that must be assigned to the system user")
    args = ap.parse_args()

    token = load_token(args)
    info = graph("debug_token", token, input_token=token).get("data", {})
    if not info.get("is_valid"):
        print("FAIL: system-user token is not valid:", info.get("error") or info)
        return 1
    expires = info.get("expires_at") or 0
    print(f"token: type={info.get('type')} app={info.get('application')} "
          f"expires={'never' if not expires else expires}")

    accounts = graph("me/adaccounts", token, fields="account_id,name", limit=200)
    if "error" in accounts:
        print("FAIL: cannot list ad accounts:", accounts["error"])
        return 1
    reach = {}
    for acct in accounts.get("data", []):
        aid = acct["account_id"]
        pages = graph(f"act_{aid}/promote_pages", token, fields="id,name", limit=100)
        page_rows = [] if "error" in pages else pages.get("data", [])
        reach[aid] = {p["id"] for p in page_rows}
        page_text = ", ".join(f"{p['name']} ({p['id']})" for p in page_rows) or "NO PAGES (uploads fall back to the operator login)"
        print(f"  act_{aid}  {acct['name']}: {page_text}")
    if not reach:
        print("WARN: the system user is assigned to no ad accounts; every upload falls back to the operator login")

    failed = 0
    for req in args.require:
        acct, _, page = req.partition(":")
        acct = acct.replace("act_", "")
        if acct not in reach:
            print(f"REQUIRE FAIL: system user is not assigned to act_{acct}")
            failed += 1
        elif page and page not in reach[acct]:
            print(f"REQUIRE FAIL: system user is not assigned Page {page} on act_{acct}")
            failed += 1
        else:
            print(f"require ok: act_{acct}" + (f" page {page}" if page else ""))
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
