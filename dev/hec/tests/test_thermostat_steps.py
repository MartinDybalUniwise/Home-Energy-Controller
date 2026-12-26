"""Synthetic half-degree regressions; no device traffic or production inputs."""
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from hec.core.config import Config
from hec.core.schema import describe
from hec.core.thermostat import half_step, room_setpoint
from hec.storage.base import atomic_write_json, read_json
from hec.web.api import config_put
from test_floor_check import BASE, START, configured, floor_plan, inputs, resolve
from test_readers_ote_tng import build_tng


@pytest.mark.parametrize('value,expected', [(21.2, 21), (21.4, 21.5), (21.7, 21.5), (22, 21.5)])
def test_legacy_quantization_stays_inside_comfort_cap(value, expected):
    assert room_setpoint(value, minimum=21, maximum=21.7) == expected
    assert half_step(expected)


@pytest.mark.parametrize('value', [True, float('nan'), float('inf'), None])
def test_quantizer_rejects_nonfinite_or_non_numeric(value):
    with pytest.raises(ValueError):
        room_setpoint(value)


@pytest.mark.parametrize('field', ['comfort', 'default', 'schedule', 'dated', 'template'])
def test_api_rejects_new_fractional_targets_atomically(tmp_path, field):
    c = Config({}, root=tmp_path, path=tmp_path / 'config.json')
    atomic_write_json(c.path, c.data)
    change = {
        'comfort': {'controller': {'comfort': {'room_target_c': 21.4}}},
        'default': {'tng': {'thermostat': {'default_temperature': 21.2}}},
        'schedule': {'tng': {'thermostat': {'schedule': [{'from': '00:00', 'to': '06:00', 'temperature': 21.4}]}}},
        'dated': {'tng': {'thermostat': {'date_overrides': {'2026-12-26': {'default_temperature': 21.7}}}}},
        'template': {'tng': {'thermostat_settings_template': {'NightTemperature': 21.4}}},
    }[field]
    status, result = config_put(SimpleNamespace(config=c), change)
    assert status == 400 and '0,5' in result['errors'][0]
    assert c.data == {} and read_json(c.path) == {}


def test_save_preserves_unchanged_legacy_dates_and_other_temperature_precision(tmp_path):
    legacy = dict(default_temperature=21.2, schedule=[], price_shift={'schedule_hash': 'owner-evidence'})
    c = Config({'tng': {'thermostat': {'date_overrides': {'2026-12-25': legacy}}}},
               root=tmp_path, path=tmp_path / 'config.json')
    atomic_write_json(c.path, c.data)
    status, result = config_put(SimpleNamespace(config=c), {
        'controller': {'comfort': {'room_target_c': 21.5}},
        'tng': {'heating': {'default_temperature': 41.4}, 'boiler': {'default_temperature': 45.2}}})
    assert status == 200 and result['saved']
    assert c.get('tng.thermostat.date_overrides.2026-12-25') == legacy
    assert c.get('tng.heating.default_temperature') == 41.4
    assert c.get('tng.boiler.default_temperature') == 45.2
    fields = {f['path']: f for f in describe()}
    assert fields['controller.comfort.room_target_c']['step'] == .5
    assert fields['tng.thermostat.default_temperature']['step'] == .5
    assert fields['tng.heating.default_temperature']['step'] is None


@pytest.mark.parametrize('room', [21.6, 21.8, 21.9, 22.1, 23.8, 23.9])
def test_floor_targets_are_supported_above_room_and_within_original_offset(tmp_path, room):
    c = configured(tmp_path)
    resolve(c, START, room=room)
    moment = START + timedelta(hours=1)
    resolve(c, moment, room=room)
    result = resolve(c, moment + timedelta(minutes=1), room=room)
    target = result['room_target']
    assert result['floor_check']['phase'] == 'requesting'
    assert half_step(target) and room < target <= min(24, room + .5)
    assert result['heating_temperature'] <= 42


def test_old_fractional_active_floor_target_restores_instead_of_resending(tmp_path):
    c = configured(tmp_path)
    active = dict(stage='requesting', created_at=START.isoformat(), room_request_c=22.1)
    atomic_write_json(c.data_dir / 'floor-circulation-state.json', {'active': active})
    state, wire, gates = inputs(START, target=22.1)
    result = floor_plan(c, BASE, state, wire, gates, START)
    assert result['floor_check']['phase'] == 'restoring'
    assert result['room_target'] == 21.5


def test_adapter_normalizes_legacy_target_and_confirms_actual_payload(tmp_path, tng_connect):
    reader, _, _ = build_tng(tmp_path, tng_connect, write_enabled=True,
                            heating={'enabled': True, 'default_temperature': 42},
                            thermostat={'enabled': True, 'default_temperature': 21.4})
    state, _, _ = inputs(START, room=20.9, target=21.5)
    posts, plans = [], []
    prepare = reader.planner.prepare_tng

    def capture(*args):
        plan = prepare(*args)
        plans.append(deepcopy(plan))
        return plan

    with (patch.object(reader, 'post_json', side_effect=lambda endpoint, payload, kind: posts.append(deepcopy(payload)) if endpoint == 'thermostat_settings' else None),
          patch.object(reader.planner, 'prepare_tng', side_effect=capture),
          patch('hec.readers.tng.now_local', return_value=START)):
        reader.apply(state, moment=START)
        assert posts[-1]['DayTemperature'] == 21.5
        assert plans[-1]['room_target_requested_c'] == 21.4
        assert plans[-1]['room_target'] == 21.5
        # No retry inside900s; false->true->false gate still required afterwards.
        reader.apply(state, moment=START + timedelta(seconds=60))
        assert len(posts) == 1
        reader.apply(state, moment=START + timedelta(seconds=901))
        assert len(posts) == 1
        state['LastSettingsNotConfirmed'] = True
        reader.apply(state, moment=START + timedelta(seconds=902))
        state['LastSettingsNotConfirmed'] = False
        reader.apply(state, moment=START + timedelta(seconds=903))
        assert len(posts) == 1
        assert reader.change_gate['thermostat']['awaiting_confirmation'] is False


def test_malformed_schedule_is_rejected_without_internal_error(tmp_path):
    c = Config({}, root=tmp_path, path=tmp_path / 'config.json')
    status, result = config_put(SimpleNamespace(config=c), {
        'tng': {'thermostat': {'schedule': 123}}})
    assert status == 400 and result['errors']
    assert c.data == {} and not c.path.exists()
