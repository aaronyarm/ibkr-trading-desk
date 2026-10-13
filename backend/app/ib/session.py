"""Paper-port gate and reconnect timing for the Gateway socket."""

from app.errors import DeskError

PAPER_PORTS = {7497, 4002}
LIVE_PORTS = {7496, 4001}


def assert_local_paper(host: str, port: int) -> None:
    if host not in {"127.0.0.1", "localhost"}:
        raise DeskError("The desk only connects to Gateway on this computer.")
    if port in LIVE_PORTS or port not in PAPER_PORTS:
        raise DeskError(
            "That port is not a paper session. Use 4002 for IB Gateway paper or 7497 for TWS paper."
        )


def reconnect_delay(attempt: int) -> float:
    return float(min(15, 2 ** min(max(attempt, 0), 4)))
