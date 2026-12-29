"""Announce and find receivers with mDNS."""

import hashlib
import socket
import time
import uuid
from dataclasses import dataclass

from zeroconf import ServiceBrowser, ServiceInfo, Zeroconf

from .packets import VERSION

SERVICE = "_udpaudio._udp.local."


@dataclass(frozen=True)
class Found:
    """A receiver that answered the search."""

    name: str
    id: str
    version: int
    outputs: int
    address: str
    port: int


def make_id(port: int) -> str:
    """Return an id that stays the same for this computer and port."""
    return hashlib.sha256(f"{uuid.getnode()}:{port}".encode()).hexdigest()[:12]


def announce(name: str, address: str, port: int, outputs: int) -> Zeroconf:
    """Announce a receiver until the returned object is closed."""
    zeroconf = Zeroconf(interfaces=[address])
    receiver_id = make_id(port)
    info = ServiceInfo(
        SERVICE,
        f"{name}.{SERVICE}",
        port=port,
        addresses=[socket.inet_aton(address)],
        properties={"id": receiver_id, "ver": str(VERSION), "out": str(outputs), "model": "uas reference receiver"},
        server=f"uas-{receiver_id}.local.",
    )
    zeroconf.register_service(info, allow_name_change=True)
    return zeroconf


def read_info(info: ServiceInfo) -> Found | None:
    """Return the announced receiver, or None if a required key is missing or unusable."""
    texts = {key: value for key, value in info.decoded_properties.items() if value}
    version, outputs = texts.get("ver", ""), texts.get("out", "")
    addresses = info.parsed_addresses()
    if "id" not in texts or not version.isdecimal() or outputs not in ("1", "2") or not addresses:
        return None
    name = info.name.removesuffix(f".{SERVICE}")
    return Found(name, texts["id"], int(version), int(outputs), addresses[0], info.port)


def find(address: str, seconds: float = 2.0) -> list[Found]:
    """Search the network of the adapter with this address."""
    names: set[str] = set()

    def on_change(zeroconf, service_type, name, state_change) -> None:
        names.add(name)

    with Zeroconf(interfaces=[address]) as zeroconf:
        ServiceBrowser(zeroconf, SERVICE, handlers=[on_change])
        time.sleep(seconds)
        infos = [zeroconf.get_service_info(SERVICE, name) for name in sorted(names)]
    return [found for info in infos if info and (found := read_info(info))]
