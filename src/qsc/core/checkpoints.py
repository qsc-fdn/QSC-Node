# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Signed checkpoints from the network manifest.

A checkpoint binds a block height to a header hash. Nodes reject any block at
a checkpoint height whose hash differs, and verify their mainchain against the
checkpoints after sync. Checkpoints are only trusted because they arrived in a
threshold-signed manifest; they never change consensus rules, they only cause a
node to refuse a conflicting chain (fail-stop).
"""
import re

from qsc.core import config

HEADERHASH_HEX = re.compile(r'^[0-9a-fA-F]{64}$')


class CheckpointError(Exception):
    pass


def parse_checkpoint_records(raw) -> dict:
    """Validate checkpoints, including optional fast-sync metadata."""
    if not raw:
        return {}
    if not isinstance(raw, (list, tuple)):
        raise CheckpointError('checkpoints must be a list')
    checkpoints = {}
    for entry in raw:
        if not isinstance(entry, dict):
            raise CheckpointError('checkpoint entry must be an object')
        height = entry.get('height')
        headerhash = entry.get('hash', entry.get('headerhash'))
        if isinstance(height, bool) or not isinstance(height, int) or height < 0:
            raise CheckpointError('invalid checkpoint height: %r' % (height,))
        if not isinstance(headerhash, str) or not HEADERHASH_HEX.match(headerhash):
            raise CheckpointError('invalid checkpoint hash at height %d' % height)
        record = {'hash': bytes.fromhex(headerhash),
                  'block_difficulty': None,
                  'cumulative_difficulty': None,
                  'last_headers': []}
        for field in ('block_difficulty', 'cumulative_difficulty'):
            value = entry.get(field)
            if value is None:
                continue
            if not isinstance(value, str) or not HEADERHASH_HEX.match(value):
                raise CheckpointError('invalid %s at height %d' % (field, height))
            record[field] = bytes.fromhex(value)
        last_headers = entry.get('last_headers') or []
        if not isinstance(last_headers, (list, tuple)):
            raise CheckpointError('last_headers must be a list at height %d' % height)
        if len(last_headers) > config.dev.N_measurement:
            raise CheckpointError('too many last_headers at height %d' % height)
        for header in last_headers:
            if not isinstance(header, str) or not HEADERHASH_HEX.match(header):
                raise CheckpointError('invalid last_headers entry at height %d' % height)
            record['last_headers'].append(bytes.fromhex(header))
        if height in checkpoints and checkpoints[height]['hash'] != record['hash']:
            raise CheckpointError('conflicting checkpoints at height %d' % height)
        checkpoints[height] = record
    return checkpoints


def parse_checkpoints(raw) -> dict:
    """Validate and normalise ``[{'height': N, 'hash': '<hex>'}]``."""
    return {height: record['hash'] for height, record in parse_checkpoint_records(raw).items()}


def configured_checkpoints() -> dict:
    return parse_checkpoints(getattr(config.user, 'manifest_checkpoints', None))


def configured_checkpoint_records() -> dict:
    return parse_checkpoint_records(getattr(config.user, 'manifest_checkpoints', None))


def certificate_verification_floor(checkpoints: dict = None):
    """Height below which a block's finality certificate need not be checked.

    A checkpoint pins the header hash at its height, and a header hash commits
    every ancestor, so all blocks below the lowest checkpoint are already fixed
    by a hash the network signed. Checking the quorum certificates of those
    ancestors proves nothing the checkpoint does not prove, and the bytes may
    legitimately be gone: a node drops them once a checkpoint covers them, and a
    peer cannot serve what it dropped.

    Returns the lowest configured checkpoint height, or None when no checkpoint
    is configured -- in which case every certificate is still checked, which is
    the behaviour of a node that has never been given a manifest.
    """
    if checkpoints is None:
        try:
            checkpoints = configured_checkpoints()
        except CheckpointError:
            return None
    if not checkpoints:
        return None
    return min(int(height) for height in checkpoints)


def verify_block(block, checkpoints: dict = None):
    """Raise CheckpointError if ``block`` contradicts a signed checkpoint."""
    if checkpoints is None:
        checkpoints = configured_checkpoints()
    expected = checkpoints.get(block.block_number)
    if expected is not None and bytes(block.headerhash) != expected:
        raise CheckpointError(
            'block #%d hash %s does not match the signed checkpoint %s' %
            (block.block_number, bytes(block.headerhash).hex(), expected.hex()))
