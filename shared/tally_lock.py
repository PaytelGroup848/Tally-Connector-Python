"""
CtrlBooks - Global Tally Sequential Request Coordinator
-------------------------------------------------------
Tally Prime's embedded HTTP server (Port 9000) is single-threaded and runs on the
same thread as Tally's core accounting engine and UI message loop.
Concurrent HTTP requests to Tally trigger:
- Software Exception c00000fd (Stack overflow crash)
- Software Exception c0000005 (Memory Access Violation crash)
- UI freezing / "Not Responding" hangs

This coordinator guarantees that exactly ONE request is sent to Tally at a time,
queuing all callers safely and providing cooperative breathing delays.
"""

import threading
import time

_TALLY_LOCK = threading.RLock()
_COOLDOWN_LOCK = threading.Lock()
_TIMEOUT_COOLDOWNS: dict[tuple[str, int], float] = {}
_LAST_ACTIVE_TARGET: tuple[str, int] | None = None


def get_tally_lock() -> threading.RLock:
    """Returns the shared re-entrant lock for all Tally Prime communications."""
    return _TALLY_LOCK


def _norm_target(host: str, port: int) -> tuple[str, int]:
    clean_host = (host or "127.0.0.1").strip().lower()
    if clean_host == "localhost":
        clean_host = "127.0.0.1"
    return (clean_host, int(port))


def record_active_tally_target(host: str, port: int) -> None:
    """Tracks the most recently used Tally host:port (including auto-discovered ports)."""
    global _LAST_ACTIVE_TARGET
    key = _norm_target(host, port)
    with _COOLDOWN_LOCK:
        _LAST_ACTIVE_TARGET = key


def get_last_active_tally_target() -> tuple[str, int] | None:
    with _COOLDOWN_LOCK:
        return _LAST_ACTIVE_TARGET


def record_tally_timeout(host: str, port: int, cooldown_seconds: float = 90.0) -> None:
    """Marks a Tally host:port in cooldown after a timeout so background polls back off."""
    global _LAST_ACTIVE_TARGET
    key = _norm_target(host, port)
    until = time.monotonic() + max(0.0, float(cooldown_seconds))
    with _COOLDOWN_LOCK:
        _LAST_ACTIVE_TARGET = key
        prev = _TIMEOUT_COOLDOWNS.get(key, 0.0)
        if until > prev:
            _TIMEOUT_COOLDOWNS[key] = until


def clear_tally_cooldown(host: str, port: int) -> None:
    """Clears timeout cooldown once an explicit recovery operation succeeds."""
    key = _norm_target(host, port)
    with _COOLDOWN_LOCK:
        _TIMEOUT_COOLDOWNS.pop(key, None)


def get_tally_cooldown_remaining(host: str, port: int) -> float:
    """Returns remaining cooldown seconds (>0 if Tally recently timed out)."""
    key = _norm_target(host, port)
    now = time.monotonic()
    with _COOLDOWN_LOCK:
        until = _TIMEOUT_COOLDOWNS.get(key)
        if until is None:
            return 0.0
        remaining = until - now
        if remaining <= 0.0:
            _TIMEOUT_COOLDOWNS.pop(key, None)
            return 0.0
        return remaining


def is_tally_in_cooldown(host: str, port: int) -> bool:
    """Returns True while a Tally endpoint is cooling down after a timeout."""
    return get_tally_cooldown_remaining(host, port) > 0.0


def is_any_target_in_cooldown(host: str, port: int) -> bool:
    """Checks cooldown on both (host, port) and the last active auto-discovered target."""
    if is_tally_in_cooldown(host, port):
        return True
    last_target = get_last_active_tally_target()
    if last_target is not None and last_target != _norm_target(host, port):
        return get_tally_cooldown_remaining(last_target[0], last_target[1]) > 0.0
    return False

