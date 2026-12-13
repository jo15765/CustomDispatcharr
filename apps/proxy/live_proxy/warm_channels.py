"""Keep the nine lineup channels connected between viewers.

The provider socket for every other channel still closes when the last
viewer leaves. These channels stay up so the next open can start on a
picture that is already in the buffer.
"""

from __future__ import annotations

WARM_CHANNEL_IDS = frozenset({
    116162,  # ABC 2 WSB
    116156,  # NBC
    116158,  # FOX 5
    116161,  # CBS WANF
    105052,  # ESPN
    105049,  # ESPN 2
    104497,  # SEC Network
    105369,  # ACC Network
    105045,  # ESPN U
})

_uuids = None


def warm_channel_uuids():
    """UUID strings for the lineup channels. Empty when the lookup cannot run."""
    global _uuids
    if _uuids is not None:
        return _uuids
    try:
        from apps.channels.models import Channel

        found = frozenset(
            str(value)
            for value in Channel.objects.filter(id__in=WARM_CHANNEL_IDS).values_list(
                "uuid", flat=True
            )
        )
    except Exception:
        return frozenset()
    _uuids = found
    return _uuids


def channel_stays_open(channel_id):
    """True when this proxy channel should keep its provider connection."""
    if not channel_id:
        return False
    return str(channel_id) in warm_channel_uuids()
