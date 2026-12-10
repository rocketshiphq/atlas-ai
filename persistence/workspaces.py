"""Firestore-backed workspace and member repository for Atlas."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import importlib
from typing import Any, Callable, Dict, List, Mapping, Optional
import uuid


WORKSPACE_COLLECTION = "workspaces"
IDENTITY_COLLECTION = "identities"
INVITE_CLAIM_COLLECTION = "invite_claims"
PURCHASE_ATTEMPT_SUBCOLLECTION = "purchase_attempts"
STRIPE_CUSTOMER_BINDING_COLLECTION = "stripe_customer_bindings"
STRIPE_SUBSCRIPTION_BINDING_COLLECTION = "stripe_subscription_bindings"
SEAT_CHANGE_COLLECTION = "seat_changes"
COMMERCIAL_AUDIT_COLLECTION = "commercial_audit"
SCHEMA_VERSION = 1
VALID_ROLES = frozenset({"owner", "admin", "operator", "viewer"})
VALID_MEMBER_STATUSES = frozenset({"active", "removed"})
VALID_BILLING_STATUSES = frozenset(
    {
        "pending_payment",
        "active",
        "trialing",
        "internal",
        "past_due",
        "canceled",
        "suspended",
    }
)
SECRET_KEY_FRAGMENTS = (
    "access_token",
    "refresh_token",
    "auth_token",
    "authorization",
    "app_secret",
    "client_secret",
    "password",
    "cookie",
    "session_secret",
)
PURCHASE_ATTEMPT_OPEN_STATUSES = frozenset(
    {"claimed", "customer_bound", "retryable", "open"}
)
PURCHASE_ATTEMPT_TERMINAL_STATUSES = frozenset(
    {"expired", "canceled", "completed"}
)
TERMINAL_SUBSCRIPTION_STATUSES = frozenset({"canceled", "incomplete_expired"})
SEAT_CHANGE_OPEN_STATUSES = frozenset(
    {"claimed", "scheduled", "leased", "retryable", "awaiting_reconciliation"}
)
SEAT_CHANGE_TERMINAL_STATUSES = frozenset({"completed", "canceled", "terminal"})


class WorkspacePersistenceError(RuntimeError):
    """Base class for controlled workspace-directory failures."""



class SeatChangeConflictError(WorkspacePersistenceError):
    """A seat-change request violates current tenant or lease state."""


class SeatCapacityError(SeatChangeConflictError):
    """The requested paid capacity is below active membership."""


class MemberMutationError(WorkspacePersistenceError):
    """A transactional member command violates workspace policy."""


class MemberAuthorityError(MemberMutationError):
    """The current member cannot administer the requested target or role."""


class LastOwnerError(MemberMutationError):
    """The command would leave the workspace without an active owner."""



class ClaimNotFoundError(WorkspacePersistenceError):
    """The supplied owner-claim bearer is unknown or malformed."""


class ClaimExpiredError(WorkspacePersistenceError):
    """The supplied owner claim is no longer valid."""


class ClaimConflictError(WorkspacePersistenceError):
    """The owner claim is already bound, consumed, or bound elsewhere."""


class IdentityConflictError(WorkspacePersistenceError):
    """A Meta identity is already assigned to a workspace."""


class FirestoreWorkspaceRepository:
    """Persist Atlas company workspaces and invited Meta users."""

    def __init__(
        self,
        client: Any,
        collection_name: str = WORKSPACE_COLLECTION,
        *,
        purchase_attempt_id_factory: Optional[Callable[[], str]] = None,
        seat_change_id_factory: Optional[Callable[[], str]] = None,
        seat_change_lease_token_factory: Optional[Callable[[], str]] = None,
        seat_change_max_attempts: int = 5,
    ) -> None:
        if client is None:
            raise ValueError("client is required")
        self.client = client
        self.collection_name = collection_name
        self._purchase_attempt_id_factory = purchase_attempt_id_factory or (
            lambda: str(uuid.uuid4())
        )
        if not isinstance(seat_change_max_attempts, int) or not 1 <= seat_change_max_attempts <= 100:
            raise ValueError("seat_change_max_attempts must be from 1 to 100")
        self._seat_change_id_factory = seat_change_id_factory or (
            lambda: str(uuid.uuid4())
        )
        self._seat_change_lease_token_factory = seat_change_lease_token_factory or (
            lambda: str(uuid.uuid4())
        )
        self._seat_change_max_attempts = seat_change_max_attempts

    def get_workspace(self, workspace_id: str) -> Optional[Dict[str, Any]]:
        _require_id("workspace_id", workspace_id)
        snapshot = self._workspace_doc(workspace_id).get()
        if not getattr(snapshot, "exists", False):
            return None
        return deepcopy(snapshot.to_dict())

    def provision_workspace(
        self,
        workspace_id: str,
        *,
        name: str,
        claim_token_hash: str,
        expires_at: datetime,
        billing_status: str = "pending_payment",
        now: Optional[datetime] = None,
        created_by: Optional[str] = None,
        billing_country: Optional[str] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Atomically create a paid-pending or complimentary workspace and owner claim."""
        _require_id("workspace_id", workspace_id)
        _validate_digest("claim_token_hash", claim_token_hash)
        if billing_status not in {"pending_payment", "internal"}:
            raise ValueError("provisioned billing_status must be pending_payment or internal")
        if billing_status == "pending_payment":
            billing_country = _validate_country(billing_country)
        elif billing_country is not None:
            billing_country = _validate_country(billing_country)
        now = _aware_utc("now", now or _utc_now())
        expires_at = _aware_utc("expires_at", expires_at)
        if expires_at <= now:
            raise ValueError("expires_at must be in the future")

        workspace_ref = self._workspace_doc(workspace_id)
        claim_ref = self._claim_doc(claim_token_hash)

        def provision(transaction: Any) -> Dict[str, Dict[str, Any]]:
            if _transaction_get(transaction, workspace_ref).exists:
                raise ClaimConflictError(f"workspace already exists: {workspace_id}")
            if _transaction_get(transaction, claim_ref).exists:
                raise ClaimConflictError("owner claim already exists")

            workspace = {
                "id": workspace_id,
                "schema_version": SCHEMA_VERSION,
                "name": str(name or workspace_id).strip() or workspace_id,
                "plan": "managed",
                "billing_status": billing_status,
                "access_mode": "invite",
                "billing_country": billing_country,
                "seat_limit": 1,
                "seat_count": 0,
                "stripe_customer_id": None,
                "stripe_subscription_id": None,
                "created_at": now,
                "updated_at": now,
            }
            claim = {
                "claim_id": claim_token_hash,
                "schema_version": SCHEMA_VERSION,
                "workspace_id": workspace_id,
                "purpose": "workspace_owner",
                "token_hash": claim_token_hash,
                "bound_session_hash": None,
                "bound_at": None,
                "expires_at": expires_at,
                "consumed_at": None,
                "consumed_by_meta_user_id": None,
                "created_by": str(created_by or "operator").strip() or "operator",
                "created_at": now,
                "updated_at": now,
            }
            _assert_safe_payload(workspace)
            _assert_safe_payload(claim)
            _transaction_set(transaction, workspace_ref, workspace)
            _transaction_set(transaction, claim_ref, claim)
            return {"workspace": deepcopy(workspace), "claim": deepcopy(claim)}

        return self._run_transaction(provision)

    def get_identity(self, meta_user_id: str) -> Optional[Dict[str, Any]]:
        _require_id("meta_user_id", meta_user_id)
        snapshot = self._identity_doc(meta_user_id).get()
        if not getattr(snapshot, "exists", False):
            return None
        return deepcopy(snapshot.to_dict())

    def bind_claim_to_session(
        self,
        claim_token: str,
        *,
        session_id: str,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Bind an unused owner claim to one pre-auth session without consuming it."""
        token_hash = hash_claim_token(claim_token)
        _require_id("session_id", session_id)
        session_hash = _hash_identifier(session_id)
        now = _aware_utc("now", now or _utc_now())
        claim_ref = self._claim_doc(token_hash)

        def bind(transaction: Any) -> Dict[str, Any]:
            claim = _required_claim(_transaction_get(transaction, claim_ref), now)
            if claim.get("bound_session_hash") is not None:
                raise ClaimConflictError("owner claim is already bound")
            claim["bound_session_hash"] = session_hash
            claim["bound_at"] = now
            claim["updated_at"] = now
            _assert_safe_payload(claim)
            _transaction_set(transaction, claim_ref, claim)
            return deepcopy(claim)

        return self._run_transaction(bind)

    def consume_owner_claim(
        self,
        claim_token: str,
        *,
        session_id: str,
        meta_user_id: str,
        meta_user_name: Optional[str],
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Atomically establish the unique identity, owner member, and used claim."""
        token_hash = hash_claim_token(claim_token)
        _require_id("session_id", session_id)
        _require_id("meta_user_id", meta_user_id)
        session_hash = _hash_identifier(session_id)
        now = _aware_utc("now", now or _utc_now())
        claim_ref = self._claim_doc(token_hash)
        identity_ref = self._identity_doc(meta_user_id)

        def consume(transaction: Any) -> Dict[str, Any]:
            claim = _required_claim(_transaction_get(transaction, claim_ref), now)
            bound_session_hash = claim.get("bound_session_hash")
            if not isinstance(bound_session_hash, str) or not hmac.compare_digest(
                bound_session_hash, session_hash
            ):
                raise ClaimConflictError("owner claim is bound to another session")

            identity_snapshot = _transaction_get(transaction, identity_ref)
            if identity_snapshot.exists:
                raise IdentityConflictError("Meta identity is already bound to a workspace")

            workspace_id = claim.get("workspace_id")
            _require_id("claim.workspace_id", workspace_id)
            workspace_ref = self._workspace_doc(workspace_id)
            workspace_snapshot = _transaction_get(transaction, workspace_ref)
            if not workspace_snapshot.exists:
                raise ClaimConflictError("owner claim workspace does not exist")
            workspace = deepcopy(workspace_snapshot.to_dict())
            if workspace.get("deletion_status"):
                raise ClaimConflictError("owner claim workspace is being deleted")
            member_ref = self._member_doc(workspace_id, meta_user_id)
            if _transaction_get(transaction, member_ref).exists:
                raise IdentityConflictError("Meta identity already exists in the workspace")

            identity = {
                "meta_user_id": meta_user_id.strip(),
                "workspace_id": workspace_id,
                "role": "owner",
                "status": "active",
                "created_at": now,
                "updated_at": now,
            }
            member = {
                "meta_user_id": meta_user_id.strip(),
                "name": str(meta_user_name or "").strip(),
                "role": "owner",
                "status": "active",
                "created_by": "owner_claim",
                "created_at": now,
                "updated_at": now,
            }
            workspace["seat_count"] = 1
            workspace["seat_limit"] = max(1, int(workspace.get("seat_limit") or 1))
            workspace["updated_at"] = now
            claim["consumed_at"] = now
            claim["consumed_by_meta_user_id"] = meta_user_id.strip()
            claim["updated_at"] = now
            for document in (identity, member, workspace, claim):
                _assert_safe_payload(document)

            _transaction_set(transaction, identity_ref, identity)
            _transaction_set(transaction, member_ref, member)
            _transaction_set(transaction, workspace_ref, workspace)
            _transaction_set(transaction, claim_ref, claim)
            return deepcopy(identity)

        return self._run_transaction(consume)

    def upsert_workspace(
        self,
        workspace_id: str,
        *,
        name: str,
        plan: str = "managed",
        billing_status: str = "active",
        access_mode: str = "invite",
        seat_limit: int = 1,
        seat_count: int = 1,
        stripe_customer_id: Optional[str] = None,
        stripe_subscription_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        _require_id("workspace_id", workspace_id)
        _validate_choice("billing_status", billing_status, VALID_BILLING_STATUSES)
        if access_mode not in {"open", "invite"}:
            raise ValueError("access_mode must be open or invite")
        if seat_limit <= 0:
            raise ValueError("seat_limit must be greater than zero")
        if seat_count <= 0:
            raise ValueError("seat_count must be greater than zero")

        existing = self.get_workspace(workspace_id) or {}
        now = _utc_now()
        document = {
            "id": workspace_id,
            "schema_version": SCHEMA_VERSION,
            "name": str(name or workspace_id).strip() or workspace_id,
            "plan": str(plan or "managed").strip().lower() or "managed",
            "billing_status": billing_status,
            "access_mode": access_mode,
            "seat_limit": seat_limit,
            "seat_count": seat_count,
            "stripe_customer_id": stripe_customer_id or existing.get("stripe_customer_id"),
            "stripe_subscription_id": stripe_subscription_id or existing.get("stripe_subscription_id"),
            "created_at": existing.get("created_at") or now,
            "updated_at": now,
        }
        _assert_safe_payload(document)
        self._workspace_doc(workspace_id).set(document)
        return deepcopy(document)

    def get_member(self, workspace_id: str, meta_user_id: str) -> Optional[Dict[str, Any]]:
        _require_id("workspace_id", workspace_id)
        _require_id("meta_user_id", meta_user_id)
        snapshot = self._member_doc(workspace_id, meta_user_id).get()
        if not getattr(snapshot, "exists", False):
            return None
        return deepcopy(snapshot.to_dict())

    def list_members(self, workspace_id: str, *, include_removed: bool = False) -> List[Dict[str, Any]]:
        _require_id("workspace_id", workspace_id)
        snapshots = self._workspace_doc(workspace_id).collection("members").stream()
        members = [deepcopy(snapshot.to_dict()) for snapshot in snapshots]
        if not include_removed:
            members = [member for member in members if member.get("status") == "active"]
        return sorted(members, key=lambda member: (member.get("role") != "owner", member.get("name") or "", member["meta_user_id"]))

    def upsert_member(
        self,
        workspace_id: str,
        meta_user_id: str,
        *,
        role: str,
        name: Optional[str] = None,
        created_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        _require_id("workspace_id", workspace_id)
        _require_id("meta_user_id", meta_user_id)
        _validate_choice("role", role, VALID_ROLES)

        existing = self.get_member(workspace_id, meta_user_id) or {}
        now = _utc_now()
        document = {
            "meta_user_id": str(meta_user_id).strip(),
            "name": str(name or existing.get("name") or "").strip(),
            "role": role,
            "status": "active",
            "created_by": created_by or existing.get("created_by"),
            "created_at": existing.get("created_at") or now,
            "updated_at": now,
        }
        _assert_safe_payload(document)
        self._member_doc(workspace_id, meta_user_id).set(document)
        self._sync_active_member_count(workspace_id)
        return deepcopy(document)

    def remove_member(self, workspace_id: str, meta_user_id: str) -> Dict[str, Any]:
        _require_id("workspace_id", workspace_id)
        _require_id("meta_user_id", meta_user_id)
        existing = self.get_member(workspace_id, meta_user_id)
        if not existing:
            raise KeyError(f"member not found: {meta_user_id}")
        updates = deepcopy(existing)
        updates["status"] = "removed"
        updates["updated_at"] = _utc_now()
        _assert_safe_payload(updates)
        self._member_doc(workspace_id, meta_user_id).set(updates)
        self._sync_active_member_count(workspace_id)
        return deepcopy(updates)

    def mutate_member(
        self,
        workspace_id: str,
        *,
        actor_meta_user_id: str,
        target_meta_user_id: str,
        role: Optional[str] = None,
        name: Optional[str] = None,
        remove: bool = False,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Atomically enforce identity, authority, seat, count, and owner policy."""
        _require_id("workspace_id", workspace_id)
        _require_id("actor_meta_user_id", actor_meta_user_id)
        _require_id("target_meta_user_id", target_meta_user_id)
        if remove:
            if role is not None:
                raise ValueError("remove commands cannot specify a role")
        else:
            if role is None:
                raise ValueError("role is required")
            _validate_choice("role", role, VALID_ROLES)
        now = _aware_utc("now", now or _utc_now())
        workspace_ref = self._workspace_doc(workspace_id)
        actor_ref = self._member_doc(workspace_id, actor_meta_user_id)
        target_ref = self._member_doc(workspace_id, target_meta_user_id)
        identity_ref = self._identity_doc(target_meta_user_id)

        def mutate(transaction: Any) -> Dict[str, Any]:
            workspace_snapshot = _transaction_get(transaction, workspace_ref)
            actor_snapshot = _transaction_get(transaction, actor_ref)
            target_snapshot = _transaction_get(transaction, target_ref)
            identity_snapshot = _transaction_get(transaction, identity_ref)
            if not workspace_snapshot.exists:
                raise MemberMutationError("workspace does not exist")
            workspace = deepcopy(workspace_snapshot.to_dict())
            actor = actor_snapshot.to_dict() if actor_snapshot.exists else None
            if not actor or actor.get("status") != "active":
                raise MemberAuthorityError("current member is not active")
            actor_role = actor.get("role")
            if actor_role not in {"owner", "admin"}:
                raise MemberAuthorityError("current member cannot administer members")

            existing = target_snapshot.to_dict() if target_snapshot.exists else None
            existing_role = existing.get("role") if existing else None
            desired_role = None if remove else role
            if actor_role == "admin" and (
                existing_role in {"owner", "admin"}
                or desired_role in {"owner", "admin"}
            ):
                raise MemberAuthorityError(
                    "admins may manage only operator and viewer members"
                )
            if remove and (not existing or existing.get("status") != "active"):
                raise MemberMutationError("active member does not exist")

            active_members = _transaction_active_members(transaction, workspace_ref)
            active_count = len(active_members)
            owner_count = sum(
                member.get("role") == "owner" for member in active_members
            )
            target_was_active = bool(existing and existing.get("status") == "active")
            target_was_owner = target_was_active and existing_role == "owner"
            target_will_be_owner = not remove and desired_role == "owner"
            if target_was_owner and not target_will_be_owner and owner_count <= 1:
                raise LastOwnerError("a workspace must keep at least one owner")
            if not remove and not target_was_active:
                seat_limit = _validate_seat_limit(
                    "workspace.seat_limit", workspace.get("seat_limit")
                )
                if active_count >= seat_limit:
                    raise SeatCapacityError("workspace seat capacity is full")

            identity = identity_snapshot.to_dict() if identity_snapshot.exists else None
            if identity and identity.get("workspace_id") != workspace_id:
                raise IdentityConflictError(
                    "Meta identity is already bound to another workspace"
                )
            created_at = existing.get("created_at") if existing else now
            if remove:
                member = deepcopy(existing)
                member.update({"status": "removed", "updated_at": now})
                identity_document = deepcopy(identity) if identity else {
                    "meta_user_id": target_meta_user_id,
                    "workspace_id": workspace_id,
                    "role": existing_role,
                    "created_at": created_at,
                }
                identity_document.update({"status": "removed", "updated_at": now})
                next_count = active_count - 1
            else:
                member = {
                    "meta_user_id": target_meta_user_id,
                    "name": str(name or (existing or {}).get("name") or "").strip(),
                    "role": desired_role,
                    "status": "active",
                    "created_by": (existing or {}).get("created_by")
                    or actor_meta_user_id,
                    "created_at": created_at,
                    "updated_at": now,
                }
                identity_document = deepcopy(identity) if identity else {
                    "meta_user_id": target_meta_user_id,
                    "workspace_id": workspace_id,
                    "created_at": created_at,
                }
                identity_document.update(
                    {"role": desired_role, "status": "active", "updated_at": now}
                )
                next_count = active_count if target_was_active else active_count + 1
            workspace["seat_count"] = next_count
            workspace["updated_at"] = now
            for document in (member, identity_document, workspace):
                _assert_safe_payload(document)
            _transaction_set(transaction, target_ref, member)
            _transaction_set(transaction, identity_ref, identity_document)
            _transaction_set(transaction, workspace_ref, workspace)
            return deepcopy(member)

        return self._run_transaction(mutate)


    def active_member_count(self, workspace_id: str) -> int:
        return len(self.list_members(workspace_id))

    def active_owner_count(self, workspace_id: str, *, excluding: Optional[str] = None) -> int:
        return sum(
            1
            for member in self.list_members(workspace_id)
            if member.get("role") == "owner" and member.get("meta_user_id") != excluding
        )

    def _sync_active_member_count(self, workspace_id: str) -> None:
        workspace = self.get_workspace(workspace_id)
        if not workspace:
            return
        workspace["seat_count"] = self.active_member_count(workspace_id)
        workspace["updated_at"] = _utc_now()
        _assert_safe_payload(workspace)
        self._workspace_doc(workspace_id).set(workspace)

    def _workspace_doc(self, workspace_id: str) -> Any:
        return self.client.collection(self.collection_name).document(workspace_id)

    def _member_doc(self, workspace_id: str, meta_user_id: str) -> Any:
        return self._workspace_doc(workspace_id).collection("members").document(meta_user_id)

    def _identity_doc(self, meta_user_id: str) -> Any:
        return self.client.collection(IDENTITY_COLLECTION).document(meta_user_id)

    def _claim_doc(self, token_hash: str) -> Any:
        return self.client.collection(INVITE_CLAIM_COLLECTION).document(token_hash)


    def _run_transaction(self, callback: Any) -> Any:
        test_runner = getattr(self.client, "run_transaction", None)
        if callable(test_runner):
            return test_runner(callback)

        transaction_factory = getattr(self.client, "transaction", None)
        if not callable(transaction_factory):
            raise WorkspacePersistenceError("Firestore transactions are unavailable")
        try:
            firestore_module = importlib.import_module("google.cloud.firestore")
            transactional = firestore_module.transactional
            return transactional(callback)(transaction_factory())
        except WorkspacePersistenceError:
            raise
        except Exception as exc:
            raise WorkspacePersistenceError("Firestore transaction failed") from exc


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def hash_claim_token(claim_token: str) -> str:
    """Return the stable digest used to locate a claim without storing its bearer."""
    if not isinstance(claim_token, str) or len(claim_token) < 32:
        raise ClaimNotFoundError("owner claim is malformed")
    return hashlib.sha256(claim_token.encode("utf-8")).hexdigest()


def _hash_identifier(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _validate_digest(field: str, value: str) -> None:
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError(f"{field} must be a SHA-256 hex digest")
    try:
        bytes.fromhex(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be a SHA-256 hex digest") from exc


def _aware_utc(field: str, value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{field} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def _required_claim(snapshot: Any, now: datetime) -> Dict[str, Any]:
    if not getattr(snapshot, "exists", False):
        raise ClaimNotFoundError("owner claim was not found")
    claim = deepcopy(snapshot.to_dict())
    if claim.get("purpose") != "workspace_owner":
        raise ClaimNotFoundError("owner claim has an invalid purpose")
    if claim.get("consumed_at") is not None:
        raise ClaimConflictError("owner claim was already consumed")
    expires_at = claim.get("expires_at")
    if not isinstance(expires_at, datetime) or expires_at.tzinfo is None:
        raise ClaimNotFoundError("owner claim expiry is invalid")
    if expires_at.astimezone(timezone.utc) <= now:
        raise ClaimExpiredError("owner claim has expired")
    return claim




def _validate_seat_limit(field: str, value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 100:
        raise ValueError(f"{field} must be an integer from 1 to 100")
    return value




def _transaction_active_members(
    transaction: Any, workspace_ref: Any
) -> List[Dict[str, Any]]:
    query = workspace_ref.collection("members").where("status", "==", "active")
    result = transaction.get(query)
    snapshots = [result] if hasattr(result, "exists") else list(result)
    return [
        deepcopy(snapshot.to_dict())
        for snapshot in snapshots
        if getattr(snapshot, "exists", False)
    ]




def _validate_country(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("country must be a two-letter ISO code")
    country = value.strip().upper()
    if len(country) != 2 or not country.isascii() or not country.isalpha():
        raise ValueError("country must be a two-letter ISO code")
    return country




def _transaction_get(transaction: Any, document: Any) -> Any:
    result = transaction.get(document)
    if hasattr(result, "exists"):
        return result
    try:
        return next(iter(result))
    except StopIteration as exc:
        raise WorkspacePersistenceError("Firestore transaction returned no snapshot") from exc


def _transaction_set(transaction: Any, document: Any, data: Mapping[str, Any]) -> None:
    transaction.set(document, deepcopy(dict(data)))




def _require_id(field: str, value: Optional[str]) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is required")


def _validate_choice(field: str, value: str, choices: frozenset[str]) -> None:
    if value not in choices:
        allowed = ", ".join(sorted(choices))
        raise ValueError(f"{field} must be one of: {allowed}")


def _assert_safe_payload(value: Any, path: str = "payload") -> None:
    if isinstance(value, (bytes, bytearray, memoryview)):
        raise ValueError(f"{path} cannot contain raw bytes")
    if isinstance(value, Mapping):
        for key, child in value.items():
            normalized = str(key).lower()
            if any(fragment in normalized for fragment in SECRET_KEY_FRAGMENTS):
                raise ValueError(f"{path}.{key} cannot contain secrets or tokens")
            _assert_safe_payload(child, f"{path}.{key}")
    if isinstance(value, (list, tuple, set)):
        for index, child in enumerate(value):
            _assert_safe_payload(child, f"{path}[{index}]")
