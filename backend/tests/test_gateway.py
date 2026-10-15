"""Connect by trading mode: Live refused, Paper starts the server's Gateway and waits for its login."""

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
    monkeypatch.setattr(gateway, "unit_active", unit_active)
    monkeypatch.setattr(gateway, "start_unit", start_unit)
    monkeypatch.setattr(gateway, "stop_unit", stop_unit)
    monkeypatch.setattr(gateway, "RETRY_SECONDS", 0)
    return calls, state


def _fake_connect(desk, failures, error=GatewayUnreachable):
    seen = []

    async def connect(host, port, client_id):
        seen.append((host, port, client_id))
        if len(seen) <= failures:
            raise error("Gateway did not connect. Connection refused")
        desk.mode = "paper"

    desk.connect = connect
    return seen


def test_live_is_refused_and_shown_disabled():
    with pytest.raises(DeskError, match="Live trading is off"):
        gateway.target("live")
    modes = gateway.modes()
    assert modes["paper"]["enabled"] is True
    assert modes["live"]["enabled"] is False
    assert "paper QA" in modes["live"]["reason"]


def test_live_connect_message_is_refused_before_anything_starts(unit):
    calls, _ = unit
    desk = Desk()

    async def go():
        with pytest.raises(DeskError, match="Live trading is off"):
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
