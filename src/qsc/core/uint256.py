# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""256-bit unsigned integer helpers for difficulty metadata.

These replace the ``pyqryptonight`` exports (``StringToUInt256`` /
``UInt256ToString``) that were kept only for block difficulty bookkeeping after
Proof-of-Work was removed, so the node no longer needs a native Proof-of-Work
library. Difficulty is a plain counter committed as 32 big-endian bytes; the
values are compared as Python integers.
"""
from typing import Union

UINT256_BYTES = 32
UINT256_MAX = (1 << 256) - 1


def uint256_to_string(value: Union[bytes, bytearray, memoryview, tuple, list]) -> str:
    """Return the decimal string of a 32-byte big-endian unsigned integer.

    Accepts bytes-like values and the 32-int tuples returned by the protobuf
    metadata accessors.
    """
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
    elif isinstance(value, (tuple, list)):
        try:
            raw = bytes(value)
        except (TypeError, ValueError):
            raise ValueError('uint256 value must be %d bytes' % UINT256_BYTES) from None
    else:
        raise ValueError('uint256 value must be bytes')
    if len(raw) != UINT256_BYTES:
        raise ValueError('uint256 value must be %d bytes' % UINT256_BYTES)
    return str(int.from_bytes(raw, 'big'))


def string_to_uint256(text: Union[str, int]) -> bytes:
    """Return the 32-byte big-endian form of a non-negative decimal string."""
    if isinstance(text, bool) or not isinstance(text, (str, int)):
        raise ValueError('conversion was not possible')
    try:
        value = int(text)
    except (TypeError, ValueError):
        raise ValueError('conversion was not possible') from None
    if value < 0 or value > UINT256_MAX:
        raise ValueError('uint256 value out of range')
    return value.to_bytes(UINT256_BYTES, 'big')
