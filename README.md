# Housekeeping für Home Assistant

Custom Integration mit eigenem Panel, die Aufräum-Aufgaben nach eigenen Regeln findet und auf Wunsch gleich behebt.

## Funktionen

- **Inbox** mit Ampel-Kacheln: alles Offene auf einen Blick, einzeln oder gesammelt beheben, verschieben oder ignorieren
- **Geräte ohne Bereich**: Vorschlag aus dem Gerätenamen, Bereich wird aus dem Namen entfernt (»Küche Switch« → »Switch«). HA-Dienste und einzelne Integrationen lassen sich ausblenden, neue Integrationen werden einmal abgefragt
- **Hue-Szenen ohne Bereich**: Bereich nur an der Szene, nie am Hue-Raum (sonst entstünde `light.kueche_kueche`)
- **Leere Batterien** je Gerät, ohne Heimspeicher und Akkus, die geladen werden
- **Batteriewechsel** werden automatisch erkannt und mit Datum gespeichert, auch wenn der Sensor nicht im Recorder ist. Frühere Wechsel kommen aus der Langzeitstatistik, soweit vorhanden. Ereignis für Automationen: `housekeeping_battery_replaced`
- **Geräte offline** ab einer Mindestdauer, die Neustarts übersteht
- **Doppelte Bereiche in Entity-IDs** finden
- **Entities per Muster** dauerhaft (de)aktiviert halten, z. B. `*_rssi`
- **Protokoll** aller Änderungen mit Rückgängig

## Sicherheit

- Bestehende Entity-IDs werden nie geändert, nichts wird gelöscht.
- Automatische Regeln halten bei mehr als 20 Treffern auf einmal an.
- Muster brauchen mindestens drei feste Zeichen.
- Das Panel ist nur für Admins.

## Installation

1. Dieses Repository nach `config/custom_components/housekeeping/` kopieren (oder per HACS als benutzerdefiniertes Repository hinzufügen).
2. Home Assistant neu starten.
3. Einstellungen → Geräte & Dienste → Integration hinzufügen → »Housekeeping«.

Getestet mit Home Assistant 2026.12.

## Tests

```bash
python3 tests/test_batteries.py
```

## Lizenz

MIT – siehe [LICENSE](LICENSE).
