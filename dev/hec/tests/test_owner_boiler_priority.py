from datetime import timedelta

import pytest
from hec.controller.schedules import owner_boiler_window
from hec.controller.thermal import ThermalPlanner
from test_floor_check import inputs
from test_tng_price import BASE, setup


def dated(config, **changes):
    request = dict(start=BASE.isoformat(), end=(BASE+timedelta(hours=1)).isoformat(), temperature=50)
    request.update(changes)
    config.data["tng"]["operation"]["date_overrides"] = {
        BASE.date().isoformat(): dict(default_mode="heating", schedule=[], owner_boiler_priority=request)}
    return config.get("tng.operation")


@pytest.mark.parametrize("changes", [dict(temperature=56), dict(temperature=True),
    dict(temperature=float("nan")), dict(end=(BASE+timedelta(seconds=3601)).isoformat()),
    dict(start=BASE.replace(tzinfo=None).isoformat())])
def test_invalid_priority_cannot_override(tmp_path, tng_connect, changes):
    _, config = setup(tmp_path, tng_connect)
    assert owner_boiler_window(dated(config, **changes), BASE) is None


def test_owner_hour_overrides_cold_guard_then_restores(tmp_path, tng_connect):
    reader, config = setup(tmp_path, tng_connect)
    operation = dated(config)
    reader.comfort_state = dict(active=True)
    planner = ThermalPlanner()
    for minutes in (0, 30, 59, 60):
        now = BASE+timedelta(minutes=minutes)
        state, _, _ = inputs(now, room=20.8)
        plan = planner.prepare_tng(reader, state, now)
        assert reader.comfort_state["active"]
        assert plan["mode"] == ("boiler" if minutes < 60 else "heating")
        if minutes < 60:
            assert plan["boiler_temperature"] == 50
            assert plan["phase"] == "owner_boiler_priority"
    assert owner_boiler_window(operation, BASE-timedelta(seconds=1)) is None
    assert owner_boiler_window(operation, BASE+timedelta(days=1)) is None


def test_disabled_boiler_and_explicit_off_remain_authoritative(tmp_path, tng_connect):
    reader, config = setup(tmp_path, tng_connect)
    dated(config)
    reader.comfort_state = dict(active=True)
    state, _, _ = inputs(BASE, room=20.8)
    config.data["tng"]["boiler"]["enabled"] = False
    assert ThermalPlanner().prepare_tng(reader, state, BASE)["mode"] == "heating"
    config.data["tng"]["boiler"]["enabled"] = True
    config.data["tng"]["operation"]["date_overrides"][BASE.date().isoformat()]["default_mode"] = "off"
    assert ThermalPlanner().prepare_tng(reader, state, BASE)["mode"] == "off"
