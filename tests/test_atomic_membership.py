import threading
from datetime import datetime, timezone

import pytest

from persistence.workspaces import (
    FirestoreWorkspaceRepository,
    IdentityConflictError,
    LastOwnerError,
    MemberAuthorityError,
    SeatCapacityError,
)
from tests.fake_firestore import TransactionalFakeFirestore


def repository_with_owner(*, seat_limit=2):
    repository = FirestoreWorkspaceRepository(TransactionalFakeFirestore())
    repository.upsert_workspace(
        "workspace_1",
        name="Client Co",
        billing_status="active",
        seat_limit=seat_limit,
        seat_count=1,
    )
    repository.upsert_member("workspace_1", "meta_owner", role="owner")
    return repository


def test_concurrent_final_seat_commands_activate_exactly_one_identity():
    repository = repository_with_owner(seat_limit=2)
    barrier = threading.Barrier(2)
    successes = []
    failures = []

    def invite(target):
        barrier.wait()
        try:
            successes.append(
                repository.mutate_member(
                    "workspace_1",
                    actor_meta_user_id="meta_owner",
                    target_meta_user_id=target,
                    role="operator",
                )
            )
        except Exception as exc:
            failures.append(exc)

    threads = [
        threading.Thread(target=invite, args=("meta_a",)),
        threading.Thread(target=invite, args=("meta_b",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], SeatCapacityError)
    winner = successes[0]["meta_user_id"]
    assert repository.get_identity(winner) == {
        "meta_user_id": winner,
        "workspace_id": "workspace_1",
        "created_at": repository.get_identity(winner)["created_at"],
        "role": "operator",
        "status": "active",
        "updated_at": repository.get_identity(winner)["updated_at"],
    }
    assert repository.get_workspace("workspace_1")["seat_count"] == 2
    assert repository.active_member_count("workspace_1") == 2


def test_remove_and_reactivate_update_identity_and_count_atomically():
    repository = repository_with_owner(seat_limit=2)
    now = datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc)
    repository.mutate_member(
        "workspace_1",
        actor_meta_user_id="meta_owner",
        target_meta_user_id="meta_operator",
        role="operator",
        now=now,
    )

    removed = repository.mutate_member(
        "workspace_1",
        actor_meta_user_id="meta_owner",
        target_meta_user_id="meta_operator",
        remove=True,
        now=now,
    )
    assert removed["status"] == "removed"
    assert repository.get_identity("meta_operator")["status"] == "removed"
    assert repository.get_workspace("workspace_1")["seat_count"] == 1

    reactivated = repository.mutate_member(
        "workspace_1",
        actor_meta_user_id="meta_owner",
        target_meta_user_id="meta_operator",
        role="viewer",
        now=now,
    )
    assert reactivated["role"] == "viewer"
    assert repository.get_identity("meta_operator")["role"] == "viewer"
    assert repository.get_identity("meta_operator")["status"] == "active"
    assert repository.get_workspace("workspace_1")["seat_count"] == 2


def test_admin_cannot_manage_privileged_roles_or_privileged_targets():
    repository = repository_with_owner(seat_limit=4)
    repository.mutate_member(
        "workspace_1",
        actor_meta_user_id="meta_owner",
        target_meta_user_id="meta_admin",
        role="admin",
    )

    with pytest.raises(MemberAuthorityError):
        repository.mutate_member(
            "workspace_1",
            actor_meta_user_id="meta_admin",
            target_meta_user_id="meta_new_admin",
            role="admin",
        )
    with pytest.raises(MemberAuthorityError):
        repository.mutate_member(
            "workspace_1",
            actor_meta_user_id="meta_admin",
            target_meta_user_id="meta_owner",
            remove=True,
        )


def test_member_command_cannot_rebind_an_identity_from_another_workspace():
    repository = repository_with_owner(seat_limit=2)
    repository.client.collection("identities").document("meta_other").set(
        {
            "meta_user_id": "meta_other",
            "workspace_id": "workspace_other",
            "role": "operator",
            "status": "active",
        }
    )

    with pytest.raises(IdentityConflictError):
        repository.mutate_member(
            "workspace_1",
            actor_meta_user_id="meta_owner",
            target_meta_user_id="meta_other",
            role="operator",
        )
    assert repository.get_member("workspace_1", "meta_other") is None
    assert repository.get_workspace("workspace_1")["seat_count"] == 1


def test_concurrent_owner_removals_cannot_remove_both_owners():
    repository = repository_with_owner(seat_limit=2)
    repository.mutate_member(
        "workspace_1",
        actor_meta_user_id="meta_owner",
        target_meta_user_id="meta_owner_2",
        role="owner",
    )
    barrier = threading.Barrier(2)
    results = []

    def remove(actor, target):
        barrier.wait()
        try:
            repository.mutate_member(
                "workspace_1",
                actor_meta_user_id=actor,
                target_meta_user_id=target,
                remove=True,
            )
            results.append("removed")
        except (LastOwnerError, MemberAuthorityError) as exc:
            results.append(type(exc).__name__)

    threads = [
        threading.Thread(target=remove, args=("meta_owner", "meta_owner_2")),
        threading.Thread(target=remove, args=("meta_owner_2", "meta_owner")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results.count("removed") == 1
    assert repository.active_owner_count("workspace_1") == 1
    assert repository.get_workspace("workspace_1")["seat_count"] == 1
