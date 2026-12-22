"""Identify the client behind a request."""

from ipaddress import IPv6Address, ip_address, ip_network


def client_key(host: str | None) -> str:
    """Return the limit key of an address, or the host itself if it is no address.

    IPv6 addresses share a key per /64 network, because one subscriber controls all of it.
    """
    try:
        address = ip_address(host or "")
    except ValueError:
        return host or "unknown"
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is None:
            return str(ip_network((address.packed, 64), strict=False))
        address = address.ipv4_mapped
    return str(address)
