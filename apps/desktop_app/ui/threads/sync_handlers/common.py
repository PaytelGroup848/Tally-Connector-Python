"""
Common helper utilities for background sync handlers.
"""


def chunk_list(lst: list, chunk_size: int = 101):
    for i in range(0, len(lst), chunk_size):
        yield lst[i:i + chunk_size]


def safe_bulk_write(col, ops: list, chunk_size: int = 250):
    """Legacy no-op kept for backward import compatibility."""
    return None
