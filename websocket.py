"""WebSocket-Befehle für das Panel (nur Admins)."""

from __future__ import annotations

from functools import wraps
import time
import uuid

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.loader import async_get_integrations

from .const import AUTO, CLICK, DOMAIN, FIXABLE, SHOW
from .engine import valid_glob
from .manager import Manager

MAX_PREVIEW = 100

RULE = vol.Schema({
    vol.Optional("id"): vol.Any(str, None),
    vol.Required("type"): vol.In(["areas", "scenes", "dup", "off", "bat", "glob"]),
    vol.Required("name"): vol.All(str, vol.Strip, vol.Length(min=1, max=80)),
    vol.Required("enabled"): bool,
    vol.Required("mode"): vol.In([SHOW, CLICK, AUTO]),
    vol.Required("red"): vol.All(int, vol.Range(0, 1000)),
    vol.Required("ignored"): [str],
    vol.Required("exclude"): [str],
    vol.Optional("threshold"): vol.All(int, vol.Range(1, 99)),
    vol.Optional("rise"): vol.All(int, vol.Range(10, 80)),
    vol.Optional("hours"): vol.All(int, vol.Range(1, 8760)),
    vol.Optional("hide_services"): bool,
    vol.Optional("strip"): bool,
    vol.Optional("delay"): vol.All(int, vol.Range(0, 10080)),
    vol.Optional("patterns"): [str],
    vol.Optional("want"): vol.In(["disabled", "enabled"]),
})


def _command(schema: dict):
    """Admin-Befehl mit geladenem Manager; Fehler gehen als Text ans Panel."""
    def deco(func):
        @websocket_api.require_admin
        @websocket_api.websocket_command(schema)
        @callback
        @wraps(func)
        def inner(hass: HomeAssistant, connection, msg) -> None:
            entries = hass.config_entries.async_loaded_entries(DOMAIN)
            if not entries:
                connection.send_error(msg["id"], "not_loaded", "Housekeeping ist nicht geladen")
                return
            try:
                connection.send_result(msg["id"], func(hass, entries[0].runtime_data, msg))
            except HomeAssistantError as err:
                connection.send_error(msg["id"], "failed", str(err))
        return inner
    return deco


@callback
def async_register_commands(hass: HomeAssistant) -> None:
    for command in (ws_get, ws_scan, ws_save_rule, ws_delete_rule, ws_preview, ws_fix, ws_status, ws_undo, ws_answer,
                    ws_glob, ws_battery, ws_subscribe, ws_names):
        websocket_api.async_register_command(hass, command)


@_command({vol.Required("type"): "housekeeping/get"})
def ws_get(hass: HomeAssistant, m: Manager, msg):
    from homeassistant.helpers import area_registry as ar

    asked = m.new_domains()
    rules = []
    for rule in m.data["rules"]:
        res = m.results.get(rule["id"], {"hits": [], "domains": {}})
        rules.append({**rule, "paused": rule["id"] in m.paused, "fixable": rule["type"] in FIXABLE,
                      "hits": [{**h, "st": m.status(rule["id"], h["key"])} for h in res["hits"]
                               if rule["type"] != "areas" or h["domain"] not in asked]})
    bats = []
    for key, bat in m.battery_list.items():
        rec = m.data["batteries"].get(key, {})
        bats.append({**{k: bat[k] for k in ("key", "name", "entity_id", "device_id", "area_name", "domain", "binary", "warn")},
                     "level": bat["value"] if bat["value"] is not None else rec.get("last"),
                     "online": bat["value"] is not None, "since": rec.get("since"), "events": rec.get("events", [])})
    return {
        "rules": rules, "new": asked, "log": m.data["log"][:100], "batteries": bats, "last_scan": m.last_scan,
        "areas": sorted(({"id": a.id, "name": a.name} for a in ar.async_get(hass).async_list_areas()),
                        key=lambda a: a["name"].casefold()),
    }


@_command({vol.Required("type"): "housekeeping/scan"})
def ws_scan(hass, m: Manager, msg):
    m.scan()


@_command({vol.Required("type"): "housekeeping/save_rule", vol.Required("rule"): RULE})
def ws_save_rule(hass, m: Manager, msg):
    rule = _checked(msg["rule"])
    rules = m.data["rules"]
    index = next((i for i, r in enumerate(rules) if r["id"] == rule.get("id")), None)
    if index is not None:
        if rules[index]["type"] != rule["type"]:
            raise HomeAssistantError("Der Regeltyp lässt sich nicht ändern")
        rules[index] = {**rules[index], **rule}
    elif rule["type"] != "glob":
        raise HomeAssistantError("Neue Regeln gibt es nur für Entity-Muster")
    else:
        rule["id"] = uuid.uuid4().hex[:12]
        rules.append(rule)
    m.scan()
    return rule["id"]


def _checked(rule: dict) -> dict:
    if rule["type"] not in FIXABLE:
        rule["mode"] = SHOW
    if rule["type"] == "glob":
        rule["patterns"] = [p.strip() for p in rule.get("patterns", []) if p.strip()]
        if not rule["patterns"]:
            raise HomeAssistantError("Bitte mindestens ein Muster angeben")
        for pattern in rule["patterns"]:
            if not valid_glob(pattern):
                raise HomeAssistantError(f"„{pattern}“ ist zu allgemein (mindestens drei feste Zeichen)")
    return rule


@_command({vol.Required("type"): "housekeeping/delete_rule", vol.Required("rule_id"): str})
def ws_delete_rule(hass, m: Manager, msg):
    if m.rule(msg["rule_id"])["type"] != "glob":
        raise HomeAssistantError("Eingebaute Regeln lassen sich nur ausschalten")
    m.data["rules"] = [r for r in m.data["rules"] if r["id"] != msg["rule_id"]]
    m.data["state"] = {k: v for k, v in m.data["state"].items() if not k.startswith(f"{msg['rule_id']}:")}
    m.scan()


@_command({vol.Required("type"): "housekeeping/preview", vol.Required("rule"): RULE})
def ws_preview(hass, m: Manager, msg):
    res = m.preview(msg["rule"])
    rid = msg["rule"].get("id") or ""
    hits = [h for h in res["hits"] if m.status(rid, h["key"]) == "open"]
    return {"count": len(hits), "names": [h["name"] for h in hits[:MAX_PREVIEW]], "domains": res["domains"]}


@_command({vol.Required("type"): "housekeeping/fix", vol.Required("rule_id"): str,
           vol.Required("items"): [{vol.Required("key"): str, vol.Optional("area_id"): vol.Any(str, None),
                                    vol.Optional("name"): vol.All(str, vol.Length(max=120))}]})
def ws_fix(hass, m: Manager, msg):
    return m.fix(msg["rule_id"], msg["items"])


@_command({vol.Required("type"): "housekeeping/status", vol.Required("rule_id"): str, vol.Required("keys"): [str],
           vol.Required("status"): vol.In(["open", "later", "ignored"])})
def ws_status(hass, m: Manager, msg):
    m.set_status(msg["rule_id"], msg["keys"], msg["status"])


@_command({vol.Required("type"): "housekeeping/undo", vol.Required("log_id"): str})
def ws_undo(hass, m: Manager, msg):
    return m.undo(msg["log_id"])


@_command({vol.Required("type"): "housekeeping/answer", vol.Required("domain"): str, vol.Required("ignore"): bool})
def ws_answer(hass, m: Manager, msg):
    m.data["known"] = sorted({*(m.data["known"] or []), msg["domain"]})
    rule = m.rule("areas")
    if msg["ignore"] and msg["domain"] not in rule["ignored"]:
        rule["ignored"].append(msg["domain"])
    m.scan()


@_command({vol.Required("type"): "housekeeping/glob", vol.Required("pattern"): str, vol.Required("disable"): bool,
           vol.Optional("run"): bool, vol.Optional("expected"): int})
def ws_glob(hass, m: Manager, msg):
    pattern = msg["pattern"].strip()
    if not valid_glob(pattern):
        return {"count": 0, "names": [], "invalid": True}
    if msg.get("run"):
        return m.run_glob([pattern], msg["disable"], msg.get("expected", -1))
    hits = m.preview({"id": "tool", "type": "glob", "patterns": [pattern],
                      "want": "disabled" if msg["disable"] else "enabled"})["hits"]
    return {"count": len(hits), "names": [h["name"] for h in hits[:MAX_PREVIEW]]}


@_command({vol.Required("type"): "housekeeping/battery", vol.Required("key"): str, vol.Optional("ts"): vol.Coerce(float),
           vol.Required("remove"): bool})
def ws_battery(hass, m: Manager, msg):
    m.edit_battery(msg["key"], msg.get("ts") or time.time(), msg["remove"])


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "housekeeping/subscribe"})
@callback
def ws_subscribe(hass: HomeAssistant, connection, msg) -> None:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        connection.send_error(msg["id"], "not_loaded", "Housekeeping ist nicht geladen")
        return
    listeners = entries[0].runtime_data.listeners

    @callback
    def push() -> None:
        connection.send_message(websocket_api.event_message(msg["id"], {"changed": True}))

    listeners.add(push)
    connection.subscriptions[msg["id"]] = lambda: listeners.discard(push)
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "housekeeping/names", vol.Required("domains"): [str]})
@websocket_api.async_response
async def ws_names(hass: HomeAssistant, connection, msg) -> None:
    """Anzeigenamen der Integrationen."""
    found = await async_get_integrations(hass, set(msg["domains"][:500]))
    connection.send_result(msg["id"], {d: (d if isinstance(i, Exception) else i.name) for d, i in found.items()})
