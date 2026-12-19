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

HEADERHASH_HEX = re.compile(r'^[0-9a-fA-F]{64}(?:[0-9a-fA-F]{64})?$')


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
                  'last_headers': [],
                  'total_coin_supply': None}
        supply = entry.get('total_coin_supply')
        if supply is not None:
            if isinstance(supply, bool) or not isinstance(supply, int) or supply < 0:
                raise CheckpointError('invalid total_coin_supply at height %d' % height)
            record['total_coin_supply'] = supply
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


def validate_block_header(block, expected_hash: bytes = None, expected_height: int = None,
                         expected_prev_hash: bytes = None) -> bytes:
    """Check a peer-supplied block's header layout and recompute its hash.

    A stored ``hash_header`` field is not a hash of anything: it is only an
    untrusted field in the header. This helper checks the version and digest
    lengths for the block height and recomputes the header hash over every
    committed field, optionally matching the signed checkpoint or the parent
    link. Raises :class:`CheckpointError` on any mismatch.
    """
    from qsc.core import pos
    from qsc.core.BlockHeader import BlockHeader

    header = block.blockheader
    height = int(block.block_number)
    if expected_height is not None and height != int(expected_height):
        raise CheckpointError('block number %d does not match expected height %d'
                              % (height, int(expected_height)))
    expected_version = BlockHeader.version_at_height(height)
    if int(header.version) != expected_version:
        raise CheckpointError('block #%d has header version %d, expected %d'
                              % (height, int(header.version), expected_version))
    hash_len = 64 if expected_version == BlockHeader.HEADER_VERSION_KECCAK512 else 32
    if len(bytes(header.headerhash)) != hash_len:
        raise CheckpointError('block #%d header hash has the wrong length' % height)
    boundary = (height == int(pos.KECCAK512_ACTIVATION_HEIGHT)
                and expected_version == BlockHeader.HEADER_VERSION_KECCAK512)
    if height > 0 and len(bytes(header.prev_headerhash)) != hash_len and not (
            boundary and len(bytes(header.prev_headerhash)) == 32):
        raise CheckpointError('block #%d previous hash has the wrong length' % height)
    if len(bytes(header.tx_merkle_root)) != hash_len \
            or len(bytes(header.state_root)) != hash_len:
        raise CheckpointError('block #%d merkle or state root has the wrong length' % height)
    digest = bytes(header.certificate_digest or b'')
    if digest and len(digest) != hash_len:
        raise CheckpointError('block #%d certificate digest has the wrong length' % height)
    computed = bytes(header.generate_headerhash(config.dev))
    if computed != bytes(header.headerhash):
        raise CheckpointError('block #%d stored header hash does not match its header' % height)
    if expected_hash is not None and computed != bytes(expected_hash):
        raise CheckpointError('block #%d header hash does not match the checkpoint' % height)
    if expected_prev_hash is not None and bytes(header.prev_headerhash) != bytes(expected_prev_hash):
        raise CheckpointError('block #%d does not link to its expected parent' % height)
    return computed


def validate_block_body(block) -> None:
    """Check that the block body matches the header's merkle root and fees.

    Fast sync does not have the parent state, so it cannot check signatures or
    balances here. The checkpoint header hash commits the body merkle root,
    the fee reward and the block reward, so these structural checks bind the
    downloaded transactions to the authenticated header before they are stored.
    """
    from qsc.core.txs.CoinBase import CoinBase
    from qsc.core.txs.Transaction import Transaction
    from qsc.crypto.misc import merkle_tx_hash

    if len(block.transactions) == 0:
        raise CheckpointError('block #%d has no transactions' % block.block_number)
    coinbase = Transaction.from_pbdata(block.transactions[0])
    if not isinstance(coinbase, CoinBase):
        raise CheckpointError('block #%d does not start with a coinbase' % block.block_number)
    fee_reward = 0
    hashes = []
    for index, proto_tx in enumerate(block.transactions):
        tx = Transaction.from_pbdata(proto_tx)
        hashes.append(tx.txhash)
        if index > 0:
            fee_reward += int(tx.fee)
    if int(block.blockheader.fee_reward) != fee_reward:
        raise CheckpointError('block #%d fee reward does not match its transactions'
                              % block.block_number)
    if int(block.blockheader.block_reward) + fee_reward != int(coinbase.amount):
        raise CheckpointError('block #%d coinbase amount does not match the header'
                              % block.block_number)
    if merkle_tx_hash(hashes, height=block.block_number) != bytes(block.blockheader.tx_merkle_root):
        raise CheckpointError('block #%d merkle root does not match its transactions'
                              % block.block_number)
    # The header commits the certificate digest. A body certificate must match
    # it, and at heights that require a certificate the body cannot be empty
    # while the digest is present (or the other way around).
    from qsc.core import pos
    certificate, problem = block.finality_certificate()
    if problem:
        raise CheckpointError(problem)
    if int(block.block_number) >= int(pos.CERTIFICATE_ACTIVATION_HEIGHT):
        digest = bytes(block.blockheader.certificate_digest or b'')
        if bool(digest) != bool(certificate):
            raise CheckpointError('block #%d certificate body and digest disagree'
                                  % block.block_number)
