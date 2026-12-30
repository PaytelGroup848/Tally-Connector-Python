

import httpx
import time
import asyncio
import threading
import weakref
from typing import Tuple, Optional, Dict, Any
from shared.exceptions import ValidationError
from shared.logging_config import get_logger

logger = get_logger("app.adapters.tally.client")

class TallyClient:
    def __init__(self, connect_timeout: float = 10.0, read_timeout: float = 60.0):
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self._limits = httpx.Limits(max_keepalive_connections=50, max_connections=100, keepalive_expiry=60.0)
        self._client: Optional[httpx.Client] = None
        self._async_client: Optional[httpx.AsyncClient] = None
        self._locks: Dict[str, asyncio.Lock] = {}
        self._state_lock = threading.Lock()
        self._loop_clients: Dict[int, Tuple[Optional[weakref.ReferenceType[Any]], httpx.AsyncClient]] = {}
        self._loop_locks: Dict[int, Tuple[Optional[weakref.ReferenceType[Any]], Dict[str, asyncio.Lock]]] = {}

    @staticmethod
    def _is_dead_loop_ref(lref: Optional[weakref.ReferenceType[Any]]) -> bool:
        if lref is None:
            return False
        loop_obj = lref()
        return loop_obj is None or loop_obj.is_closed()

    def _prune_closed_loops_locked(self) -> None:
        dead_client_keys = [
            lid for lid, (lref, _) in self._loop_clients.items()
            if self._is_dead_loop_ref(lref)
        ]
        for lid in dead_client_keys:
            self._loop_clients.pop(lid, None)

        dead_lock_keys = [
            lid for lid, (lref, _) in self._loop_locks.items()
            if self._is_dead_loop_ref(lref)
        ]
        for lid in dead_lock_keys:
            self._loop_locks.pop(lid, None)

    @staticmethod
    def _make_loop_ref(loop: asyncio.AbstractEventLoop) -> Optional[weakref.ReferenceType[Any]]:
        try:
            return weakref.ref(loop)
        except TypeError:
            return None

    def get_lock(self, host: str, port: int, company_name: Optional[str] = None) -> asyncio.Lock:
        """Returns an asyncio.Lock scoped to the current running event loop and Tally target."""
        key = f"{host}:{port}:{company_name or 'GLOBAL'}"
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if key not in self._locks:
                self._locks[key] = asyncio.Lock()
            return self._locks[key]

        lid = id(loop)
        with self._state_lock:
            self._prune_closed_loops_locked()
            entry = self._loop_locks.get(lid)
            if entry is None or (entry[0] is not None and entry[0]() is not loop):
                loop_locks: Dict[str, asyncio.Lock] = {}
                self._loop_locks[lid] = (self._make_loop_ref(loop), loop_locks)
            else:
                loop_locks = entry[1]
            if key not in loop_locks:
                loop_locks[key] = asyncio.Lock()
            return loop_locks[key]

    def _get_client(self, timeout_config: httpx.Timeout) -> httpx.Client:
        if self._client is None or self._client.is_closed:
            self._client = httpx.Client(timeout=timeout_config, limits=self._limits)
        return self._client

    def _get_async_client(self, timeout_config: httpx.Timeout) -> httpx.AsyncClient:
        """Returns an httpx.AsyncClient bound strictly to the active running event loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if self._async_client is None or self._async_client.is_closed:
                self._async_client = httpx.AsyncClient(timeout=timeout_config, limits=self._limits)
            return self._async_client

        lid = id(loop)
        with self._state_lock:
            self._prune_closed_loops_locked()
            entry = self._loop_clients.get(lid)
            if entry is not None:
                lref, client = entry
                same_loop = (lref is None) or (lref() is loop)
                if same_loop and not loop.is_closed() and not client.is_closed:
                    return client
            client = httpx.AsyncClient(timeout=timeout_config, limits=self._limits)
            self._loop_clients[lid] = (self._make_loop_ref(loop), client)
            self._async_client = client
            return client

    def close(self):
        if self._client and not self._client.is_closed:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None

    async def aclose(self):
        with self._state_lock:
            clients = [c for _, c in self._loop_clients.values()]
            self._loop_clients.clear()
            self._loop_locks.clear()
        if self._async_client and self._async_client not in clients:
            clients.append(self._async_client)
        try:
            curr_loop = asyncio.get_running_loop()
        except RuntimeError:
            curr_loop = None
        for c in clients:
            if c and not c.is_closed:
                try:
                    await c.aclose()
                except Exception:
                    pass
        if curr_loop is not None:
            self._async_client = None

    async def aclose_current_loop(self, clear_locks: bool = True):
        """Closes only the AsyncClient (and optionally locks) associated with the currently running event loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        lid = id(loop)
        with self._state_lock:
            entry = self._loop_clients.pop(lid, None)
            if clear_locks:
                self._loop_locks.pop(lid, None)
        if entry is not None:
            client = entry[1]
            if client and not client.is_closed:
                try:
                    await client.aclose()
                except Exception:
                    pass

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def validate_host_and_port(self, host: str, port: int) -> Tuple[str, int]:
        clean_host = (host or "").strip()
        if not clean_host or "://" in clean_host or "/" in clean_host or " " in clean_host:
            raise ValidationError(f"Invalid host '{clean_host}'. Provide only IP address or domain name.")
        try:
            clean_port = int(port)
            if clean_port < 1 or clean_port > 65535:
                raise ValidationError(f"Tally port '{port}' out of valid range (1-65535).")
        except ValueError:
            raise ValidationError(f"Invalid Tally port '{port}'.")
        return clean_host, clean_port

    async def send_xml_request_async(
        self,
        host: str,
        port: int,
        xml_content: str,
        timeout: Optional[float] = None,
        serialize_company: Optional[str] = None,
        clear_cooldown_on_success: bool = False,
    ) -> Tuple[bool, int, str, Optional[str]]:
        c_host, c_port = self.validate_host_and_port(host, port)
        url = f"http://{c_host}:{c_port}/"
        req_timeout = timeout or self.read_timeout
        timeout_config = httpx.Timeout(req_timeout, connect=self.connect_timeout)

        lock = self.get_lock(c_host, c_port, serialize_company)

        async def _execute():
            from shared.tally_lock import clear_tally_cooldown, get_tally_lock, record_active_tally_target, record_tally_timeout
            record_active_tally_target(c_host, c_port)
            max_attempts = 3
            last_error = None

            for attempt in range(1, max_attempts + 1):
                try:
                    start_time = time.perf_counter()
                    with get_tally_lock():
                        client = self._get_async_client(timeout_config)
                        response = await client.post(url, content=xml_content, headers={"Content-Type": "text/xml"}, timeout=timeout_config)

                    elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
                    logger.info(f"Tally XML request to {url} succeeded HTTP {response.status_code} ({elapsed_ms}ms)")

                    # Give Tally's single-threaded UI loop brief breathing room between sequential requests
                    await asyncio.sleep(0.03)
                    if response.status_code == 200:
                        if clear_cooldown_on_success:
                            clear_tally_cooldown(c_host, c_port)
                        return True, 200, response.text, None
                    return False, response.status_code, response.text, f"HTTP {response.status_code}"

                except httpx.ConnectError:
                    last_error = f"Unable to connect to Tally Prime at {url}. Ensure Tally Prime is running."
                except httpx.TimeoutException:
                    last_error = f"Connection timeout ({req_timeout}s) waiting for Tally Prime response at {url}."
                    record_tally_timeout(c_host, c_port, cooldown_seconds=90.0)
                    # Never retry a slow query on timeout: Tally is still computing it on its UI thread
                    break
                except Exception as exc:
                    last_error = f"Network error communicating with Tally: {exc}"
                    await self.aclose_current_loop(clear_locks=False)

                if attempt < max_attempts:
                    await asyncio.sleep(0.5 * (2 ** (attempt - 1)))

            logger.warning(f"Tally XML async request failed ({url}): {last_error}")
            return False, 0, "", last_error or "Tally server unreachable"

        if lock:
            async with lock:
                return await _execute()
        return await _execute()

    def send_xml_request(
        self,
        host: str,
        port: int,
        xml_content: str,
        timeout: Optional[float] = None,
        clear_cooldown_on_success: bool = False,
    ) -> Tuple[bool, int, str, Optional[str]]:
        from shared.tally_lock import clear_tally_cooldown, get_tally_lock, record_active_tally_target, record_tally_timeout
        c_host, c_port = self.validate_host_and_port(host, port)
        record_active_tally_target(c_host, c_port)
        url = f"http://{c_host}:{c_port}/"
        req_timeout = timeout or self.read_timeout
        timeout_config = httpx.Timeout(req_timeout, connect=self.connect_timeout)

        max_attempts = 3
        last_error = None
        result = None

        for attempt in range(1, max_attempts + 1):
            try:
                start_time = time.perf_counter()
                with get_tally_lock():
                    client = self._get_client(timeout_config)
                    response = client.post(url, content=xml_content, headers={"Content-Type": "text/xml"}, timeout=timeout_config)

                elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
                logger.info(f"Tally XML request to {url} succeeded HTTP {response.status_code} ({elapsed_ms}ms)")

                if response.status_code == 200:
                    if clear_cooldown_on_success:
                        clear_tally_cooldown(c_host, c_port)
                    result = (True, 200, response.text, None)
                else:
                    result = (False, response.status_code, response.text, f"HTTP {response.status_code}")
                break

            except httpx.ConnectError:
                last_error = f"Unable to connect to Tally Prime at {url}. Ensure Tally Prime is running."
            except httpx.TimeoutException:
                last_error = f"Connection timeout ({req_timeout}s) waiting for Tally Prime response at {url}."
                record_tally_timeout(c_host, c_port, cooldown_seconds=90.0)
                # Never retry a slow query on timeout: Tally is still computing it on its UI thread
                break
            except Exception as exc:
                last_error = f"Network error communicating with Tally: {exc}"

            if attempt < max_attempts:
                # Release _TALLY_LOCK before sleeping so other callers are not starved during backoff
                time.sleep(0.5 * (2 ** (attempt - 1)))

        if result is not None:
            time.sleep(0.03)
            return result

        logger.warning(f"Tally XML request failed ({url}): {last_error}")
        return False, 0, "", last_error or "Tally server unreachable"

