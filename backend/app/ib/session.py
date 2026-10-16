"""Port gate and reconnect timing for the Gateway socket."""

from app.errors import DeskError

PAPER_PORTS = {7497, 4002}
LIVE_PORTS = {7496, 4001}


def assert_local(host: str, port: int, mode: str = "paper") -> None:
    """Gateway on this computer only, and a port that matches the mode: paper never lands on live."""
    if host not in {"127.0.0.1", "localhost"}:
        raise DeskError("The desk only connects to Gateway on this computer.")
    if mode == "live":
        if port not in LIVE_PORTS:
            raise DeskError("That port is not a live session. Use 4001 for IB Gateway live or 7496 for TWS live.")
        return
    if port in LIVE_PORTS or port not in PAPER_PORTS:
        raise DeskError(
            "That port is not a paper session. Use 4002 for IB Gateway paper or 7497 for TWS paper."
        )


def assert_local_paper(host: str, port: int) -> None:
    assert_local(host, port, "paper")


def reconnect_delay(attempt: int) -> float:
    return float(min(15, 2 ** min(max(attempt, 0), 4)))
