"""Settings routes (``/api/v1/settings``, admin scope only).

Only an allow-list of non-secret settings is read or written: credentials
(``auth_username``, ``auth_password_hash``), API keys and the storage secret
never appear here. Writes go through the config managers, which record the
change in the history.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Dict, Optional

from fastapi import Depends

from src.api.auth import require_scope
from src.api.common import _io_bound, bad_request, make_router
from src.api.models import (
    AppSettings,
    AppSettingsUpdate,
    ScannerSettings,
    ScannerSettingsUpdate,
    SettingsResponse,
)
from src.core import config as app_config_module
from src.core import config_manager as scanner_config_module
from src.core.file_locks import lock_for
from src.services.backup_service import app_version

router = make_router("settings")
router.dependencies.append(Depends(require_scope("admin")))

APP_KEYS = tuple(AppSettings.model_fields)
SCANNER_KEYS = tuple(ScannerSettings.model_fields)


def _app_settings() -> AppSettings:
    manager = app_config_module.config_manager
    with manager._lock:
        config = dict(manager.config)
    defaults = AppSettings()
    values = {key: config.get(key, getattr(defaults, key)) for key in APP_KEYS}
    try:
        return AppSettings(**values)
    except ValueError:
        # A hand-edited value out of range: report the defaults for broken keys.
        valid = {}
        for key, value in values.items():
            try:
                AppSettings(**{key: value})
                valid[key] = value
            except ValueError:
                pass
        return AppSettings(**valid)


def _scanner_settings() -> ScannerSettings:
    config = scanner_config_module.load_config()
    values = {key: config[key] for key in SCANNER_KEYS if key in config}
    try:
        return ScannerSettings(**values)
    except ValueError:
        return ScannerSettings(**{k: v for k, v in values.items() if _scanner_valid(k, v)})


def _scanner_valid(key: str, value: Any) -> bool:
    try:
        ScannerSettings(**{key: value})
        return True
    except ValueError:
        return False


@lru_cache
def _version() -> Optional[str]:
    version = app_version()
    return None if version == "unknown" else version


def _settings() -> SettingsResponse:
    return SettingsResponse(app=_app_settings(), scanner=_scanner_settings(), version=_version())


@router.get("/settings", response_model=SettingsResponse)
async def get_settings() -> SettingsResponse:
    """Application and scanner settings (no credentials or secrets)."""
    return await _io_bound(_settings)


def _update_app(changes: Dict[str, Any]) -> None:
    manager = app_config_module.config_manager
    with manager._lock:
        manager.config.update(changes)
        manager.save_config()


def _update_scanner(changes: Dict[str, Any]) -> None:
    path = scanner_config_module.CONFIG_PATH
    with lock_for(path):
        config = scanner_config_module.load_config()
        config.update(changes)
        scanner_config_module.save_config(config)


@router.patch("/settings/app", response_model=SettingsResponse)
async def update_app_settings(request: AppSettingsUpdate) -> SettingsResponse:
    changes = {key: value for key, value in request.model_dump(exclude_unset=True).items() if value is not None}
    if not changes:
        raise bad_request("No changes given")
    await _io_bound(_update_app, changes)
    return await _io_bound(_settings)


@router.patch("/settings/scanner", response_model=SettingsResponse)
async def update_scanner_settings(request: ScannerSettingsUpdate) -> SettingsResponse:
    changes = {key: value for key, value in request.model_dump(exclude_unset=True).items() if value is not None}
    if not changes:
        raise bad_request("No changes given")
    await _io_bound(_update_scanner, changes)
    return await _io_bound(_settings)
