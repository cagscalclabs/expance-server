"""Pilot persistence: design, credits and cargo."""
import json

from expance_server import ships as SH
from expance_server.store import PilotStore

WARDEN = SH.TEMPLATES[3].design


def test_roundtrip_case_insensitive_and_persisted(tmp_path):
    path = tmp_path / "d" / "designs.json"
    s = PilotStore(path)
    assert s.get("Kai") is None and s.credits("Kai") == SH.START_CREDITS
    s.put("Kai", WARDEN, 1234)
    assert s.get("KAI") == WARDEN and s.credits("kai") == 1234
    assert path.read_text() == json.dumps(s.data, indent=1, sort_keys=True)
    again = PilotStore(path)                                  # survives a restart
    assert again.get("kai") == WARDEN and again.credits("KAI") == 1234
    assert not list(path.parent.glob(".pilots*"))             # temp file renamed away


def test_credits_only_update_keeps_design(tmp_path):
    s = PilotStore(tmp_path / "p.json")
    s.put("a", WARDEN, 10)
    s.put("a", credits=500)
    assert s.get("a") == WARDEN and s.credits("a") == 500
    s.put("b", credits=7)
    assert s.get("b") is None and s.credits("b") == 7


def test_stale_garbage_and_old_entries(tmp_path):
    path = tmp_path / "designs.json"
    path.write_text(json.dumps({
        "old": {"frame": 1, "slots": [[0, 0]] * 6},          # pre-1.3 record, invalid
        "legacy": WARDEN.to_json(),                          # pre-1.3 record, valid
        "junk": {"design": {"frame": "x"}, "credits": "lots"},
        "list": [1, 2, 3],
    }))
    s = PilotStore(path)
    assert s.get("old") is None and s.get("junk") is None and s.get("list") is None
    assert s.get("legacy") == WARDEN and s.credits("legacy") == SH.START_CREDITS
    assert s.credits("junk") == SH.START_CREDITS


def test_corrupt_file_starts_empty(tmp_path):
    path = tmp_path / "designs.json"
    path.write_text("{not json")
    assert PilotStore(path).get("kai") is None


def test_memory_only():
    s = PilotStore(None)
    s.put("a", WARDEN)
    assert s.get("A") == WARDEN


def test_cargo_persists_and_bad_entries_are_dropped(tmp_path):
    path = tmp_path / "p.json"
    s = PilotStore(path)
    assert s.cargo("a") == {}
    s.put("a", WARDEN, 10, cargo={SH.ItemId.ROCKET: 12})
    s.put("a", credits=20)                                    # keeps the cargo
    assert PilotStore(path).cargo("A") == {SH.ItemId.ROCKET: 12}
    raw = json.loads(path.read_text())
    raw["a"]["cargo"] = {"1": 5, "99": 3, "x": 1, "2": -4, "3": "lots"}
    path.write_text(json.dumps(raw))
    assert PilotStore(path).cargo("a") == {SH.ItemId.ROCKET: 5}
    s.put("a", cargo={})
    assert PilotStore(path).cargo("a") == {}


def test_forget_drops_the_record(tmp_path):
    path = tmp_path / "p.json"
    s = PilotStore(path)
    s.put("Kai", credits=5)
    s.forget("KAI")
    assert s.credits("Kai") == SH.START_CREDITS and PilotStore(path).credits("kai") == SH.START_CREDITS
    s.forget("nobody")                                        # no record: no error


def test_the_day_of_the_daily_pay_persists(tmp_path):
    path = tmp_path / "p.json"
    s = PilotStore(path)
    assert s.daily("a") == ""
    s.put("a", credits=5, daily="2026-12-24")
    s.put("a", credits=6)
    assert PilotStore(path).daily("A") == "2026-12-24"
    s.data["a"]["daily"] = ["x"]
    assert s.daily("a") == ""
