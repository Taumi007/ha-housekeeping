"""Housekeeping: Aufräum-Aufgaben nach eigenen Regeln finden und beheben – mit eigenem Panel."""

from __future__ import annotations

import hashlib
from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, PANEL_ELEMENT, PANEL_URL, STATIC_URL, STORAGE_KEY, STORAGE_VERSION, empty_store
from .manager import Manager
from .websocket import async_register_commands

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
FRONTEND_DIR = Path(__file__).parent / "frontend"

type HousekeepingConfigEntry = ConfigEntry[Manager]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_register_commands(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: HousekeepingConfigEntry) -> bool:
    store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
    data = {**empty_store(), **(await store.async_load() or {})}
    entry.runtime_data = Manager(hass, store, data)
    entry.runtime_data.start()
    await _register_panel(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HousekeepingConfigEntry) -> bool:
    await entry.runtime_data.stop()
    frontend.async_remove_panel(hass, PANEL_URL)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: HousekeepingConfigEntry) -> None:
    await Store(hass, STORAGE_VERSION, STORAGE_KEY).async_remove()


async def _register_panel(hass: HomeAssistant) -> None:
    flags = hass.data.setdefault(DOMAIN, {})
    if "base" not in flags:
        # Prüfsumme im Pfad, damit Browser nach einem Update neu laden
        digest = await hass.async_add_executor_job(
            lambda: hashlib.sha1(b"".join(p.read_bytes() for p in sorted(FRONTEND_DIR.glob("*.js")))).hexdigest()[:10])
        base = f"{STATIC_URL}/{digest}"
        await hass.http.async_register_static_paths([StaticPathConfig(base, str(FRONTEND_DIR), False)])
        flags["base"] = base
    await panel_custom.async_register_panel(
        hass, webcomponent_name=PANEL_ELEMENT, frontend_url_path=PANEL_URL,
        module_url=f"{flags['base']}/housekeeping-panel.js", sidebar_title="Housekeeping",
        sidebar_icon="mdi:broom", require_admin=True, config={})
