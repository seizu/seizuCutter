"""Firewall help for the phone remote control: commands per operating system.

SeizuCutter does not run these commands, the user runs them with admin rights.
"""
import ipaddress
import os
import re
import subprocess
import sys

# Private network that contains the PC address, for the Linux rules when the real network is unknown
_PRIVATE_BLOCKS = ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")
_MAC_FIREWALL = "/usr/libexec/ApplicationFirewall/socketfilterfw"
# "inet 192.168.1.23/24" in the output of "ip -o -4 addr show"
_IP_INET = re.compile(r"\binet (\d{1,3}(?:\.\d{1,3}){3})/(\d{1,2})\b")


def platform_name(platform: str | None = None) -> str:
    """windows, macos or linux (everything else counts as Linux)."""
    p = sys.platform if platform is None else platform
    if p.startswith("win"):
        return "windows"
    if p == "darwin":
        return "macos"
    return "linux"


def private_block(address: str) -> str:
    """The private network of the address.

    A public IPv4 address gets its /24, everything else (loopback, no IPv4) 192.168.0.0/16.
    """
    try:
        ip = ipaddress.IPv4Address(address)
    except ipaddress.AddressValueError:
        return _PRIVATE_BLOCKS[0]
    block = next((b for b in _PRIVATE_BLOCKS if ip in ipaddress.IPv4Network(b)), None)
    if block:
        return block
    if ip.is_global:
        return str(ipaddress.IPv4Network(f"{address}/24", strict=False))
    return _PRIVATE_BLOCKS[0]


def _ip_addr_output() -> str | None:
    """Output of "ip -o -4 addr show" (Linux), None if the command is missing or fails."""
    try:
        result = subprocess.run(["ip", "-o", "-4", "addr", "show"], capture_output=True, text=True,
                                timeout=2, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def local_network(address: str, ip_output: str | None = None) -> str | None:
    """The real network of the address from the subnet mask of its interface, e.g. 192.168.1.0/24.

    Reads "ip -o -4 addr show" unless ip_output is given. None if the address is not found or
    the prefix is /31 or /32 (point to point, the phone would be locked out).
    """
    text = _ip_addr_output() if ip_output is None else ip_output
    if not text:
        return None
    for ip, prefix in _IP_INET.findall(text):
        if ip == address and int(prefix) <= 30:
            return str(ipaddress.IPv4Network(f"{ip}/{prefix}", strict=False))
    return None


def firewall_commands(platform: str, port: int, address: str, python: str | None = None) -> list[str]:
    """Commands that allow the phone to reach the port, only in the home network where possible.

    Windows: rule for the port, private profile, local subnet only (cmd as administrator).
    macOS: the application firewall only knows programs, so the real Python binary is allowed.
    Linux: one command for ufw and one for firewalld, both only for the network of the PC
    (real subnet mask, otherwise the private block of the address).
    """
    if platform == "windows":
        return [f'netsh advfirewall firewall add rule name="SeizuCutter Phone" dir=in action=allow '
                f"protocol=TCP localport={port} profile=private remoteip=localsubnet"]
    if platform == "macos":
        exe = os.path.realpath(python or sys.executable)
        return [f'sudo {_MAC_FIREWALL} --add "{exe}"', f'sudo {_MAC_FIREWALL} --unblockapp "{exe}"']
    network = local_network(address) or private_block(address)
    rich = f'rule family="ipv4" source address="{network}" port port="{port}" protocol="tcp" accept'
    return [f"sudo ufw allow from {network} to any port {port} proto tcp",
            f"sudo firewall-cmd --permanent --add-rich-rule='{rich}' && sudo firewall-cmd --reload"]
