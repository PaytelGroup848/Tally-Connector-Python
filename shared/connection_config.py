"""
CtrlBooks - Connection Configuration Manager
--------------------------------------------
Provides persistent local storage for Tally connection parameters (host, port, sync intervals).
Ensures that custom ODBC ports (e.g. on shared cloud servers with 50+ Tally instances)
are reliably saved across app restarts and strictly honored without unwanted auto-scanning.
"""

import os
import json
import socket
from pathlib import Path
from typing import Dict, Any, Tuple, List, Optional
from shared.logging_config import get_logger

logger = get_logger("shared.connection_config")

from shared.cloud.helpers import _get_writable_data_file

CONFIG_FILE = _get_writable_data_file("connection_config.json")

DEFAULT_CONFIG: Dict[str, Any] = {
    "tally_host": "127.0.0.1",
    "tally_port": 9000,
    "sync_interval_minutes": "5 mins",
    "auto_connect": False,
    "start_with_windows": True,
    "manual_port_default_migrated": True,
}


def is_low_ram_system(threshold_gb: float = 4.5) -> bool:
    """Returns True when total physical RAM is at or below threshold_gb (e.g. 4 GB PCs)."""
    try:
        import psutil
        total_bytes = int(psutil.virtual_memory().total or 0)
        return 0 < total_bytes <= int(threshold_gb * 1024 * 1024 * 1024)
    except Exception:
        return False

def parse_interval_to_ms(interval_val: Any) -> int:
    """
    Parses sync interval settings into milliseconds.
    Supports:
      - 'Real-time', 'Realtime', 'real time' -> 30,000 ms (30s)
      - '1 min', '1 minute', '1', '1m' -> 60,000 ms (1m)
      - '2 mins', '2 min', '2' -> 120,000 ms (2m)
      - '5 mins', '5 min', '5' -> 300,000 ms (5m)
      - '10 mins', '10' -> 600,000 ms (10m)
      - '15 mins', '15' -> 900,000 ms (15m)
      - '30 mins', '30' -> 1,800,000 ms (30m)
      - '1 hour', '1 hr', '60 min' -> 3,600,000 ms (1h)
      - 'Manual', 'off', '0' -> 0 (Disabled)
    """
    if interval_val is None:
        return 1 * 60 * 1000

    clean = str(interval_val).strip().lower()
    if clean in ("0", "manual", "off", "disable", "none") or any(k in clean for k in ("manual", "off", "disable", "none")):
        return 0

    if any(k in clean for k in ("real-time", "realtime", "real time")):
        return 30 * 1000  # 30 seconds

    import re
    if "hour" in clean or "hr" in clean:
        match = re.search(r"(\d+)", clean)
        hours = int(match.group(1)) if match else 1
        return max(1, hours) * 60 * 60 * 1000

    if "sec" in clean:
        match = re.search(r"(\d+)", clean)
        secs = int(match.group(1)) if match else 30
        return max(10, secs) * 1000

    match = re.search(r"(\d+)", clean)
    if match:
        mins = int(match.group(1))
        return max(1, mins) * 60 * 1000

    return 1 * 60 * 1000

def load_connection_config() -> Dict[str, Any]:
    """Loads saved connection config from disk, falling back to defaults."""
    config = dict(DEFAULT_CONFIG)
    if not CONFIG_FILE.exists() and is_low_ram_system():
        config["sync_interval_minutes"] = "15 mins"
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    config.update(data)
                    # One-time migration: switch legacy auto_connect=True configs to Manual default
                    # while preserving saved host, port, and sync interval.
                    if not data.get("manual_port_default_migrated", False):
                        config["auto_connect"] = False
                        config["manual_port_default_migrated"] = True
                        try:
                            with open(CONFIG_FILE, "w", encoding="utf-8") as fw:
                                json.dump(config, fw, indent=2)
                        except Exception:
                            pass
        except Exception as exc:
            logger.warning(f"Failed to read {CONFIG_FILE}: {exc}")

    # Synchronize in-memory settings
    try:
        from shared.config import get_settings
        settings = get_settings()
        port = int(config.get("tally_port", 9000))
        host = str(config.get("tally_host", "127.0.0.1")).strip() or "127.0.0.1"
        settings.tally_port = port
        settings.tally_host = host
    except Exception:
        pass

    return config

def save_connection_config(
    host: Optional[str] = None,
    port: Optional[int] = None,
    sync_interval_minutes: Optional[str] = None,
    auto_connect: Optional[bool] = None,
    start_with_windows: Optional[bool] = None,
) -> bool:
    """Persists connection parameters to disk and updates runtime settings."""
    cfg = load_connection_config()

    if host is not None:
        clean_host = str(host).strip()
        if clean_host.lower() == "localhost":
            clean_host = "127.0.0.1"
        cfg["tally_host"] = clean_host or "127.0.0.1"

    if port is not None:
        try:
            clean_port = int(port)
        except (ValueError, TypeError):
            clean_port = 9000
        cfg["tally_port"] = clean_port

    if sync_interval_minutes is not None:
        cfg["sync_interval_minutes"] = str(sync_interval_minutes).strip() or "1 min"

    if auto_connect is not None:
        cfg["auto_connect"] = bool(auto_connect)

    if start_with_windows is not None:
        cfg["start_with_windows"] = bool(start_with_windows)

    cfg["manual_port_default_migrated"] = True

    try:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        logger.info(f"Saved connection config to {CONFIG_FILE}: host={cfg.get('tally_host')}, port={cfg.get('tally_port')}, sync_interval={cfg.get('sync_interval_minutes')}")
    except Exception as exc:
        logger.error(f"Failed to write connection config: {exc}")
        return False

    # Update in-memory settings singleton
    try:
        from shared.config import get_settings
        settings = get_settings()
        if "tally_port" in cfg:
            settings.tally_port = int(cfg["tally_port"])
        if "tally_host" in cfg:
            settings.tally_host = str(cfg["tally_host"])
    except Exception:
        pass

    return True

def get_configured_port() -> int:
    """Returns currently saved Tally ODBC port."""
    cfg = load_connection_config()
    try:
        return int(cfg.get("tally_port", 9000))
    except Exception:
        return 9000

def get_configured_host() -> str:
    """Returns currently saved Tally host."""
    cfg = load_connection_config()
    return str(cfg.get("tally_host", "127.0.0.1"))

def test_tally_port(host: str = "127.0.0.1", port: Optional[int] = None, timeout: float = 2.0) -> Tuple[bool, List[str], str]:
    """
    Performs direct socket + TDL XML probe against the specified port.
    Returns (is_online, [open_company_names], status_message).
    Strictly verifies that the target responds with genuine Tally Prime XML.
    Explicitly rejects HTML web servers, License Server Gateways (port 9999), and non-Tally services.
    """
    clean_host = (host or "127.0.0.1").strip()
    if clean_host.lower() == "localhost":
        clean_host = "127.0.0.1"

    if port is None:
        return False, [], "No port specified"

    try:
        port_num = int(port)
        if port_num <= 0 or port_num > 65535:
            return False, [], f"Invalid port number: {port}"
    except Exception:
        return False, [], "Invalid port number"

    # 1. Quick TCP socket probe
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(min(timeout, 1.0))
        res = sock.connect_ex((clean_host, port_num))
        sock.close()
        if res != 0:
            return False, [], f"Port {port_num} is not responding (connection refused)"
    except Exception as exc:
        return False, [], f"Socket error: {exc}"

    # 2. TDL XML Collection request (serialized with _TALLY_LOCK so probes never collide with active sync)
    try:
        import httpx
        from apps.backend.adapters.tally.request_builder import build_company_list_xml
        from apps.backend.adapters.tally.response_parser import parse_company_list
        from shared.tally_lock import get_tally_lock

        xml_req = build_company_list_xml()
        lock = get_tally_lock()
        acquired = lock.acquire(timeout=min(max(float(timeout), 0.5), 1.5))
        if not acquired:
            return False, [], f"Port {port_num} is busy with another Tally request"
        try:
            with httpx.Client(timeout=timeout) as probe_client:
                h_res = probe_client.post(
                    f"http://{clean_host}:{port_num}/",
                    content=xml_req,
                    headers={"Content-Type": "text/xml"},
                )
        finally:
            lock.release()
        if h_res.status_code == 200 and h_res.text:
            raw_text = h_res.text.strip()
            lower_text = raw_text.lower()

            # Strictly reject HTML web pages, Tally License Server / Gateway Server responses
            if (
                "<!doctype html" in lower_text
                or "<html" in lower_text
                or "license server is running" in lower_text
                or "gateway release" in lower_text
                or "gateway version" in lower_text
            ):
                return False, [], f"Port {port_num} is a License Gateway/Web Server, not Tally Prime XML server"

            # Must be authentic Tally XML (<ENVELOPE> or <RESPONSE>)
            if "<envelope" in lower_text or "<response" in lower_text:
                try:
                    comp_dicts = parse_company_list(raw_text)
                    names = [c["name"] for c in comp_dicts if c.get("name")]
                    if names:
                        return True, names, f"Connected ({len(names)} companies open)"

                    # Verify it's genuinely valid XML even if no companies are loaded
                    import xml.etree.ElementTree as ET
                    ET.fromstring(raw_text)
                    return True, [], "Tally Prime port open (no company currently loaded)"
                except Exception as parse_ex:
                    return False, [], f"Tally XML parse error: {parse_ex}"

        return False, [], f"Port {port_num} did not return valid Tally Prime XML"
    except Exception as exc:
        return False, [], f"Tally XML probe failed: {exc}"

def is_socket_open(host: str = "127.0.0.1", port: int = 9000, timeout: float = 0.25) -> bool:
    """Fast non-blocking TCP socket check."""
    clean_host = (host or "127.0.0.1").strip()
    if clean_host.lower() == "localhost":
        clean_host = "127.0.0.1"
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        res = sock.connect_ex((clean_host, int(port)))
        sock.close()
        return res == 0
    except Exception:
        return False

def resolve_active_tally_port(
    preferred_port: Optional[Any] = None,
    preferred_host: Optional[str] = None,
    force_auto: bool = False,
) -> Tuple[str, int]:
    """
    Resolves the Tally Prime host and HTTP/XML port.
    
    - Manual Mode (default, auto_connect=False and force_auto=False):
      Strictly honors preferred_port or the user's saved connection_config.json port
      without scanning processes, tally.ini, or switching ports automatically.
    - Auto Mode (auto_connect=True or force_auto=True):
      Dynamically discovers active Tally Prime ports from:
      1. Caller's requested preferred_port (from command payload or UI input)
      2. User's saved connection configuration (connection_config.json)
      3. Active Tally Prime installation's ServerPort from tally.ini
      4. Listening TCP sockets opened by genuine running tally.exe / tallyprime.exe processes
    """
    cfg = load_connection_config()
    cfg_host = (preferred_host or cfg.get("tally_host") or "127.0.0.1").strip()
    if cfg_host.lower() == "localhost":
        cfg_host = "127.0.0.1"

    auto_connect = bool(cfg.get("auto_connect", False))
    candidates: List[int] = []

    # 1. Preferred port from caller (if valid)
    if preferred_port is not None:
        try:
            p = int(preferred_port)
            if p > 0 and p not in candidates:
                candidates.append(p)
        except (ValueError, TypeError):
            pass

    # 2. Configured port saved by user
    cfg_port = None
    raw_cfg_port = cfg.get("tally_port")
    if raw_cfg_port is not None:
        try:
            cp = int(raw_cfg_port)
            if cp > 0:
                cfg_port = cp
                if cp not in candidates:
                    candidates.append(cp)
        except (ValueError, TypeError):
            pass

    # Strict Manual Mode: return user's explicit/saved port immediately without auto-scanning
    if not auto_connect and not force_auto:
        manual_port = candidates[0] if candidates else (cfg_port or 9000)
        return cfg_host, manual_port

    # 3. Dynamic discovery from running Tally processes and tally.ini
    try:
        import psutil
        from pathlib import Path

        AUXILIARY_NAMES = {"tallygatewayserver", "tallylic", "tallyscheduler", "tallydeveloper"}

        tally_exes = set()
        tally_pids = set()

        for proc in psutil.process_iter(["name", "exe", "pid"]):
            try:
                name = (proc.info.get("name") or "").lower()
                # Must be a tally process, but strictly ignore auxiliary servers (gateway, scheduler, license)
                if "tally" in name and not any(aux in name for aux in AUXILIARY_NAMES):
                    pid = proc.info.get("pid")
                    exe = proc.info.get("exe")
                    if pid:
                        tally_pids.add(pid)
                    if exe:
                        tally_exes.add(exe)
            except Exception:
                continue

        # 3a. Read ServerPort dynamically from tally.ini in each Tally install directory
        for exe_path in tally_exes:
            try:
                ini_file = Path(exe_path).parent / "tally.ini"
                if ini_file.exists():
                    for line in ini_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                        clean_l = line.strip().lower()
                        if clean_l.startswith("serverport="):
                            val = clean_l.split("=", 1)[1].strip()
                            if val.isdigit():
                                port_val = int(val)
                                if port_val > 0 and port_val not in candidates:
                                    candidates.append(port_val)
            except Exception:
                pass

        # 3b. Discover listening ports of genuine tally processes
        if tally_pids:
            try:
                for conn in psutil.net_connections(kind="inet"):
                    if conn.pid in tally_pids and conn.status == "LISTEN" and conn.laddr:
                        lp = conn.laddr.port
                        if lp > 0 and lp not in candidates:
                            candidates.append(lp)
            except Exception:
                pass
    except Exception as exc:
        logger.debug(f"Dynamic Tally process discovery notice: {exc}")

    # 4. Probe candidates to find active Tally Prime XML server
    verified_fallback_port: Optional[int] = None

    for p in candidates:
        if is_socket_open(cfg_host, p):
            ok, comps, _ = test_tally_port(cfg_host, p, timeout=2.5)
            if ok:
                try:
                    from shared.tally_lock import record_active_tally_target
                    record_active_tally_target(cfg_host, p)
                except Exception:
                    pass
                if comps:
                    logger.info(f"Dynamically discovered active Tally Prime on port {p} ({len(comps)} companies open: {comps})")
                    try:
                        save_connection_config(host=cfg_host, port=p)
                    except Exception:
                        pass
                    return cfg_host, p
                elif verified_fallback_port is None:
                    verified_fallback_port = p

    if verified_fallback_port is not None:
        try:
            from shared.tally_lock import record_active_tally_target
            record_active_tally_target(cfg_host, verified_fallback_port)
        except Exception:
            pass
        return cfg_host, verified_fallback_port

    # If no candidate responded with verified XML, return user's configured/preferred port safely
    fallback = candidates[0] if candidates else (cfg_port or 9000)
    return cfg_host, fallback


