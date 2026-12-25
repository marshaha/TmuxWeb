import pytest

from tmuxweb import interface_modes as im


def test_defaults_builtin_native_and_pref_override():
    assert im.parse_defaults(None) == {h: "native" for h in im.HARNESSES}
    got = im.parse_defaults('{"claude":"structured","hermes":"structured","bogus":"x"}')
    assert got["claude"] == "structured" and got["hermes"] == "structured"
    assert got["kimi"] == "native"
    assert im.parse_defaults("not json")["claude"] == "native"


def test_validate_defaults():
    assert im.validate_defaults('{"kimi":"structured"}') == '{"kimi":"structured"}'
    with pytest.raises(ValueError):
        im.validate_defaults('{"kimi":"weird"}')
    with pytest.raises(ValueError):
        im.validate_defaults('{"nope":"native"}')
    with pytest.raises(ValueError):
        im.validate_defaults('[1]')


def test_resolve_precedence():
    prefs = '{"claude":"structured"}'
    assert im.resolve_new_session_mode("claude", "native", False, prefs) == "native"
    assert im.resolve_new_session_mode("claude", "", False, prefs) == "structured"
    assert im.resolve_new_session_mode("kimi", "", True, prefs) == "structured"
    assert im.resolve_new_session_mode("kimi", "", False, prefs) == "native"


def test_ledger_lock_revision_events():
    led = im.ModeLedger()
    assert led.state("%1", "native")["revision"] == 0
    assert led.begin_switch("%1", 0) is not None
    # second face loses while switching
    assert led.begin_switch("%1", 0) is None
    ev = led.finish_switch("%1", "structured", True, "claude")
    assert ev["revision"] == 1 and ev["type"] == "mode_changed"
    # stale revision loses after the switch
    assert led.begin_switch("%1", 0) is None
    assert led.begin_switch("%1", 1) is not None
    ev2 = led.finish_switch("%1", "structured", False, "claude")
    assert ev2["revision"] == 2 and ev2["ok"] is False
    assert [e["seq"] for e in led.events(1)] == [2]
