"""Where vramstoker may send a token: the only place in the package that writes an ``Authorization`` header (ADR-0036).

A token goes over ``https://``, or over plain ``http://`` to this machine or a private network: a private IP address, a
single-label name (``rtx3090``, a compose service), or a name under the private suffixes ``guards.py`` answers to. Over
plain ``http://`` to anywhere else it would cross networks nobody here controls in cleartext, so it is held back unless
the host is in ``ARGUS_PLAIN_HTTP_KEY_HOSTS`` (comma-separated ``host`` or ``host:port``), the list argus-cortex keeps
for every client in the suite and reads itself. Nothing is resolved: the URL's host is judged as written.
"""

from __future__ import annotations

import ipaddress
import re
from collections import OrderedDict
from urllib.parse import urlsplit

import structlog
from argus_cortex.net import PLAIN_HTTP_KEY_HOSTS_VAR, plaintext_credential_host

from vramstoker.guards import PRIVATE_SUFFIXES

log = structlog.get_logger("vramstoker.outbound")

_IPV6_PRIVATE = (ipaddress.ip_network("fc00::/7"), ipaddress.ip_network("fe80::/10"))
# Names in plain ASCII: a percent-encoded or Unicode one can reach another host than it reads as.
_NAME = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*")
# 134744072, 0x8080808: no name, but an address in the short forms the C library also takes (both are 8.8.8.8).
_NUMBER = re.compile(r"\d+|0x[0-9a-f]*")

# Reasons already logged: a poll asks every few seconds. Capped so a long-running process cannot keep every host forever.
_TOLD_MAX = 256
_told: OrderedDict[str, None] = OrderedDict()


def is_private_host(host: str) -> bool:
    """Whether *host*, as written, is a private address or a name that only a private network gives."""
    host = host.lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        if not _NAME.fullmatch(host) or _NUMBER.fullmatch(host.rsplit(".", 1)[-1]):
            return False
        return "." not in host or host.endswith(PRIVATE_SUFFIXES)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is None:
            return ip.is_loopback or any(ip in net for net in _IPV6_PRIVATE)
        ip = ip.ipv4_mapped
    return not ip.is_global and not ip.is_multicast


def withheld(url: str) -> str | None:
    """Why no token is sent to *url*, and what to do about it; ``None`` when one may be."""
    try:
        host = plaintext_credential_host(url)
        if host is None or is_private_host(urlsplit(url).hostname or ""):
            return None
    except ValueError:  # no URL at all: nothing would be sent there either
        return "no token is sent to a URL that cannot be read"
    return (
        f"no token is sent to {host} over plain http, where anyone on the way could read it: use https, or add "
        f"{host} to {PLAIN_HTTP_KEY_HOSTS_VAR}"
    )


def bearer(token: str | None, url: str) -> dict[str, str]:
    """The header that carries *token* to *url*: empty without a token, or where one may not go (logged once a host)."""
    if not token:
        return {}
    if why := withheld(url):
        if why in _told:
            _told.move_to_end(why)
        else:
            _told[why] = None
            if len(_told) > _TOLD_MAX:
                _told.popitem(last=False)
            log.warning("token_withheld", reason=why)
        return {}
    return {"Authorization": f"Bearer {token}"}
