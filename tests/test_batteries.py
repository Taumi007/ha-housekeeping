"""Batterie-Erkennung ohne Home Assistant: python3 -m pytest tests/test_batteries.py"""

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("batteries", Path(__file__).parents[1] / "batteries.py")
bat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bat)
H = 3600


def run(points, rise=25):
    """points: (Stunde, Wert)"""
    rec = bat.new_record(points[0][0] * H)
    for hour, value in points:
        bat.feed(rec, value, hour * H, rise)
    return rec["events"]


def test_wechsel_mit_zeitpunkt_des_sprungs():
    assert run([(0, 6), (10, 5), (20, 100), (22, 100)]) == [{"ts": 20 * H, "from": 5, "to": 100}]


def test_kurzer_ausreisser_nach_oben_zaehlt_nicht():
    assert run([(0, 30), (10, 100), (10.5, 30), (20, 30)]) == []


def test_aussetzer_auf_null():
    assert run([(0, 56), (5, 0), (6, 56), (30, 55)]) == []


def test_langer_aussetzer_auf_null():
    assert run([(0, 56), (5, 0), (15, 0), (16, 56), (30, 55)]) == []


def test_leer_gestorben_und_gewechselt():
    assert len(run([(0, 40), (5, 0), (50, 0), (60, 100), (62, 100)])) == 1


def test_temperaturschwankung():
    assert run([(d * 24, v) for d, v in enumerate([60, 52, 48, 55, 62, 66, 70, 66, 70, 72, 74, 76])]) == []


def test_laden_in_etappen_ist_ein_ereignis():
    ev = run([(0, 10), (1, 25), (2, 40), (3, 55), (4, 70), (5, 85), (6, 100), (9, 100)])
    assert len(ev) == 1 and ev[0]["to"] == 100 and ev[0]["from"] == 10


def test_zwei_wechsel():
    days = [(d * 24, 100 - d) for d in range(95)] + [(95 * 24 + d * 24, 100 - d) for d in range(95)] + [(191 * 24, 100), (192 * 24, 100)]
    assert len(run(days)) == 2


def test_ja_nein_batterie():
    assert len(run([(0, 100), (24, 10), (48, 10), (50, 100), (52, 100)])) == 1


if __name__ == "__main__":
    for name, func in list(globals().items()):
        if name.startswith("test_"):
            func()
            print("ok", name)
