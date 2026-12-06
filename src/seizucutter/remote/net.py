"""Network addresses of the PC for the phone remote control."""
import ipaddress
import socket

from seizucutter.remote.server import is_private

LOOPBACK = "127.0.0.1"
# Any public address: only selects the network card of the default route, nothing is sent.
DEFAULT_ROUTE_TARGET = "8.8.8.8"


def local_addresses(printer_host: str = "") -> list[str]:
    """Private IPv4 addresses of this PC, the most likely one first, otherwise only 127.0.0.1.

    Order (05.12.2026): the address on the route to the printer (the phone is in the same home
    network as the printer), then the one on the default route, then the addresses of the host
    name. The host name alone yields 127.0.1.1 on Debian and Ubuntu, so the QR code showed 127.0.0.1.
    A printer given as a host name is skipped, so that no DNS request blocks the UI.
    """
    candidates = [_route_address(t) for t in (_ip_literal(printer_host), DEFAULT_ROUTE_TARGET) if t]
    candidates += sorted(_hostname_addresses(), key=_rank)
    found: list[str] = []
    for address in candidates:
        if address and _usable(address) and address not in found:
            found.append(address)
    return found or [LOOPBACK]


def _route_address(target: str) -> str | None:
    """Own IPv4 address on the route to target. A UDP connect sends no packet."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((target, 9))
            return str(s.getsockname()[0])
    except OSError:
        return None


def _hostname_addresses() -> set[str]:
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return set()
    return {str(info[4][0]) for info in infos}


def _ip_literal(host: str) -> str | None:
    """host if it is an IPv4 address, otherwise None (no name resolution)."""
    try:
        return str(ipaddress.IPv4Address(host.strip()))
    except (ipaddress.AddressValueError, AttributeError):
        return None


def _usable(address: str) -> bool:
    return is_private(address) and not address.startswith("127.")


def _rank(address: str) -> tuple[int, tuple[int, ...]]:
    """Home network (192.168) before 10.x before 172.16 to 31 (often virtual adapters), then numerically."""
    parts = tuple(int(p) for p in address.split("."))
    group = 0 if parts[0] == 192 else 1 if parts[0] == 10 else 2
    return group, parts
