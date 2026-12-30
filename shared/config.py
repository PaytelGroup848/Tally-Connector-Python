
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Set
from shared.constants import APP_NAME, APP_VERSION, Environment

SENSITIVE_KEYS: Set[str] = {
    "JWT_SECRET",
    "OTP_PROVIDER_KEY",
    "RESEND_API_KEY",
    "DATABASE_URL",
    "SECRET_KEY",
    "PASSWORD",
    "API_KEY",
    "TOKEN",
}

def parse_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    return str(val).strip().lower() in ("true", "1", "t", "yes", "y")

def load_env_file(filepath: Path) -> None:
    """Reads simple .env file into os.environ if file exists and env var is not already set."""
    if not filepath.exists():
        return
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip("'").strip('"')
            if key and key not in os.environ:
                os.environ[key] = val

@dataclass
class Settings:
    app_name: str = APP_NAME
    app_version: str = APP_VERSION
    app_environment: Environment = Environment.DEVELOPMENT
    debug: bool = True
    log_level: str = "INFO"
    host: str = "127.0.0.1"
    port: int = 8000

    log_dir: str = "logs"
    log_max_bytes: int = 10 * 1024 * 1024
    log_backup_count: int = 5

    tally_host: str = "127.0.0.1"
    tally_port: int = 9000

    cloud_api_base_url: str = "https://connector.cloudata.in/api/connector"
    gateway_url: str = "http://127.0.0.1:8000"
    web_portal_url: str = "https://ctrlbooks.com"

    jwt_secret: Optional[str] = None
    otp_provider_key: Optional[str] = None
    resend_api_key: Optional[str] = None
    sync_worker_count: int = 2

    @property
    def cloud_api_url(self) -> str:
        """Returns the cloud API URL, prioritizing environment variable CLOUD_API_URL or cloud_api_base_url."""
        return os.getenv("CLOUD_API_URL", self.cloud_api_base_url)

    @classmethod
    def load_from_env(cls, env_path: Optional[Path] = None) -> "Settings":
        """Loads configuration from environment variables and optional .env file."""
        if env_path is None:
            env_path = Path(__file__).resolve().parents[1] / ".env"
        load_env_file(env_path)

        default_env = Environment.PRODUCTION.value if getattr(sys, "frozen", False) else Environment.DEVELOPMENT.value
        app_env_str = os.getenv("APP_ENVIRONMENT", default_env).lower()
        try:
            env_mode = Environment(app_env_str)
        except ValueError:
            env_mode = Environment.DEVELOPMENT

        debug_val = parse_bool(os.getenv("DEBUG"), default=(env_mode == Environment.DEVELOPMENT))
        if env_mode == Environment.PRODUCTION:
            debug_val = False

        log_lvl = os.getenv("LOG_LEVEL", "INFO" if env_mode == Environment.DEVELOPMENT else "WARNING").upper()

        return cls(
            app_name=os.getenv("APP_NAME", APP_NAME),
            app_version=APP_VERSION,
            app_environment=env_mode,
            debug=debug_val,
            log_level=log_lvl,
            host=os.getenv("HOST", os.getenv("CTRLBOOKS_HOST", "127.0.0.1")),
            port=int(os.getenv("PORT", os.getenv("CTRLBOOKS_GATEWAY_PORT", "8000"))),
            log_dir=os.getenv("LOG_DIR", "logs"),
            log_max_bytes=int(os.getenv("LOG_MAX_BYTES", "10485760")),
            log_backup_count=int(os.getenv("LOG_BACKUP_COUNT", "5")),
            tally_host=os.getenv("CTRLBOOKS_TALLY_HOST", "127.0.0.1"),
            tally_port=int(os.getenv("CTRLBOOKS_TALLY_PORT", "9000")),
            cloud_api_base_url=os.getenv("CLOUD_API_BASE_URL", os.getenv("CTRLBOOKS_CLOUD_API_URL", "https://connector.cloudata.in/api/connector")),
            gateway_url=os.getenv("CTRLBOOKS_GATEWAY_URL", f"http://{os.getenv('HOST', '127.0.0.1')}:{os.getenv('PORT', '8000')}"),
            web_portal_url=os.getenv("CTRLBOOKS_WEB_PORTAL_URL", "https://ctrlbooks.com"),
            jwt_secret=os.getenv("JWT_SECRET"),
            otp_provider_key=os.getenv("OTP_PROVIDER_KEY"),
            sync_worker_count=int(os.getenv("SYNC_WORKER_COUNT", "2")),
        )

    def validate_required(self) -> None:
        """Validates that required settings exist and are valid."""
        if not self.app_name:
            raise ValueError("APP_NAME configuration must not be empty.")
        if self.port < 1 or self.port > 65535:
            raise ValueError(f"Invalid PORT value: {self.port}")

    def model_dump(self, mode: Optional[str] = None) -> Dict[str, Any]:
        """Serializes settings to a plain JSON-safe dictionary without requiring Pydantic."""
        raw = asdict(self)
        if mode == "json":
            for k, v in list(raw.items()):
                if isinstance(v, Environment):
                    raw[k] = v.value
        return raw

    def get_masked_dict(self) -> Dict[str, Any]:
        """Returns a copy of the settings dictionary with sensitive values masked."""
        raw = self.model_dump(mode="json")
        masked = {}
        for key, val in raw.items():
            if any(s.lower() in key.lower() for s in SENSITIVE_KEYS) and val is not None:
                masked[key] = "****"
            else:
                masked[key] = val
        return masked

_settings: Optional[Settings] = None

def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings.load_from_env()
        _settings.validate_required()
    return _settings

def reset_settings() -> None:
    """Resets the singleton instance (useful for unit testing)."""
    global _settings
    _settings = None
    
