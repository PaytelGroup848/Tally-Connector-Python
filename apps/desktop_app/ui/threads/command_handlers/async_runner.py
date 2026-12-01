import asyncio
from typing import Any, Callable, Coroutine, TypeVar

T = TypeVar("T")


def run_async_tally_task(
    coro_factory: Callable[[], Coroutine[Any, Any, T]],
    importer_service: Any = None,
) -> T:
    """
    Executes an async Tally coroutine inside an isolated event loop and closes
    only this loop's async HTTP client & async generators before closing the loop.
    """
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro_factory())
    finally:
        try:
            client = getattr(getattr(importer_service, "tally_importer", None), "client", None)
            aclose_fn = getattr(client, "aclose_current_loop", None)
            if callable(aclose_fn):
                loop.run_until_complete(aclose_fn())
        except Exception:
            pass
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception:
            pass
        loop.close()
