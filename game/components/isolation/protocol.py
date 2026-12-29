"""Fixed-shape encoding for everything a worker sends its parent.

A worker runs player code, so its parent treats these bytes as untrusted: no
pickle, a size limit on each message, and nothing accepted that isn't one of the
shapes below.

The per-turn result is tiny, so it is struct-packed: tag byte + two uint16
(quantity, face). The `player` field of a returned Bet is set by the parent from
the known acting player, so it need not cross the wire. The bootstrap handshake
carries two optional strings, as JSON.
"""

import json
import struct

LIAR = object()  # player called liar (algo returned None)
WORKER_ERROR = object()  # bot raised / crashed / timed out -> penalise
VIOLATION = object()  # bot attempted something that expels it -> stop the series

_TAG_BET, _TAG_LIAR, _TAG_ERROR, _TAG_VIOLATION = 0, 1, 2, 3
_FMT = "<BHH"  # tag, quantity, face

MAX_RESULT_BYTES = struct.calcsize(_FMT)
MAX_READY_BYTES = 16 * 1024
_MAX_LABEL_CHARS = 1000


class ProtocolError(ValueError):
    """A worker sent something that isn't a valid message."""


# --- per-turn result ---


def encode_result(action) -> bytes:
    from game.components.bets import Bet

    if action is None:
        return struct.pack(_FMT, _TAG_LIAR, 0, 0)
    if action is WORKER_ERROR:
        return struct.pack(_FMT, _TAG_ERROR, 0, 0)
    if action is VIOLATION:
        return struct.pack(_FMT, _TAG_VIOLATION, 0, 0)
    if isinstance(action, Bet):
        return struct.pack(_FMT, _TAG_BET, int(action.quantity), int(action.face))
    raise TypeError(f"cannot encode result of type {type(action).__name__}")


def decode_result(data: bytes):
    from game.components.bets import Bet

    try:
        tag, quantity, face = struct.unpack(_FMT, data)
    except struct.error as e:
        raise ProtocolError(f"malformed result: {e}") from None
    if tag == _TAG_LIAR:
        return LIAR
    if tag == _TAG_ERROR:
        return WORKER_ERROR
    if tag == _TAG_VIOLATION:
        return VIOLATION
    if tag == _TAG_BET:
        return Bet(quantity, face, None)  # parent fills in player identity
    raise ProtocolError(f"unknown result tag {tag}")


# --- bootstrap handshake ---


def _label(field: str, value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"player {field} must be a string, not {type(value).__name__}")
    text = str.__str__(value)  # an exact str, whatever a subclass overrides
    text.encode("utf-8")  # raises on lone surrogates, which nothing downstream can print
    return text[:_MAX_LABEL_CHARS]


def encode_ready(name, avatar) -> bytes:
    """The worker loaded its player. Raises if either value isn't a string or None."""
    return json.dumps({"name": _label("name", name), "avatar": _label("avatar", avatar)}).encode()


def encode_violation(event: str) -> bytes:
    """The player attempted something that expels it while being loaded."""
    return json.dumps({"violation": event}).encode()


def decode_ready(data: bytes) -> tuple[str, str | None, str | None]:
    """Return ("ready", name, avatar), or ("violation", event, None)."""
    try:
        message = json.loads(data)
    except (ValueError, RecursionError) as e:
        raise ProtocolError(f"malformed handshake: {e}") from None
    if not isinstance(message, dict):
        raise ProtocolError("malformed handshake: not an object")
    if message.keys() == {"violation"} and isinstance(message["violation"], str):
        return ("violation", message["violation"], None)
    if message.keys() != {"name", "avatar"} or not all(
        v is None or isinstance(v, str) for v in message.values()
    ):
        raise ProtocolError("malformed handshake: unexpected fields")
    return ("ready", message["name"], message["avatar"])
