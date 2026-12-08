from copy import deepcopy
from datetime import datetime, timedelta
from threading import Event

import pytest
from hec.controller.dhw_service import plan_event, response_model, service_plan
from hec.controller.thermal import ThermalPlanner
from hec.core.scheduler import Scheduler
from hec.storage.base import read_json
from test_floor_check import inputs
from test_tng_price import BASE, curve, setup

T = datetime.fromisoformat('2026-10-30T16:30:00+01:00')


def configured(tmp_path, tng_connect):
    reader, config = setup(tmp_path, tng_connect)
    config.data['tng']['dhw_service'] = {'enabled': True}
    return reader, config


def call(config, now=T, room=20.8, water=30, boiler=False, gates=None, sample=None):
    state, _, normal_gates = inputs(now, room=room)
    state['heatpump']['boiler_temperature'] = water
    if sample is not None:
        state['heatpump']['sample_time'] = sample.isoformat()
    state['settings'].update(boiler_on=boiler, heating_on=not boiler)
    return service_plan(config, state, gates or normal_gates, now, 'heating', 45)


@pytest.mark.parametrize('hour', [9, 10, 12, 14, 15, 23])
def test_no_ordinary_unneeded_dhw(tmp_path, tng_connect, hour):
    _, config = configured(tmp_path, tng_connect)
    result = call(config, T.replace(hour=hour), water=26)
    assert result['mode'] == 'heating'
    assert result['target_c'] == 45


def test_cold_room_can_heat_then_requests_restore_at_thirty_minutes(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    assert call(config)['mode'] == 'boiler'
    assert call(config, T+timedelta(minutes=29), water=35)['mode'] == 'boiler'
    result = call(config, T+timedelta(minutes=30), water=36)
    assert result['mode'] == 'heating'
    assert result['info']['phase'] == 'recovering'
    assert result['info']['reason'] == 'block_finished_restore_heating'


def test_restart_does_not_extend_block(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    call(config)
    # New Config/Planner instances read persisted state at the same path.
    other = deepcopy(config)
    assert call(other, T+timedelta(minutes=31))['mode'] == 'heating'


@pytest.mark.parametrize('room', [20.6, 20.5])
def test_room_floor(tmp_path, tng_connect, room):
    _, config = configured(tmp_path, tng_connect)
    call(config)
    assert call(config, T+timedelta(minutes=5), room=room)['mode'] == 'heating'


def test_falling_room_interrupts_without_reaching_floor(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    assert call(config, room=20.9)['mode'] == 'boiler'
    result = call(config, T+timedelta(minutes=15), room=20.7)
    assert result['mode'] == 'heating' and result['info']['room_falling']


def test_cooldown_needs_thirty_continuous_confirmed_heating_minutes(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    call(config)
    call(config, T+timedelta(minutes=30), boiler=True)
    for minutes in (35, 40, 45, 50, 55, 60):
        assert call(config, T+timedelta(minutes=minutes))['mode'] == 'heating'
    # Recovery first clears on minute65; a new request is allowed afterwards.
    assert call(config, T+timedelta(minutes=65))['mode'] == 'boiler'


def test_stale_data_interrupts_and_gap_cannot_prove_recovery(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    call(config)
    assert call(config, T+timedelta(minutes=20), sample=T)['mode'] == 'heating'
    assert call(config, T+timedelta(minutes=40))['mode'] == 'heating'


def test_no_continuous_reheat_after_ready_at_deadline(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    end = T.replace(hour=18, minute=0)
    assert call(config, end, room=21.2, water=45)['mode'] == 'heating'
    assert call(config, end+timedelta(minutes=10), room=21.2, water=40)['mode'] == 'heating'


def test_manual_exception_outside_hours_still_has_room_limits(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    now = T.replace(hour=12)
    config.data['tng']['operation']['date_overrides'] = {now.date().isoformat(): {
        'default_mode': 'heating', 'schedule': [], 'owner_boiler_priority': {
            'start': now.isoformat(), 'end': (now+timedelta(hours=1)).isoformat(), 'temperature': 45}}}
    assert call(config, now)['mode'] == 'boiler'
    assert call(config, now+timedelta(minutes=5), room=20.6)['mode'] == 'heating'


def test_inherited_native_block_does_not_restart_clock(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    _, _, gates = inputs(T)
    gates['basic']['last_post_at'] = (T-timedelta(minutes=40)).isoformat()
    assert call(config, T, boiler=True, gates=gates)['mode'] == 'heating'


def test_target_is_45_and_legacy_50_catchup_is_replaced(tmp_path, tng_connect):
    reader, config = configured(tmp_path, tng_connect)
    reader.comfort_state = dict(active=True)
    state, _, _ = inputs(T, room=20.8)
    state['heatpump']['boiler_temperature'] = 30
    result = ThermalPlanner().prepare_tng(reader, state, T)
    assert result['mode'] == 'boiler' and result['boiler_temperature'] == 45
    assert result['dhw_catchup']['reason'] == 'deadline_service_replaces_legacy_catchup'
    assert reader.comfort_state['active']


def test_explicit_hygiene_and_off_preserved(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    state, _, gates = inputs(T)
    state['heatpump']['boiler_temperature'] = 30
    config.data['tng']['operation']['date_overrides'] = {T.date().isoformat(): {'hygiene': True}}
    assert service_plan(config, state, gates, T, 'boiler', 55) is None
    assert service_plan(config, state, gates, T, 'off', 45)['mode'] == 'off'


def test_prices_select_early_only_for_material_advantage_and_losses(tmp_path, tng_connect, monkeypatch):
    _, config = configured(tmp_path, tng_connect)
    payload = curve()
    payload['periods'] = [dict(p, price_total_czk_kwh=10) for p in payload['periods']]
    for p in payload['periods'][:12]:
        p['price_total_czk_kwh'] = 3
    monkeypatch.setattr('hec.controller.dhw_service.load_priced_day', lambda *args: payload)
    now = BASE.replace(hour=0)
    model = response_model({}, now)
    early = plan_event(config, now, 30, 21.2, model)
    assert early['reason'] == 'cheaper_earlier_loss_adjusted_estimate'
    assert early['start'] < early['final_check'] < early['deadline']
    for p in payload['periods']:
        p['price_total_czk_kwh'] = 10
    late = plan_event(config, now, 30, 21.2, model)
    assert late['reason'] == 'just_in_time_no_material_early_advantage'
    assert late['start'] > early['start']
    monkeypatch.setattr('hec.controller.dhw_service.load_priced_day', lambda *args: {})
    assert not plan_event(config, now, 30, 21.2, model)['prices_valid']


def test_response_evidence_requires_distinct_confirmed_samples(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    for i in range(5):
        call(config, T+timedelta(minutes=i*5), water=30+i, boiler=True)
    saved = read_json(config.data_dir/'dhw-service-state.json', {})
    assert response_model(saved, T+timedelta(minutes=20))['heat_rates_basis'] == 'observed_cloud_response_estimate'
    assert response_model(saved, T+timedelta(days=8))['heat_rates_basis'] == 'fallback_estimate'


def test_scheduler_wakes_existing_thread_and_stop_interrupts_wait():
    class Reader:
        name = 'tng'
        status = type('Status', (), {'interval_seconds': 3600})()
        _next_at = 0
        def interval_seconds(self):
            return 3600
        def poll(self):
            return None
        def schedule_next(self, now):
            self._next_at = now+3600
    first, second = Event(), Event()
    count = []
    def accepted(*args):
        count.append(1)
        (first if len(count) == 1 else second).set()
    scheduler = Scheduler([Reader()], on_sample=accepted)
    scheduler.start()
    try:
        assert first.wait(2)
        scheduler.wake('tng')
        assert second.wait(2)
        assert len(scheduler._threads) == 1
    finally:
        scheduler.stop(2)
    assert not scheduler._threads


def test_pending_gate_accumulates_no_confirmed_recovery(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    call(config)
    call(config, T+timedelta(minutes=30), boiler=True)
    _, _, gates = inputs(T)
    gates['basic']['awaiting_confirmation'] = True
    for minutes in range(35, 76, 5):
        result = call(config, T+timedelta(minutes=minutes), gates=gates)
        assert result['mode'] == 'heating'
        assert result['info']['confirmed_heating_minutes'] == 0


def test_boundaries_and_pending_confirmation_use_existing_reader(tmp_path, tng_connect):
    reader, _ = configured(tmp_path, tng_connect)
    reader.dhw_service_status = dict(phase='heating_water', next_action_at=(T+timedelta(minutes=7)).isoformat())
    assert reader.interval_seconds() == 60
    assert reader._next_boundary_seconds(T) <= 7*60
    reader.dhw_service_status = {}
    reader.change_gate['basic']['awaiting_confirmation'] = True
    assert reader.interval_seconds() == 60


def test_wrong_day_price_cannot_claim_economic_window(tmp_path, tng_connect, monkeypatch):
    _, config = configured(tmp_path, tng_connect)
    monkeypatch.setattr('hec.controller.dhw_service.load_priced_day', lambda *args: curve('2020-01-01'))
    result = plan_event(config, BASE.replace(hour=0), 30, 20.8, response_model({}, BASE))
    assert not result['prices_valid']
    assert result['reason'] == 'just_in_time_unknown_prices'


def test_first_late_evaluation_does_not_invent_executed_cheap_night(tmp_path, tng_connect, monkeypatch):
    _, config = configured(tmp_path, tng_connect)
    payload = curve()
    for i, p in enumerate(payload['periods']):
        p['price_total_czk_kwh'] = 1 if i < 8 else 10
    monkeypatch.setattr('hec.controller.dhw_service.load_priced_day', lambda *args: payload)
    now = BASE.replace(hour=4, minute=30)
    result = plan_event(config, now, 26, 20.8, response_model({}, now))
    assert datetime.fromisoformat(result['start']) >= now
    assert result['reason'] == 'late_readiness_recovery'
    assert result['capacity_warning']


def test_completed_readiness_does_not_raise_late_capacity_alarm(tmp_path, tng_connect):
    reader, config = configured(tmp_path, tng_connect)
    reader.comfort_state = dict(active=True)
    now = T.replace(hour=18, minute=5)
    state, _, _ = inputs(now, room=20.8)
    state['heatpump']['boiler_temperature'] = 45
    plan = ThermalPlanner().prepare_tng(reader, state, now)
    assert plan['dhw_service']['complete']
    assert not any(a['code'] == 'dhw_readiness_at_risk' for a in plan['alerts'])


def test_warm_morning_leftovers_do_not_skip_evening_preparation(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    assert call(config, T.replace(hour=9, minute=30), water=46)['mode'] == 'heating'
    result = call(config, T, water=30)
    assert result['mode'] == 'boiler'
    assert not result['info']['complete']


def test_large_draw_after_early_ready_reopens_before_final_check(tmp_path, tng_connect):
    _, config = configured(tmp_path, tng_connect)
    call(config, T.replace(hour=16, minute=15), water=45)
    result = call(config, T.replace(hour=17, minute=0), water=26)
    assert result['mode'] == 'boiler'
    assert not result['info']['complete']
