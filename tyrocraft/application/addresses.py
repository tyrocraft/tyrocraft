"""The addresses that a token is limited to: IP addresses and networks, as text."""

from ipaddress import IPv4Network, IPv6Network, collapse_addresses, ip_address, ip_network
from typing import Any, List, Optional, Union

from .errors import BadRequest

#: So many can be given for one token
MOST = 20

_Network = Union[IPv4Network, IPv6Network]


def networks(given: Any) -> Optional[List[str]]:
    """``given`` addresses and networks, checked and as they are kept; None: no limit.

    Raises:
        BadRequest: One is misspelled, or limits nothing: none may be ignored
    """
    if given is None:
        return None
    if not isinstance(given, (list, tuple)) or not 0 < len(given) <= MOST:
        raise BadRequest(f"only_from: a list of 1 to {MOST} addresses or networks, or nothing")
    found: List[str] = []
    for one in given:
        try:
            if not isinstance(one, str):
                raise ValueError("it is no text")
            network = ip_network(one.strip())
            if "%" in one:
                raise ValueError("leave out the part from %")
        except ValueError as e:
            raise BadRequest(
                f"only_from: {one!r} is no IP address or network, such as 192.0.2.7 or "
                f"192.0.2.0/24: {e}"
            ) from None
        if isinstance(network, IPv6Network) and network.network_address.ipv4_mapped:
            raise BadRequest(f"only_from: write {one!r} as an IPv4 address")
        if network.prefixlen == 0:
            raise BadRequest(f"only_from: {one!r} is every address, so it limits nothing")
        if (text := _text(network)) not in found:
            found.append(text)
    return found


def allows(only_from: Optional[List[str]], address: Optional[str]) -> bool:
    """Whether a token limited to ``only_from`` works from ``address``. Not if that isn't known."""
    if only_from is None:
        return True
    try:
        here = ip_address((address or "").partition("%")[0])
    except ValueError:
        return False
    return any(here in ip_network(one) for one in only_from)


def common(first: Optional[List[str]], second: Optional[List[str]]) -> Optional[List[str]]:
    """What both allow. An empty list allows nothing."""
    if first is None or second is None:
        return second if first is None else first
    a, b = [ip_network(x) for x in first], [ip_network(x) for x in second]
    narrower = [x for x in a if _within(x, b)] + [x for x in b if _within(x, a)]
    return list(dict.fromkeys(_text(x) for x in narrower))


def within(only_from: List[str], limit: Optional[List[str]]) -> bool:
    """Whether ``limit`` allows every address that ``only_from`` does."""
    if limit is None:
        return True
    limits = [ip_network(one) for one in limit]
    limits = [  # two halves are as good as the whole
        *collapse_addresses(one for one in limits if isinstance(one, IPv4Network)),
        *collapse_addresses(one for one in limits if isinstance(one, IPv6Network)),
    ]
    return all(_within(ip_network(one), limits) for one in only_from)


def _within(network: _Network, others: List[_Network]) -> bool:
    return any(
        network.subnet_of(other)  # type: ignore[arg-type]
        for other in others
        if other.version == network.version
    )


def _text(network: _Network) -> str:
    alone = network.prefixlen == network.max_prefixlen
    return str(network.network_address if alone else network)
