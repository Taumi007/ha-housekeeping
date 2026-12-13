"""Zustand, regelmäßige Prüfung, Beheben und Rückgängig."""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any
import uuid

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store

from . import batteries, engine
from .const import AUTO, AUTO_LIMIT, EVENT_BATTERY_REPLACED, FIXABLE, LOG_MAX, SCAN_MINUTES, SNOOZE_DAYS

_LOGGER = logging.getLogger(__name__)
ENTITY_FIELDS = {"area_id", "disabled_by"}
DEVICE_FIELDS = {"area_id", "name_by_user"}


class Manager:
    def __init__(self, hass: HomeAssistant, store: Store, data: dict[str, Any]) -> None:
        self.hass = hass
        self.store = store
        self.data = data
        self.results: dict[str, dict[str, Any]] = {}
        self.battery_list: dict[str, dict[str, Any]] = {}
        self.last_scan: float | None = None
        self.paused: set[str] = set()
        self.listeners: set = set()
        self._auto_done: dict[str, float] = {}
        self._unsubs: list = []
        self._bat_unsub = None
        self._bat_ids: dict[str, tuple[str, bool]] = {}
        self._debounce = Debouncer(hass, _LOGGER, cooldown=5, immediate=False, function=self.scan)

    # --- Ablauf ---------------------------------------------------------------------------------------------------

    @callback
    def start(self) -> None:
        self._unsubs.append(async_at_started(self.hass, self._started))

    async def _started(self, hass: HomeAssistant) -> None:
        self.scan()
        await self._backfill()
        self._unsubs.append(async_track_time_interval(hass, self._tick, timedelta(minutes=SCAN_MINUTES)))
        for event in (er.EVENT_ENTITY_REGISTRY_UPDATED, dr.EVENT_DEVICE_REGISTRY_UPDATED, ar.EVENT_AREA_REGISTRY_UPDATED):
            self._unsubs.append(hass.bus.async_listen(event, self._registry_changed))

    async def stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._bat_unsub:
            self._bat_unsub()
            self._bat_unsub = None
        self._debounce.async_shutdown()
        await self.store.async_save(self.data)

    @callback
    def _tick(self, _now) -> None:
        self.scan()

    @callback
    def _registry_changed(self, _event: Event) -> None:
        self._debounce.async_schedule_call()

    @callback
    def save(self) -> None:
        self.store.async_delay_save(lambda: self.data, 10)

    @callback
    def notify(self) -> None:
        for listener in list(self.listeners):
            listener()

    # --- Prüfen ---------------------------------------------------------------------------------------------------

    @callback
    def scan(self) -> None:
        ctx = engine.Context(self.hass)
        self._feed_batteries(ctx)
        engine.update_offline(ctx, self.data["offline"])
        self._evaluate(ctx)
        if self._auto():
            self._evaluate(engine.Context(self.hass))
        self.last_scan = time.time()
        self.save()
        self.notify()

    @callback
    def _evaluate(self, ctx: engine.Context) -> None:
        self.results = {r["id"]: engine.evaluate(ctx, r, self.data) for r in self.data["rules"] if r["enabled"]}
        now, state = time.time(), self.data["state"]
        for key in [k for k, v in state.items() if v.get("until") and v["until"] < now]:
            del state[key]
        present = {d for res in self.results.values() for d in res["domains"]}
        if self.data["known"] is None:
            self.data["known"] = sorted(present)

    def new_domains(self) -> dict[str, dict[str, Any]]:
        """Integrationen mit Geräten ohne Bereich, zu denen noch nie entschieden wurde."""
        known = set(self.data["known"] or [])
        return {d: v for d, v in self.results.get("areas", {}).get("domains", {}).items() if d not in known and v["n"]}

    def status(self, rule_id: str, key: str) -> str:
        return self.data["state"].get(f"{rule_id}:{key}", {}).get("st", "open")

    def open_hits(self, rule_id: str) -> list[dict[str, Any]]:
        asked = self.new_domains() if rule_id == "areas" else {}
        return [h for h in self.results.get(rule_id, {}).get("hits", [])
                if self.status(rule_id, h["key"]) == "open" and h["domain"] not in asked]

    def rule(self, rule_id: str) -> dict[str, Any]:
        for rule in self.data["rules"]:
            if rule["id"] == rule_id:
                return rule
        raise HomeAssistantError("Regel nicht gefunden")

    def preview(self, rule: dict[str, Any]) -> dict[str, Any]:
        return engine.evaluate(engine.Context(self.hass), rule, self.data)

    # --- Beheben --------------------------------------------------------------------------------------------------

    @callback
    def _auto(self) -> bool:
        """Automatische Regeln anwenden; bei ungewöhnlich vielen Treffern lieber anhalten."""
        self.paused.clear()
        done, now = False, time.time()
        for rule in self.data["rules"]:
            if not rule["enabled"] or rule["mode"] != AUTO or rule["type"] not in FIXABLE:
                continue
            hits = [h for h in self.open_hits(rule["id"]) if rule["type"] == "glob" or h.get("area")]
            if len(hits) > AUTO_LIMIT:
                self.paused.add(rule["id"])
                continue
            # Stellt etwas anderes den alten Zustand wieder her, nicht im Kreis dagegen arbeiten
            hits = [h for h in hits if now - self._auto_done.get(f"{rule['id']}:{h['key']}", 0) > 86400]
            if hits:
                for hit in hits:
                    self._auto_done[f"{rule['id']}:{hit['key']}"] = now
                self._apply(rule, [{"key": h["key"]} for h in hits], auto=True)
                done = True
        return done

    @callback
    def fix(self, rule_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        rule = self.rule(rule_id)
        if rule["type"] not in FIXABLE:
            raise HomeAssistantError("Diese Regel zeigt nur an")
        entry = self._apply(rule, items)
        self._evaluate(engine.Context(self.hass))
        self.notify()
        return entry

    @callback
    def _apply(self, rule: dict[str, Any], items: list[dict[str, Any]], auto: bool = False) -> dict[str, Any]:
        hits = {h["key"]: h for h in self.results.get(rule["id"], {}).get("hits", [])}
        changes, errors = [], []
        for item in items:
            if not (hit := hits.get(item["key"])):
                errors.append("Ein Eintrag ist nicht mehr aktuell")
                continue
            try:
                changes.append(self._fix_one(rule, hit, item))
            except (HomeAssistantError, ValueError, KeyError) as err:
                errors.append(f"{hit['name']}: {err}")
        return self._log(rule, changes, errors, auto)

    @callback
    def _fix_one(self, rule: dict[str, Any], hit: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        if rule["type"] == "glob":
            disable = rule.get("want") != "enabled"
            return self.toggle(hit["key"], disable)
        area = ar.async_get(self.hass).async_get_area(item.get("area_id") or hit.get("area") or "")
        if area is None:
            raise HomeAssistantError("kein Bereich gewählt")
        if rule["type"] == "scenes":
            return self._change("entity", hit["key"], {"area_id": area.id}, hit["name"], f"Bereich {area.name}")
        new = (item.get("name") or "").strip()
        if not new:
            new = engine.strip_area(hit["name"], area.name) if rule.get("strip", True) else hit["name"]
        if new.casefold() == area.name.casefold():
            raise HomeAssistantError("Name und Bereich sind gleich, das ergäbe doppelte Entity-IDs")
        fields: dict[str, Any] = {"area_id": area.id}
        text = f"Bereich {area.name}"
        if new != hit["name"]:
            device = dr.async_get(self.hass).async_get(hit["key"])
            fields["name_by_user"] = None if device and device.name == new else new
            text += f", neuer Name „{new}“"
        return self._change("device", hit["key"], fields, hit["name"], text)

    @callback
    def toggle(self, entity_uid: str, disable: bool) -> dict[str, Any]:
        return self._change("entity", entity_uid, {"disabled_by": "user" if disable else None}, None,
                            "deaktiviert" if disable else "aktiviert")

    def _read(self, kind: str, uid: str) -> Any:
        reg = er.async_get(self.hass) if kind == "entity" else dr.async_get(self.hass)
        if (obj := reg.async_get(uid)) is None:
            raise HomeAssistantError("existiert nicht mehr")
        return obj

    @callback
    def _change(self, kind: str, uid: str, fields: dict[str, Any], name: str | None, text: str) -> dict[str, Any]:
        obj = self._read(kind, uid)
        before = {k: _plain(getattr(obj, k)) for k in fields}
        self._write(kind, uid, fields)
        obj = self._read(kind, uid)
        return {"kind": kind, "uid": uid, "name": name or obj.entity_id, "text": text, "before": before,
                "after": {k: _plain(getattr(obj, k)) for k in fields}}

    @callback
    def _write(self, kind: str, uid: str, fields: dict[str, Any]) -> None:
        if kind == "entity":
            assert set(fields) <= ENTITY_FIELDS
            values = dict(fields)
            if values.get("disabled_by"):
                values["disabled_by"] = er.RegistryEntryDisabler(values["disabled_by"])
            er.async_get(self.hass).async_update_entity(self._read(kind, uid).entity_id, **values)
        else:
            assert set(fields) <= DEVICE_FIELDS
            dr.async_get(self.hass).async_update_device(uid, **fields)

    @callback
    def _log(self, rule: dict[str, Any] | None, changes: list, errors: list, auto: bool = False,
             title: str | None = None) -> dict[str, Any]:
        entry = {"id": uuid.uuid4().hex, "ts": time.time(), "rule": rule["id"] if rule else None,
                 "title": title or (rule["name"] if rule else ""), "auto": auto, "changes": changes, "errors": errors,
                 "undone": False}
        if changes:
            self.data["log"].insert(0, entry)
            del self.data["log"][LOG_MAX:]
            self.save()
        return entry

    @callback
    def undo(self, log_id: str) -> dict[str, Any]:
        entry = next((e for e in self.data["log"] if e["id"] == log_id), None)
        if entry is None or entry["undone"]:
            raise HomeAssistantError("Schon rückgängig gemacht")
        skipped = []
        for change in entry["changes"]:
            try:
                obj = self._read(change["kind"], change["uid"])
                if {k: _plain(getattr(obj, k)) for k in change["after"]} != change["after"]:
                    raise HomeAssistantError("wurde inzwischen anders geändert")
                self._write(change["kind"], change["uid"], change["before"])
            except (HomeAssistantError, ValueError) as err:
                skipped.append(f"{change['name']}: {err}")
                continue
            if entry["auto"] and entry["rule"]:
                # sonst würde die Automatik es gleich wieder ändern
                self.data["state"][f"{entry['rule']}:{change['uid']}"] = {"st": "ignored"}
        entry["undone"] = True
        entry["errors"] = skipped
        self._evaluate(engine.Context(self.hass))
        self.save()
        self.notify()
        return entry

    @callback
    def set_status(self, rule_id: str, keys: list[str], status: str) -> None:
        for key in keys:
            full = f"{rule_id}:{key}"
            if status == "open":
                self.data["state"].pop(full, None)
            elif status == "later":
                self.data["state"][full] = {"st": "later", "until": time.time() + SNOOZE_DAYS * 86400}
            else:
                self.data["state"][full] = {"st": "ignored"}
        self.save()
        self.notify()

    @callback
    def run_glob(self, patterns: list[str], disable: bool, expected: int) -> dict[str, Any]:
        rule = {"id": "tool", "type": "glob", "patterns": patterns, "want": "disabled" if disable else "enabled"}
        hits = self.preview(rule)["hits"]
        if len(hits) != expected:
            raise HomeAssistantError("Die Trefferliste hat sich geändert, bitte noch einmal prüfen")
        changes = [self.toggle(h["key"], disable) for h in hits]
        entry = self._log(None, changes, [], title=f"Muster {', '.join(patterns)}")
        self._evaluate(engine.Context(self.hass))
        self.notify()
        return entry

    # --- Batterien ------------------------------------------------------------------------------------------------

    def _rise(self) -> float:
        return next((r.get("rise", 25) for r in self.data["rules"] if r["type"] == "bat"), 25)

    @callback
    def _feed_batteries(self, ctx: engine.Context) -> None:
        rule = next((r for r in self.data["rules"] if r["type"] == "bat"), {})
        ignored, exclude = set(rule.get("ignored", [])), rule.get("exclude", [])
        self.battery_list = {
            k: b for k, b in engine.battery_entities(ctx).items()
            if b["domain"] not in ignored and not engine.glob_match(exclude, b["name"], b["entity_id"])}
        now = time.time()
        for key, bat in self.battery_list.items():
            self._feed(key, bat["value"], now)
        ids = {b["entity_id"]: (k, b["binary"]) for k, b in self.battery_list.items()}
        if ids != self._bat_ids:
            if self._bat_unsub:
                self._bat_unsub()
            self._bat_ids = ids
            self._bat_unsub = async_track_state_change_event(self.hass, list(ids), self._battery_changed) if ids else None

    @callback
    def _battery_changed(self, event: Event) -> None:
        if (state := event.data["new_state"]) and (known := self._bat_ids.get(state.entity_id)):
            self._feed(known[0], engine.battery_value(state.state, known[1]), time.time())

    @callback
    def _feed(self, key: str, value: float | None, now: float) -> None:
        if value is None:
            return
        rec = self.data["batteries"].setdefault(key, batteries.new_record(now))
        if event := batteries.feed(rec, value, now, self._rise()):
            bat = self.battery_list.get(key, {})
            self.hass.bus.async_fire(EVENT_BATTERY_REPLACED, {
                "entity_id": bat.get("entity_id"), "device_id": bat.get("device_id"), "name": bat.get("name"),
                "from": event["from"], "to": event["to"]})
            self.save()
            self.notify()

    async def _backfill(self) -> None:
        """Einmalig frühere Wechsel aus der Langzeitstatistik übernehmen, soweit aufgezeichnet."""
        todo = {b["entity_id"]: k for k, b in self.battery_list.items()
                if not b["binary"] and not self.data["batteries"].get(k, {}).get("filled")}
        if not todo or "recorder" not in self.hass.config.components:
            return
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import statistics_during_period
        from homeassistant.util import dt as dt_util

        try:
            rows = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period, self.hass, dt_util.utcnow() - timedelta(days=3650), None, set(todo), "hour",
                None, {"mean"})
        except Exception:  # noqa: BLE001 - nur eine Zugabe, darf die Integration nicht aufhalten
            _LOGGER.exception("Frühere Batteriewechsel konnten nicht gelesen werden")
            return
        for entity_id, key in todo.items():
            if not (rec := self.data["batteries"].get(key)):
                continue
            rec["filled"] = True
            past = [(r["start"], r["mean"]) for r in rows.get(entity_id, []) if r.get("mean") is not None]
            if not past:
                continue
            old = batteries.new_record(past[0][0])
            for ts, mean in past:
                batteries.feed(old, mean, ts, self._rise())
            first = rec["events"][0]["ts"] if rec["events"] else None
            rec["events"] = [e for e in old["events"] if first is None or e["ts"] < first] + rec["events"]
            rec["since"] = min(rec["since"], old["since"])
        self.save()
        self.notify()

    @callback
    def edit_battery(self, key: str, ts: float, remove: bool) -> None:
        if not (rec := self.data["batteries"].get(key)):
            raise HomeAssistantError("Batterie nicht gefunden")
        if remove:
            rec["events"] = [e for e in rec["events"] if abs(e["ts"] - ts) > 1]
        else:
            rec["events"] = sorted([*rec["events"], {"ts": ts, "from": None, "to": None, "manual": True}],
                                   key=lambda e: e["ts"])
        self._evaluate(engine.Context(self.hass))
        self.save()
        self.notify()


def _plain(value: Any) -> Any:
    return str(value) if value is not None else None
