"""Shared Git destination validation and DNS pinning policy."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlsplit, urlunsplit


async def resolve_destination(url: str) -> tuple[str, str]:
    """Validate every DNS answer and pin allowed addresses for libcurl.

    Args:
        url: HTTPS Git URL without userinfo.

    Returns:
        Canonical URL and libcurl resolve entry.

    Raises:
        ValueError: URL, policy or network destination is disallowed.
        RuntimeError: Hostname resolution failed.
    """
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ValueError("Git fetch requires an HTTPS URL without embedded credentials or fragments")
    if "%" in parsed.hostname:
        raise ValueError("Scoped Git addresses are not allowed")
    literal = False
    try:
        host = str(ipaddress.ip_address(parsed.hostname))
        literal = True
    except ValueError:
        host = parsed.hostname.encode("idna").decode("ascii").lower()
    port = parsed.port or 443
    if not 0 < port < 65536:
        raise ValueError("Invalid Git HTTPS port")
    try:
        networks = [
            ipaddress.ip_network(c.strip())
            for c in os.environ.get("APME_GIT_PRIVATE_CIDRS", "").split(",")
            if c.strip()
        ]
    except ValueError:
        raise ValueError("Invalid APME_GIT_PRIVATE_CIDRS setting") from None
    if literal:
        resolved = [host]
    else:
        try:
            answers = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError:
            raise RuntimeError("Git hostname resolution failed") from None
        resolved = [str(answer[4][0]) for answer in answers]
    if not resolved:
        raise ValueError("Git hostname has no usable addresses")
    addresses = []
    for resolved_address in resolved:
        address = ipaddress.ip_address(resolved_address)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        # Translation gateways can turn a globally routed IPv6 address into a
        # restricted IPv4 target. Reject standard translation/tunnel ranges.
        if isinstance(address, ipaddress.IPv6Address) and any(
            address in ipaddress.ip_network(prefix)
            for prefix in (
                "64:ff9b::/96",
                "64:ff9b:1::/48",
                "2002::/16",
                "2001::/32",
            )
        ):
            raise ValueError("Git translation and tunnel destinations are restricted")
        prohibited = address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified
        site_local = isinstance(address, ipaddress.IPv6Address) and address.is_site_local
        if prohibited or not (
            (address.is_global and not site_local) or any(address in network for network in networks)
        ):
            raise ValueError("Git destination is restricted by deployment network policy")
        addresses.append(address)
    address_text = ",".join(f"[{a}]" if a.version == 6 else str(a) for a in dict.fromkeys(addresses))
    authority = f"[{host}]" if ":" in host else host
    canonical = urlunsplit(("https", f"{authority}:{port}", parsed.path, parsed.query, ""))
    # Numeric URLs already select their connection address. Older libcurl builds
    # cannot parse an IPv6 host in a resolve entry, even when Git supports the key.
    return canonical, "" if literal else f"{authority}:{port}:{address_text}"
