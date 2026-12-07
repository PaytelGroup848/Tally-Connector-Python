"""
CtrlBooks - Application Health Monitoring (Pure Cloud Mode)
"""

from typing import Dict, Any
from shared.config import get_settings
from shared.response import success_response
from shared.logging_config import get_logger

logger = get_logger("app.health")


def check_config_health() -> Dict[str, Any]:
    """Validates configuration loaded in memory."""
    try:
        settings = get_settings()
        settings.validate_required()
        return {"status": "healthy", "environment": settings.app_environment.value}
    except Exception as e:
        return {"status": "unhealthy", "error": str(e)}


def get_system_health(request_id: str = "") -> Dict[str, Any]:
    """Aggregates health status of Pure Cloud application components."""
    settings = get_settings()
    config_health = check_config_health()
    is_healthy = config_health.get("status") == "healthy"

    data = {
        "status": "healthy" if is_healthy else "degraded",
        "version": settings.app_version,
        "environment": settings.app_environment.value,
        "components": {
            "application": "healthy",
            "configuration": config_health.get("status"),
            "logging": "healthy",
        },
    }

    return success_response(
        data=data,
        message="Health check completed successfully",
        request_id=request_id,
    )


def get_app_info(request_id: str = "") -> Dict[str, Any]:
    """Returns application metadata and masked runtime configuration."""
    settings = get_settings()
    data = {
        "app_name": settings.app_name,
        "version": settings.app_version,
        "environment": settings.app_environment.value,
        "debug": settings.debug,
        "config": settings.get_masked_dict(),
    }
    return success_response(
        data=data,
        message="Application information retrieved successfully",
        request_id=request_id,
    )
