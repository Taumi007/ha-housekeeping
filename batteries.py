"""Batteriewechsel erkennen – reine Logik ohne Home Assistant.

Ein Wechsel ist ein deutlicher Sprung nach oben gegenüber dem zuletzt gesicherten Stand, der eine Stunde hält.
Kurze Aussetzer (Sensor meldet vorübergehend 0 %) verändern den gesicherten Stand nicht.
Zeiten sind Unix-Sekunden.
"""

from __future__ import annotations

from typing import Any

HOUR = 3600
DAY = 24 * HOUR
CONFIRM = HOUR          # so lange muss ein Sprung nach oben halten
DROP = 15               # ein größerer Abfall auf einmal gilt erst als Aussetzer …
DROP_CONFIRM = 6 * HOUR  # … bis er so lange anhält
RELAX = 7 * DAY         # langsame Erholung (Temperatur) hebt den Stand erst nach dieser Zeit
MERGE = 2 * DAY         # Laden in Etappen ist ein Vorgang


def new_record(ts: float) -> dict[str, Any]:
    return {"base": None, "low_ts": ts, "cand": None, "drop": None, "pre": None, "last": None, "since": ts,
            "events": []}


def feed(rec: dict[str, Any], value: float, ts: float, rise: float = 25) -> dict[str, Any] | None:
    """Einen Messwert verarbeiten; gibt ein neu bestätigtes Ereignis zurück."""
    event = _settle(rec, ts)
    if rec["last"] is not None and not rec["cand"] and not rec["drop"] and ts - rec["low_ts"] > RELAX:
        # seit einer Woche nicht mehr so niedrig: der letzte Stand ist der neue Vergleichswert
        rec["base"], rec["low_ts"] = rec["last"], ts
    rec["last"] = value
    if rec["base"] is None:
        rec["base"], rec["low_ts"] = value, ts
        return event
    base, pre = rec["base"], rec["pre"]
    if value >= base + rise:
        rec["drop"] = None
        if pre is not None and pre < 95 and abs(value - pre) <= 5:
            # wieder genau auf dem Stand vor dem Aussetzer: kein Wechsel
            rec.update(base=value, low_ts=ts, pre=None, cand=None)
        elif rec["cand"] is None:
            rec["cand"] = {"ts": ts, "from": base, "v": value}
        else:
            rec["cand"]["v"] = value
        return event
    rec["cand"] = None
    if value < base - DROP:
        if rec["drop"] is None:
            rec["drop"] = {"ts": ts, "v": value}
        else:
            rec["drop"]["v"] = value
        return event
    rec["drop"] = None
    if value <= base + 2:
        rec["base"], rec["low_ts"] = min(base, value), ts
    return event


def _settle(rec: dict[str, Any], ts: float) -> dict[str, Any] | None:
    """Offene Sprünge und Abfälle bestätigen, sobald sie lange genug halten."""
    if (drop := rec["drop"]) and ts - drop["ts"] >= DROP_CONFIRM:
        rec.update(pre=rec["base"], base=drop["v"], low_ts=ts, drop=None)
    if not (cand := rec["cand"]) or ts - cand["ts"] < CONFIRM:
        return None
    rec.update(base=cand["v"], low_ts=ts, cand=None, pre=None)
    last = rec["events"][-1] if rec["events"] else None
    if last and cand["ts"] - last["ts"] < MERGE:
        last["to"] = cand["v"]
        return None
    event = {"ts": cand["ts"], "from": cand["from"], "to": cand["v"]}
    rec["events"].append(event)
    return event
