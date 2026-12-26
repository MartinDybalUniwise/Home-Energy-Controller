"""Owner target change: synthetic inputs, no device IO."""
from datetime import timedelta

from hec.controller.comfort import comfort_target, evaluate_comfort
from hec.controller.price import refresh_plans
from hec.controller.recovery import observe_recovery
from hec.core.config import Config
from hec.core.schema import validate
from test_floor_check import START, inputs
from test_tng_price import BASE, setup


def test_schema_default_and_limits():
    assert comfort_target(Config({})) == 21.5
    for value in (20.9, 21.8, True, float('nan')):
        _, errors = validate({'controller': {'comfort': {'room_target_c': value}}})
        assert errors
    normalized, errors = validate({'controller': {'comfort': {'room_target_c': 21.2}}})
    assert not errors
    assert comfort_target(Config(normalized)) == 21.0  # legacy value, supported at execution


def test_lower_target_requires_fresh_continuous_recovery():
    state = dict(active=True, recovered_since=(START-timedelta(hours=1)).isoformat())
    for minute in range(0, 31, 5):
        moment = START + timedelta(minutes=minute)
        state = evaluate_comfort(state, dict(sample_time=moment.isoformat(), room_temperature=21.2),
                                 moment, True, 21.2)
        assert state['active'] is (minute < 30)
    # Raising the target cannot reuse the lower-target recovery clock.
    moment += timedelta(minutes=5)
    state['active'] = True
    state = evaluate_comfort(state, dict(sample_time=moment.isoformat(), room_temperature=21.2),
                             moment, True, 21.5)
    assert state['active'] and 'recovered_since' not in state


def test_minimum_and_stale_sample_protection_unchanged():
    state = {}
    for minute in (0, 5, 10, 15):
        moment = START + timedelta(minutes=minute)
        state = evaluate_comfort(state, dict(sample_time=moment.isoformat(), room_temperature=20.9),
                                 moment, False, 21.2)
    assert state['active']
    late = moment + timedelta(minutes=20)
    state = evaluate_comfort(state, dict(sample_time=moment.isoformat(), room_temperature=21.2),
                             late, True, 21.2)
    assert state['active'] and 'recovered_since' not in state


def test_recovery_and_dated_plan_use_shared_target(tmp_path, tng_connect):
    _, config = setup(tmp_path, tng_connect)
    config.data.setdefault('controller', {}).setdefault('comfort', {})['room_target_c'] = 21.0
    changes = refresh_plans(config, BASE)
    assert changes and config.get('tng.thermostat.date_overrides')[BASE.date().isoformat()]['default_temperature'] == 21.0
    # Preheat ceiling and conservative coast veto are separate owner policies.
    assert max(w['temperature'] for w in changes[0]['thermostat']['schedule']) == 21.5
    for minute in range(0, 31, 5):
        moment = START + timedelta(minutes=minute)
        state, _, gates = inputs(moment, room=21.2, target=21.0)
        result = observe_recovery(config, state, gates, {}, moment)
        assert result['stable_recovery'] is (minute == 30)
        assert not result['response_fault']
