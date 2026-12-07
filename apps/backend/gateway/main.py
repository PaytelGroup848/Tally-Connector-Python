"""
CtrlBooks - API & OTA Distribution Gateway (Port 8000, Pure Cloud / DB-Free)
"""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse

from shared.logging_config import setup_logging, get_logger
from shared.exceptions import register_exception_handlers
from shared.middleware import add_request_id_middleware
from shared.lifecycle import ApplicationLifecycle
from shared.health import get_system_health, get_app_info

setup_logging("api_gateway")
logger = get_logger("app.gateway")
lifecycle = ApplicationLifecycle("api_gateway")

_http_client: Optional[httpx.AsyncClient] = None


def get_gateway_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            timeout=20.0,
            limits=httpx.Limits(max_keepalive_connections=50, max_connections=100, keepalive_expiry=30.0),
        )
    return _http_client


@asynccontextmanager
async def lifespan(app: FastAPI):
    lifecycle.startup()
    get_gateway_http_client()
    yield
    global _http_client
    if _http_client and not _http_client.is_closed:
        await _http_client.aclose()
        _http_client = None
    lifecycle.shutdown()


class SelectiveGZipMiddleware(GZipMiddleware):
    """Applies GZip compression to API responses while skipping /downloads binaries so Content-Length stays intact."""

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and str(scope.get("path", "")).startswith("/downloads"):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


app = FastAPI(
    title="CtrlBooks OTA & Connector Gateway",
    description="Lightweight Pure Cloud OTA update & installer distribution server",
    lifespan=lifespan,
)

app.add_middleware(SelectiveGZipMiddleware, minimum_size=1000)
add_request_id_middleware(app)
register_exception_handlers(app)


@app.get("/version")
@app.get("/api/version")
async def get_public_version(request: Request = None):
    import json

    v_file = Path("version.json")
    if v_file.exists():
        try:
            with open(v_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    data["success"] = True
                    return data
        except Exception:
            pass

    from shared.config import get_settings

    settings = get_settings()
    curr_ver = settings.app_version
    base_url = str(request.base_url).rstrip("/") if request else settings.cloud_api_url.rstrip("/")
    dl_url = f"{base_url}/downloads/CtrlBooks_Setup_v{curr_ver}.exe"
    return {
        "success": True,
        "version": curr_ver,
        "latestVersion": curr_ver,
        "latest_version": curr_ver,
        "minVersion": "1.0.0",
        "releaseNotes": "CtrlBooks Pure Cloud Release",
        "downloadUrl": dl_url,
        "download_url": dl_url,
        "mandatory": False,
    }


_dl_dir = Path("dist")
if not _dl_dir.exists():
    _dl_dir = Path("downloads")
_dl_dir.mkdir(parents=True, exist_ok=True)
_ALLOWED_DOWNLOAD_EXTS = {".exe", ".msi", ".zip"}


@app.get("/downloads/{filename}")
async def download_installer(filename: str):
    """Serves only top-level release installer binaries, blocking internal/config files."""
    if not filename or Path(filename).name != filename or ".." in filename:
        raise HTTPException(status_code=404, detail="File not found")
    base_dir = _dl_dir.resolve()
    target = (base_dir / filename).resolve()
    if target.parent != base_dir or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    if target.suffix.lower() not in _ALLOWED_DOWNLOAD_EXTS:
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path=target, filename=target.name, media_type="application/octet-stream")


@app.get("/health")
@app.get("/api/health")
async def gateway_health(request: Request):
    """Returns Gateway status and Pure Cloud foundation health."""
    req_id = getattr(request.state, "request_id", "")
    foundation_health = get_system_health(req_id)
    data = foundation_health.get("data", {})
    data["gateway"] = "online"
    foundation_health["data"] = data
    return foundation_health


@app.get("/api/app/info")
async def app_info_endpoint(request: Request):
    """Returns real application information and masked configuration state."""
    req_id = getattr(request.state, "request_id", "")
    return get_app_info(req_id)
