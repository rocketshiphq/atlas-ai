#!/usr/bin/env python3
"""Provision one pending Atlas workspace and its one-time owner claim."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
import secrets
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import quote, urlsplit

from persistence.launch_history_runtime import build_launch_history_repository_from_env
from persistence.workspaces import FirestoreWorkspaceRepository, hash_claim_token


DEFAULT_CLAIM_TTL_SECONDS = 3600


@dataclass(frozen=True)
class ProvisionWorkspaceResult:
    workspace_id: str
    claim_url: str
    expires_at: datetime
    billing_status: str


def provision_owner_claim(
    repository: FirestoreWorkspaceRepository,
    *,
    workspace_id: str,
    name: str,
    claim_base_url: str,
    claim_ttl_seconds: int = DEFAULT_CLAIM_TTL_SECONDS,
    created_by: Optional[str] = None,
    now: Optional[datetime] = None,
    claim_token: Optional[str] = None,
    complimentary: bool = False,
    billing_country: Optional[str] = None,
) -> ProvisionWorkspaceResult:
    """Create the workspace and return its raw owner-claim URL exactly once."""
    if claim_ttl_seconds <= 0:
        raise ValueError("claim_ttl_seconds must be greater than zero")
    base_url = str(claim_base_url or "").strip().rstrip("/")
    if not base_url.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise ValueError("claim_base_url must use HTTPS (or an HTTP loopback origin)")
    parsed_base = urlsplit(base_url)
    if parsed_base.query or parsed_base.fragment:
        raise ValueError("claim_base_url cannot contain a query or fragment")
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    expires_at = now + timedelta(seconds=claim_ttl_seconds)
    token = claim_token or secrets.token_urlsafe(32)
    repository.provision_workspace(
        workspace_id,
        name=name,
        claim_token_hash=hash_claim_token(token),
        expires_at=expires_at,
        billing_status="internal" if complimentary else "pending_payment",
        now=now,
        created_by=created_by,
        billing_country=billing_country,
    )
    return ProvisionWorkspaceResult(
        workspace_id=workspace_id,
        claim_url=f"{base_url}#token={quote(token, safe='')}",
        expires_at=expires_at,
        billing_status="internal" if complimentary else "pending_payment",
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Create a pending Atlas workspace and a short-lived owner claim."
    )
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--claim-base-url", required=True)
    parser.add_argument("--claim-ttl-seconds", type=int, default=DEFAULT_CLAIM_TTL_SECONDS)
    parser.add_argument("--created-by", default=None)
    # The open-source edition has no checkout, so every workspace it provisions has access ("internal").
    paid_workspaces = False
    parser.add_argument(
        "--complimentary",
        action="store_true",
        default=not paid_workspaces,
        help="Grant product access without creating or requiring a Stripe subscription.",
    )
    args = parser.parse_args(argv)

    repository = _workspace_repository(os.environ)
    result = provision_owner_claim(
        repository,
        workspace_id=args.workspace_id,
        name=args.name,
        claim_base_url=args.claim_base_url,
        claim_ttl_seconds=args.claim_ttl_seconds,
        created_by=args.created_by,
        complimentary=args.complimentary,
        billing_country=getattr(args, "billing_country", None),
    )
    # The claim bearer is intentionally emitted only in this operator response.
    print(
        json.dumps(
            {
                "workspace_id": result.workspace_id,
                "claim_url": result.claim_url,
                "expires_at": result.expires_at.isoformat(),
                "billing_status": result.billing_status,
            },
            sort_keys=True,
        )
    )
    return 0


def _workspace_repository(env: Mapping[str, str]) -> FirestoreWorkspaceRepository:
    runtime_env = dict(env)
    runtime_env["LAUNCH_HISTORY_BACKEND"] = "firestore"
    result = build_launch_history_repository_from_env(runtime_env)
    if result.workspace_repository is None:
        raise RuntimeError("Firestore workspace persistence is unavailable")
    return result.workspace_repository


if __name__ == "__main__":
    raise SystemExit(main())
