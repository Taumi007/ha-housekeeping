"""Regeln auswerten: liefert Treffer, verändert nichts."""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from fnmatch import fnmatchcase
import re
from typing import Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util, slugify

NO_VALUE = (STATE_UNAVAILABLE, STATE_UNKNOWN)


def glob_match(patterns: list[str], *names: str | None) -> bool:
    return any(fnmatchcase(n.casefold(), p.strip().casefold()) for p in patterns if p.strip() for n in names if n)


def valid_glob(pattern: str) -> bool:
    """Mindestens drei feste Zeichen, damit niemand versehentlich alles trifft."""
    return len(re.sub(r"[*?\[\]._\s]", "", pattern)) >= 3


def device_name(device) -> str:
    return (device.name_by_user or device.name or "").strip() or device.id


def strip_area(name: str, area: str | None) -> str:
    """»Computerraum Switch Ost« im Bereich »Computerraum« → »Switch Ost«."""
    if area and name.casefold().startswith(area.casefold()):
        rest = name[len(area):]
        if rest[:1] in (" ", "-", "_", ":", ",") and (short := rest.strip(" -_:,")):
            return short
    return name


class Context:
    """Momentaufnahme der Registries für einen Durchlauf."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.devices = dr.async_get(hass)
        self.entities = er.async_get(hass)
        self.areas = sorted(ar.async_get(hass).async_list_areas(), key=lambda a: -len(a.name))
        self.area_names = {a.id: a.name for a in self.areas}
        self.entry_domain = {e.entry_id: e.domain for e in hass.config_entries.async_entries()}
        self.by_device: dict[str, list[er.RegistryEntry]] = defaultdict(list)
        for entry in self.entities.entities.values():
            if entry.device_id and not entry.disabled_by:
                self.by_device[entry.device_id].append(entry)

    def domain(self, device) -> str:
        return self.entry_domain.get(device.config_entry_id, "unknown")

    def suggest(self, name: str) -> str | None:
        """Bereich, dessen Name im Gerätenamen steht; der längste gewinnt, Wortanfang vor Wortmitte."""
        low = name.casefold()
        for area in self.areas:
            if re.match(re.escape(area.name.casefold()) + r"(\W|_|$)", low):
                return area.id
        for area in self.areas:
            if re.search(r"(^|\W|_)" + re.escape(area.name.casefold()) + r"(\W|_|$)", low):
                return area.id
        return None


@callback
def evaluate(ctx: Context, rule: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """Treffer einer Regel plus Zahl der Kandidaten je Integration (auch der ignorierten)."""
    found: list[dict[str, Any]] = _RULES[rule["type"]](ctx, rule, data)
    ignored, exclude = set(rule.get("ignored", [])), rule.get("exclude", [])
    domains: dict[str, dict[str, Any]] = {}
    hits = []
    for hit in found:
        if glob_match(exclude, hit["name"], hit.get("entity_id")):
            continue
        dom = domains.setdefault(hit["domain"], {"n": 0, "ex": []})
        dom["n"] += 1
        if len(dom["ex"]) < 2:
            dom["ex"].append(hit["name"])
        if hit["domain"] not in ignored:
            hits.append(hit)
    for domain in ignored:
        domains.setdefault(domain, {"n": 0, "ex": []})
    return {"hits": hits, "domains": domains}


def _areas(ctx: Context, rule, data) -> list[dict[str, Any]]:
    out = []
    fresh = dt_util.utcnow() - timedelta(minutes=rule.get("delay", 60))
    names = {a.name.casefold() for a in ctx.areas}
    for device in ctx.devices.devices:
        if device.area_id or device.disabled_by or device.created_at > fresh:
            continue
        if rule.get("hide_services", True) and device.entry_type is dr.DeviceEntryType.SERVICE:
            continue
        name = device_name(device)
        # Gleichnamig mit einem Bereich (Hue-Räume): Gerätebereich ergäbe »light.computerraum_computerraum«
        if name.casefold() in names:
            continue
        area = ctx.suggest(name)
        out.append({"key": device.id, "device_id": device.id, "name": name, "domain": ctx.domain(device),
                    "info": device.model or "", "area": area})
    return sorted(out, key=lambda h: (h["area"] is None, h["name"].casefold()))


def _scenes(ctx: Context, rule, data) -> list[dict[str, Any]]:
    out = []
    for entry in ctx.entities.entities.values():
        if entry.platform != "hue" or entry.domain != "scene" or entry.disabled_by:
            continue
        if er.async_get_effective_area_id(ctx.hass, entry):
            continue
        device = ctx.devices.async_get(entry.device_id) if entry.device_id else None
        room = device_name(device) if device else ""
        scene = entry.name or entry.original_name or entry.entity_id
        out.append({"key": entry.id, "entity_id": entry.entity_id, "name": f"{room} {scene}".strip(),
                    "domain": "hue", "info": room, "area": ctx.suggest(room) if room else None})
    return sorted(out, key=lambda h: h["name"].casefold())


def _dup(ctx: Context, rule, data) -> list[dict[str, Any]]:
    out = []
    slugs = {a.id: slugify(a.name) for a in ctx.areas}
    for entry in ctx.entities.entities.values():
        if entry.disabled_by:
            continue
        device = ctx.devices.async_get(entry.device_id) if entry.device_id else None
        area_id = er.async_get_effective_area_id(ctx.hass, entry) or (ctx.suggest(device_name(device)) if device else None)
        if not (slug := slugs.get(area_id)):
            continue
        obj = entry.entity_id.split(".", 1)[1]
        if obj == f"{slug}_{slug}" or obj.startswith(f"{slug}_{slug}_"):
            out.append({"key": entry.id, "entity_id": entry.entity_id, "name": entry.entity_id,
                        "domain": entry.platform, "info": f"{entry.domain}.{obj[len(slug) + 1:]}"})
    return sorted(out, key=lambda h: h["name"])


def _off(ctx: Context, rule, data) -> list[dict[str, Any]]:
    out, now = [], dt_util.utcnow().timestamp()
    for device_id, since in data["offline"].items():
        if now - since < rule.get("hours", 24) * 3600 or not (device := ctx.devices.async_get(device_id)):
            continue
        out.append({"key": device_id, "device_id": device_id, "name": device_name(device),
                    "domain": ctx.domain(device) if hasattr(device, "config_entry_id") else "unknown",
                    "area_name": ctx.area_names.get(dr.async_get_effective_area_id(ctx.hass, device)), "since": since})
    return sorted(out, key=lambda h: h["since"])


@callback
def update_offline(ctx: Context, offline: dict[str, float]) -> None:
    """Seit wann ein Gerät komplett nicht erreichbar ist. Überlebt Neustarts, anders als last_changed."""
    for device_id, entries in ctx.by_device.items():
        states = [s for e in entries if (s := ctx.hass.states.get(e.entity_id))]
        if not states:
            continue
        if all(s.state in NO_VALUE for s in states):
            gone = [s.last_changed.timestamp() for s in states if s.state == STATE_UNAVAILABLE]
            if gone:
                offline.setdefault(device_id, max(gone))
                continue
        offline.pop(device_id, None)
    for device_id in [d for d in offline if d not in ctx.by_device]:
        del offline[device_id]


def battery_entities(ctx: Context) -> dict[str, dict[str, Any]]:
    """Alle Batterie-Entities; je Gerät zählen Prozentwerte vor Ja/Nein-Meldungen."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for state in ctx.hass.states.async_all(("sensor", "binary_sensor")):
        if state.attributes.get("device_class") != "battery":
            continue
        binary = state.domain == "binary_sensor"
        entry = ctx.entities.async_get(state.entity_id)
        device = ctx.devices.async_get(entry.device_id) if entry and entry.device_id else None
        groups[device.id if device else state.entity_id].append({
            "key": entry.id if entry else state.entity_id, "entity_id": state.entity_id, "binary": binary,
            "value": battery_value(state.state, binary), "device_id": device.id if device else None,
            "name": device_name(device) if device else state.name,
            "domain": entry.platform if entry else "unknown",
            "area_name": ctx.area_names.get(er.async_get_effective_area_id(ctx.hass, entry)) if entry else None,
        })
    out = {}
    for group in groups.values():
        low = any(b["binary"] and b["value"] == 10 for b in group)
        main = [b for b in group if not b["binary"]] or group
        for bat in main:
            out[bat["key"]] = {**bat, "warn": low}
            if len(main) > 1:
                state = ctx.hass.states.get(bat["entity_id"])
                out[bat["key"]]["name"] = state.name if state else bat["name"]
    return out


def battery_value(state: str, binary: bool) -> float | None:
    if binary:
        return {"on": 10.0, "off": 100.0}.get(state)
    try:
        value = float(state)
    except ValueError:
        return None
    return value if 0 <= value <= 100 else None


def _bat(ctx: Context, rule, data) -> list[dict[str, Any]]:
    """Schwache Batterien, je Gerät ein Eintrag (der niedrigste Stand)."""
    low: dict[str, dict[str, Any]] = {}
    for bat in battery_entities(ctx).values():
        value = bat["value"]
        if not bat["warn"] and (value is None or bat["binary"] or value >= rule.get("threshold", 25)):
            continue
        events = data["batteries"].get(bat["key"], {}).get("events", [])
        hit = {"key": bat["device_id"] or bat["key"], "bat": bat["key"], "entity_id": bat["entity_id"],
               "device_id": bat["device_id"], "name": bat["name"], "domain": bat["domain"],
               "area_name": bat["area_name"], "level": None if bat["binary"] else value,
               "replaced": events[-1]["ts"] if events else None}
        old = low.get(hit["key"])
        if old is None or (hit["level"] is not None and (old["level"] is None or hit["level"] < old["level"])):
            low[hit["key"]] = hit
    return sorted(low.values(), key=lambda h: (h["level"] if h["level"] is not None else 10, h["name"].casefold()))


def _glob(ctx: Context, rule, data) -> list[dict[str, Any]]:
    patterns = [p for p in rule.get("patterns", []) if valid_glob(p)]
    enable = rule.get("want") == "enabled"
    out = []
    for entry in ctx.entities.entities.values() if patterns else ():
        if enable:
            hit = entry.disabled_by in (er.RegistryEntryDisabler.USER, er.RegistryEntryDisabler.INTEGRATION)
        else:
            hit = entry.disabled_by is None
        if hit and glob_match(patterns, entry.entity_id):
            out.append({"key": entry.id, "entity_id": entry.entity_id, "name": entry.entity_id,
                        "domain": entry.platform, "info": ""})
    return sorted(out, key=lambda h: h["name"])


_RULES = {"areas": _areas, "scenes": _scenes, "dup": _dup, "off": _off, "bat": _bat, "glob": _glob}
