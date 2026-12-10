from unittest.mock import patch


NETWORK_BLOCK_MESSAGE = "Network access is blocked in unit tests"

BLOCKED_WRITE_ENDPOINTS = frozenset(
    {
        ("POST", "/api/upload/file"),
        ("POST", "/api/upload/batch"),
        ("POST", "/api/meta/adset/create"),
        ("POST", "/api/meta/campaign/create"),
    }
)

_socket_connect_patch = None
_create_connection_patch = None


def install_no_network_guard():
    """Install a package-wide socket guard for tests under tests/."""
    global _socket_connect_patch, _create_connection_patch

    if _socket_connect_patch is not None:
        return

    _socket_connect_patch = patch(
        "socket.socket.connect",
        side_effect=AssertionError(NETWORK_BLOCK_MESSAGE),
    )
    _create_connection_patch = patch(
        "socket.create_connection",
        side_effect=AssertionError(NETWORK_BLOCK_MESSAGE),
    )
    _socket_connect_patch.start()
    _create_connection_patch.start()


def assert_no_blocked_write_request(method, path):
    """Fail fast when no-write QA sees a protected Meta write endpoint."""
    normalized = (method.upper(), path.split("?", 1)[0])
    if normalized in BLOCKED_WRITE_ENDPOINTS:
        raise AssertionError(f"No-write QA blocked {normalized[0]} {normalized[1]}")


def no_write_interception_script_path():
    return "docs/no_write_interception.js"
