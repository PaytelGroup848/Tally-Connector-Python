"""Safe garbage collection and Windows working-set memory trimming helpers."""

import gc
import sys


def trim_process_memory(empty_working_set: bool = True) -> None:
    """Runs Python GC and politely asks Windows to trim unused working-set pages on higher-RAM systems."""
    try:
        gc.collect()
    except Exception:
        pass

    if not empty_working_set or sys.platform != "win32":
        return

    try:
        from shared.connection_config import is_low_ram_system
        if is_low_ram_system():
            return
    except Exception:
        pass

    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        handle = kernel32.GetCurrentProcess()

        psapi = ctypes.windll.psapi
        psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        psapi.EmptyWorkingSet.restype = wintypes.BOOL
        if not psapi.EmptyWorkingSet(handle):
            kernel32.SetProcessWorkingSetSize.argtypes = [wintypes.HANDLE, ctypes.c_size_t, ctypes.c_size_t]
            kernel32.SetProcessWorkingSetSize.restype = wintypes.BOOL
            kernel32.SetProcessWorkingSetSize(handle, ctypes.c_size_t(-1), ctypes.c_size_t(-1))
    except Exception:
        pass
