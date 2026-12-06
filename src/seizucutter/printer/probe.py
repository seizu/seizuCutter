"""TCP probe for the help text on connection errors (spec 13.1)."""
import socket


def tcp_reachable(host: str, port: int = 8883, timeout: float = 2.0) -> bool:
    """True if a TCP connection to host:port can be established. No MQTT, no ping."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
