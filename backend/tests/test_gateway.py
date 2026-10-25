"""Connect by trading mode: Live only when the server sets it up; each mode starts its Gateway and waits for its login."""

import asyncio

import pytest

from app import gateway
from app.desk import Desk
from app.errors import DeskError, GatewayUnreachable


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def unit(monkeypatch):
    """A managed paper Gateway whose systemd calls are recorded instead of run."""
    calls: list[str] = []
    state = {"active": False}

    async def unit_active(name):
        calls.append(f"is-active {name}")
        return state["active"]

    async def start_unit(name):
        calls.append(f"start {name}")
        state["active"] = True

    async def stop_unit(name):
        calls.append(f"stop {name}")
        state["active"] = False

    monkeypatch.setenv("DESK_PAPER_UNIT", "ibgateway-paper")
    monkeypatch.delenv("DESK_LIVE_UNIT", raising=False)
    monkeypatch.delenv("DESK_LIVE_ACCOUNT", raising=False)
    monkeypatch.setattr(gateway, "unit_active", unit_active)
    monkeypatch.setattr(gateway, "start_unit", start_unit)
    monkeypatch.setattr(gateway, "stop_unit", stop_unit)
    monkeypatch.setattr(gateway, "RETRY_SECONDS", 0)
    return calls, state


def _fake_connect(desk, failures, error=GatewayUnreachable):
    seen = []

    async def connect(host, port, client_id, mode="paper", account=""):
        seen.append((host, port, client_id))
        if len(seen) <= failures:
            raise error("Gateway did not connect. Connection refused")
        desk.mode = mode

    desk.connect = connect
    return seen


def test_live_is_refused_and_shown_disabled_until_the_server_sets_it_up(monkeypatch):
    monkeypatch.delenv("DESK_LIVE_UNIT", raising=False)
    monkeypatch.delenv("DESK_LIVE_ACCOUNT", raising=False)
    with pytest.raises(DeskError, match="not set up"):
        gateway.target("live")
    modes = gateway.modes()
    assert modes["paper"]["enabled"] is True
    assert modes["live"]["enabled"] is False
    assert "not set up" in modes["live"]["reason"]
    # A unit with no account, or an account with no unit, is still off.
    monkeypatch.setenv("DESK_LIVE_UNIT", "ibgateway-live")
    assert gateway.modes()["live"]["enabled"] is False
    monkeypatch.delenv("DESK_LIVE_UNIT")
    monkeypatch.setenv("DESK_LIVE_ACCOUNT", "U1234567")
    assert gateway.modes()["live"]["enabled"] is False


def test_live_target_comes_from_the_server(monkeypatch):
    monkeypatch.setenv("DESK_LIVE_UNIT", "ibgateway-live")
    monkeypatch.setenv("DESK_LIVE_ACCOUNT", " u1234567 ")
    live = gateway.target("live")
    assert (live.mode, live.port, live.unit, live.account) == ("live", 4001, "ibgateway-live", "U1234567")
    modes = gateway.modes()
    assert modes["live"]["enabled"] is True
    assert modes["live"]["account"] == "U1234567"


def test_live_connect_message_is_refused_before_anything_starts(unit):
    calls, _ = unit
    desk = Desk()

    async def go():
        with pytest.raises(DeskError, match="not set up"):
            await desk.control({"type": "connect", "mode": "live"})

    _run(go())
    assert calls == []
    assert desk.connecting is False


def test_paper_target_comes_from_config_not_the_page(monkeypatch):
    monkeypatch.delenv("DESK_PAPER_UNIT", raising=False)
    paper = gateway.target("paper")
    assert (paper.host, paper.port, paper.client_id, paper.unit) == ("127.0.0.1", 4002, 1, "")
    monkeypatch.setenv("DESK_PAPER_PORT", "7497")
    assert gateway.target("paper").port == 7497


def test_paper_connect_starts_gateway_and_waits_for_login(unit):
    calls, _ = unit
    desk = Desk()
    seen = _fake_connect(desk, failures=2)
    _run(desk.connect_mode("paper"))
    assert "start ibgateway-paper" in calls
    assert len(seen) == 3
    assert desk.mode == "paper"
    assert desk.store.get_setting(gateway.WANT_KEY) == "paper"


def test_running_gateway_is_not_started_again(unit):
    calls, state = unit
    state["active"] = True
    desk = Desk()
    _fake_connect(desk, failures=0)
    _run(desk.connect_mode("paper"))
    assert not any(call.startswith("start") for call in calls)


def test_refused_account_is_not_retried(unit):
    desk = Desk()
    seen = _fake_connect(desk, failures=5, error=DeskError)
    with pytest.raises(DeskError):
        _run(desk.connect_mode("paper"))
    assert len(seen) == 1


def test_login_gives_up_after_the_wait(unit, monkeypatch):
    monkeypatch.setattr(gateway, "LOGIN_WAIT_SECONDS", 0)
    desk = Desk()
    _fake_connect(desk, failures=99)
    with pytest.raises(GatewayUnreachable):
        _run(desk.connect_mode("paper"))
    assert "did not finish logging in" in desk.message


def test_disconnect_stops_gateway_and_forgets_it(unit):
    calls, state = unit
    desk = Desk()
    _fake_connect(desk, failures=0)

    async def go():
        await desk.connect_mode("paper")
        await desk.disconnect_mode()

    _run(go())
    assert calls[-1] == "stop ibgateway-paper"
    assert state["active"] is False
    assert desk.store.get_setting(gateway.WANT_KEY) == ""
    assert desk.mode == "down"
    assert "stopped" in desk.message


def test_disconnect_while_logging_in_cancels_the_connect(unit, monkeypatch):
    monkeypatch.setattr(gateway, "RETRY_SECONDS", 0.05)
    desk = Desk()
    _fake_connect(desk, failures=10_000)

    async def go():
        desk.start_connect("paper")
        await asyncio.sleep(0.2)
        assert desk.connecting is True
        await desk.disconnect_mode()

    _run(go())
    assert desk.connecting is False
    assert desk.mode == "down"


def test_second_connect_while_logging_in_is_refused(unit, monkeypatch):
    monkeypatch.setattr(gateway, "RETRY_SECONDS", 0.05)
    desk = Desk()
    _fake_connect(desk, failures=10_000)

    async def go():
        desk.start_connect("paper")
        with pytest.raises(DeskError, match="Already connecting"):
            desk.start_connect("paper")
        await desk.disconnect_mode()

    _run(go())


def test_restart_resumes_only_when_left_connected(unit):
    desk = Desk()
    seen = _fake_connect(desk, failures=0)
    _run(desk.resume_gateway())
    assert seen == []
    desk.store.set_setting(gateway.WANT_KEY, "paper")
    _run(desk.resume_gateway())
    assert len(seen) == 1
    assert desk.mode == "paper"


def test_unmanaged_paper_connects_once_without_systemd(monkeypatch):
    monkeypatch.delenv("DESK_PAPER_UNIT", raising=False)
    desk = Desk()
    seen = _fake_connect(desk, failures=0)
    _run(desk.connect_mode("paper"))
    assert seen == [("127.0.0.1", 4002, 1)]
    assert desk.store.get_setting(gateway.WANT_KEY) is None


def test_state_carries_the_mode_picker():
    payload = Desk().state()
    assert payload["gateway"]["modes"]["live"]["enabled"] is False
    assert payload["gateway"]["connecting"] is False


@pytest.fixture
def both(unit, monkeypatch):
    """Paper and live Gateways on the server, each its own recorded unit."""
    calls, _ = unit
    active: set[str] = set()

    async def unit_active(name):
        calls.append(f"is-active {name}")
        return name in active

    async def start_unit(name):
        calls.append(f"start {name}")
        active.add(name)

    async def stop_unit(name):
        calls.append(f"stop {name}")
        active.discard(name)

    monkeypatch.setenv("DESK_LIVE_UNIT", "ibgateway-live")
    monkeypatch.setenv("DESK_LIVE_ACCOUNT", "U1234567")
    monkeypatch.setattr(gateway, "unit_active", unit_active)
    monkeypatch.setattr(gateway, "start_unit", start_unit)
    monkeypatch.setattr(gateway, "stop_unit", stop_unit)
    return calls, active


def test_switching_to_live_logs_paper_out_first(both):
    calls, active = both
    desk = Desk()
    _fake_connect(desk, failures=0)
    _run(desk.connect_mode("paper"))
    assert active == {"ibgateway-paper"}
    _run(desk.connect_mode("live"))
    assert active == {"ibgateway-live"}
    assert calls.index("stop ibgateway-paper") < calls.index("start ibgateway-live")
    assert desk.mode == "live"
    assert desk.store.get_setting(gateway.WANT_KEY) == "live"


def test_disconnect_from_live_stops_the_live_gateway(both):
    calls, active = both
    desk = Desk()
    _fake_connect(desk, failures=0)
    _run(desk.connect_mode("live"))
    _run(desk.disconnect_mode())
    assert "stop ibgateway-live" in calls
    assert active == set()
    assert desk.store.get_setting(gateway.WANT_KEY) == ""


def test_restart_resumes_live_when_left_on_live(both):
    calls, _ = both
    desk = Desk()
    seen = _fake_connect(desk, failures=0)
    desk.store.set_setting(gateway.WANT_KEY, "live")
    _run(desk.resume_gateway())
    assert "start ibgateway-live" in calls
    assert seen == [("127.0.0.1", 4001, 1)]
    assert desk.mode == "live"


def test_restart_does_not_resume_live_once_the_server_turns_it_off(unit):
    calls, _ = unit
    desk = Desk()
    seen = _fake_connect(desk, failures=0)
    desk.store.set_setting(gateway.WANT_KEY, "live")
    _run(desk.resume_gateway())
    assert seen == []
    assert not any(call.startswith("start") for call in calls)


def test_live_login_waits_for_the_phone_approval_past_the_paper_deadline(both, monkeypatch):
    """A live login waits on IBKR Mobile as long as the Gateway runs. Giving up invited a restart that cancelled the push."""
    monkeypatch.setattr(gateway, "LOGIN_WAIT_SECONDS", 0)
    monkeypatch.setattr(gateway, "APPROVAL_HINT_SECONDS", 0)
    monkeypatch.setattr(gateway, "RETRY_SECONDS", 0)
    desk = Desk()
    sent = []
    desk.alerts.notify = lambda text, **kw: sent.append(text) or True
    seen_while_waiting = []
    real_send = desk._send

    async def send(message):
        seen_while_waiting.append((desk.message, desk.approval_since))
        await real_send(message)

    desk._send = send
    seen = _fake_connect(desk, failures=5)
    _run(desk.connect_mode("live"))
    assert len(seen) == 6 and desk.mode == "live"
    assert any(message == gateway.APPROVAL_MESSAGE and since for message, since in seen_while_waiting)
    # One Telegram nudge for the wait, plus the usual "logging in" heads-up when the unit started.
    assert sum("waiting for your approval" in text for text in sent) == 1
    assert desk.approval_since is None


def test_live_login_still_stops_when_the_gateway_stops(both, monkeypatch):
    calls, active = both
    monkeypatch.setattr(gateway, "RETRY_SECONDS", 0)
    desk = Desk()

    async def connect(host, port, client_id, mode="paper", account=""):
        active.discard("ibgateway-live")
        raise GatewayUnreachable("Gateway did not connect. Connection refused")

    desk.connect = connect
    with pytest.raises(DeskError, match="stopped while logging in"):
        _run(desk.connect_mode("live"))
    assert desk.approval_since is None
