"""Konstanten und Standardregeln."""

from __future__ import annotations

from typing import Any

DOMAIN = "housekeeping"
PANEL_URL = "housekeeping"
PANEL_ELEMENT = "housekeeping-panel"
STATIC_URL = "/housekeeping_static"
STORAGE_KEY = DOMAIN
STORAGE_VERSION = 1

EVENT_BATTERY_REPLACED = "housekeeping_battery_replaced"

SCAN_MINUTES = 15
SNOOZE_DAYS = 7
LOG_MAX = 200
# Mehr Treffer auf einmal werden nie automatisch behoben
AUTO_LIMIT = 20

SHOW, CLICK, AUTO = "show", "click", "auto"

# Regeltypen, die HA selbst beheben kann
FIXABLE = {"areas", "scenes", "glob"}

# Akkus, die geladen statt gewechselt werden, und Heimspeicher
RECHARGEABLE = [
    "mobile_app", "omnibattery", "fronius", "victron_ble", "bms_ble", "nut", "bosch_ebike",
    "roborock", "mammotion", "sonos", "icloud3", "hass_agent",
]


def default_rules() -> list[dict[str, Any]]:
    return [
        {"id": "bat", "type": "bat", "name": "Leere Batterien", "enabled": True, "mode": SHOW, "red": 5,
         "ignored": list(RECHARGEABLE), "exclude": ["*_soc"], "threshold": 25, "rise": 25},
        {"id": "off", "type": "off", "name": "Geräte offline", "enabled": True, "mode": SHOW, "red": 5,
         "ignored": ["mobile_app", "ibeacon", "bermuda", "private_ble_device"],
         "exclude": ["Port *", "PoE Out*", "SFP*"], "hours": 24},
        {"id": "areas", "type": "areas", "name": "Geräte ohne Bereich", "enabled": True, "mode": CLICK, "red": 0,
         "ignored": ["ibeacon", "music_assistant", "bermuda", "private_ble_device", "mobile_app"],
         "exclude": [], "hide_services": True, "strip": True, "delay": 60},
        {"id": "scenes", "type": "scenes", "name": "Hue-Szenen ohne Bereich", "enabled": True, "mode": CLICK,
         "red": 0, "ignored": [], "exclude": []},
        {"id": "dup", "type": "dup", "name": "Doppelter Bereich in der Entity-ID", "enabled": True, "mode": SHOW,
         "red": 0, "ignored": [], "exclude": []},
    ]


def empty_store() -> dict[str, Any]:
    return {"rules": default_rules(), "state": {}, "log": [], "offline": {}, "batteries": {}, "known": None}
