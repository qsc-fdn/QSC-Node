# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""Checkpoint-snapshot fast sync.

Instead of replaying every block from genesis, a far-behind node downloads the
state snapshot at a hardcoded checkpoint height, verifies its state root against
the signed checkpoint block hash, imports it, and then resumes normal block sync
from the checkpoint forward.

The trust anchor is ``config.user.manifest_checkpoints`` (a list of ``{height,
hash, block_difficulty, cumulative_difficulty, last_headers}``). A checkpoint
without difficulty metadata cannot be used for fast sync and is skipped.
"""
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import grpc

from qsc.core import config, pos
from qsc.core.Block import Block
from qsc.core.checkpoints import (CheckpointError, configured_checkpoint_records,
                                  validate_block_body, validate_block_header)
from qsc.core.misc.grpc_config import channel as grpc_channel
from qsc.core.state_snapshot import (fetch_snapshot, fetch_snapshot_to_file,
                                     verify_snapshot, verify_snapshot_file)
from qsc.generated import qsc_pb2, qsc_pb2_grpc


_RETRYABLE = (grpc.StatusCode.RESOURCE_EXHAUSTED, grpc.StatusCode.UNAVAILABLE)


def _rpc_with_retry(call, attempts=8, base_delay=2.0):
    """Retry a fast-sync RPC when the peer rate-limits or is briefly busy."""
    for attempt in range(attempts):
        try:
            return call()
        except grpc.RpcError as exc:
            code = exc.code() if hasattr(exc, 'code') else None
            if code not in _RETRYABLE or attempt + 1 >= attempts:
                raise
            time.sleep(base_delay * (attempt + 1))


def checkpoint_for_height(peer_height: int) -> Optional[tuple]:
    """Return ``(height, record)`` of the highest usable checkpoint <= peer_height.

    PoS derives difficulty from a fixed constant, so a PoS checkpoint only needs
    ``{height, hash}``. A PoW checkpoint additionally needs ``block_difficulty``
    and ``cumulative_difficulty``.
    """
    try:
        records = configured_checkpoint_records()
    except CheckpointError:
        return None
    pos_enabled = getattr(config.user, 'pos_enabled', False)
    usable = []
    for height, record in records.items():
        if height > peer_height:
            continue
        if not pos_enabled and (record.get('block_difficulty') is None
                                or record.get('cumulative_difficulty') is None):
            continue
        # The snapshot's supply feeds block rewards and emission. Without a
        # supply value in the signed checkpoint metadata it is not authenticated.
        if record.get('total_coin_supply') is None:
            continue
        usable.append(height)
    if not usable:
        return None
    height = max(usable)
    return height, records[height]


def default_prior_count() -> int:
    """Prior headers needed to judge the next block after a checkpoint.

    Proposer selection for height H reads the epoch seed anchor at
    ``((H - EPOCH_SEED_DELAY) // EPOCH_LENGTH) * EPOCH_LENGTH``, almost one
    epoch back, by walking the parent links. Without those blocks the walk
    stops short and the node rejects every new block as a proposer mismatch.
    """
    return int(pos.EPOCH_LENGTH) + int(pos.EPOCH_SEED_DELAY) + 16


def fetch_checkpoint(server: str, checkpoint_height: int, prior_count: int = None,
                     record: dict = None):
    """Fetch the checkpoint block, its state snapshot and prior blocks (blocking)."""
    if record is None:
        try:
            record = configured_checkpoint_records().get(int(checkpoint_height))
        except CheckpointError:
            record = None
    if record is None:
        raise ValueError('checkpoint #%d has no signed record' % int(checkpoint_height))
    if prior_count is None:
        prior_count = default_prior_count()
    stub = qsc_pb2_grpc.PublicAPIStub(grpc_channel(server))
    response = _rpc_with_retry(lambda: stub.GetBlockByNumber(
        qsc_pb2.GetBlockByNumberReq(block_number=checkpoint_height), timeout=30))
    block = Block(response.block)
    if block.block_number != int(checkpoint_height):
        raise ValueError('peer returned block #%d for checkpoint #%d'
                         % (block.block_number, checkpoint_height))
    validate_block_header(block, expected_hash=record['hash'],
                          expected_height=checkpoint_height)
    validate_block_body(block)
    expected_supply = record.get('total_coin_supply')
    if expected_supply is None:
        raise ValueError('checkpoint has no authenticated total supply')
    snapshot = fetch_snapshot(
        lambda request: _rpc_with_retry(
            lambda: stub.GetStateSnapshot(request, timeout=60)),
        header_hash=block.headerhash,
        expected_block_number=checkpoint_height,
        expected_state_root=bytes(block.blockheader.state_root),
        expected_total_coin_supply=expected_supply)
    # The prior blocks are the checkpoint's ancestor chain. Fetch them in
    # parallel (the window is one epoch long) and verify the linkage here, so
    # an imported snapshot is anchored to the block it claims, not to an
    # unrelated list of blocks supplied by the peer.
    start = max(0, checkpoint_height - int(prior_count))
    numbers = list(range(checkpoint_height - 1, start - 1, -1))

    def grab(number):
        answer = _rpc_with_retry(lambda: stub.GetBlockByNumber(
            qsc_pb2.GetBlockByNumberReq(block_number=number), timeout=30))
        fetched_block = Block(answer.block)
        if fetched_block.block_number != number:
            raise ValueError('peer returned block #%d for height #%d'
                             % (fetched_block.block_number, number))
        return fetched_block

    fetched = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        # The retry sleeps one worker on a short rate-limit window; more
        # workers than needed to fill the gap only make the limit worse.
        for prior_block in pool.map(grab, numbers):
            fetched[prior_block.block_number] = prior_block

    prior = []
    expected_hash = bytes(block.prev_headerhash)
    for number in numbers:
        prior_block = fetched[number]
        validate_block_header(prior_block, expected_hash=expected_hash,
                              expected_height=number)
        validate_block_body(prior_block)
        prior.append(prior_block)
        expected_hash = bytes(prior_block.prev_headerhash)
    prior.reverse()
    return block, snapshot, prior


def fetch_checkpoint_to_file(server: str, checkpoint_height: int, path: str,
                              prior_count: int = None, record: dict = None):
    """Like fetch_checkpoint, but streams the snapshot into a compact file.

    Snapshot pages are written one at a time, so memory stays bounded to one
    page instead of the whole state.
    """
    if record is None:
        try:
            record = configured_checkpoint_records().get(int(checkpoint_height))
        except CheckpointError:
            record = None
    if record is None:
        raise ValueError('checkpoint #%d has no signed record' % int(checkpoint_height))
    if prior_count is None:
        prior_count = default_prior_count()
    stub = qsc_pb2_grpc.PublicAPIStub(grpc_channel(server))
    response = _rpc_with_retry(lambda: stub.GetBlockByNumber(
        qsc_pb2.GetBlockByNumberReq(block_number=checkpoint_height), timeout=30))
    block = Block(response.block)
    if block.block_number != int(checkpoint_height):
        raise ValueError('peer returned block #%d for checkpoint #%d'
                         % (block.block_number, checkpoint_height))
    validate_block_header(block, expected_hash=record['hash'],
                          expected_height=checkpoint_height)
    validate_block_body(block)
    expected_supply = record.get('total_coin_supply')
    if expected_supply is None:
        raise ValueError('checkpoint has no authenticated total supply')
    fetch_snapshot_to_file(
        lambda request: _rpc_with_retry(
            lambda: stub.GetStateSnapshot(request, timeout=60)),
        path, header_hash=block.headerhash)
    # The file is verified once in apply_checkpoint_file before import.
    start = max(0, checkpoint_height - int(prior_count))
    numbers = list(range(checkpoint_height - 1, start - 1, -1))

    def grab(number):
        answer = _rpc_with_retry(lambda: stub.GetBlockByNumber(
            qsc_pb2.GetBlockByNumberReq(block_number=number), timeout=30))
        fetched_block = Block(answer.block)
        if fetched_block.block_number != number:
            raise ValueError('peer returned block #%d for height #%d'
                             % (fetched_block.block_number, number))
        return fetched_block

    fetched = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for prior_block in pool.map(grab, numbers):
            fetched[prior_block.block_number] = prior_block

    prior = []
    expected_hash = bytes(block.prev_headerhash)
    for number in numbers:
        prior_block = fetched[number]
        validate_block_header(prior_block, expected_hash=expected_hash,
                              expected_height=number)
        validate_block_body(prior_block)
        prior.append(prior_block)
        expected_hash = bytes(prior_block.prev_headerhash)
    prior.reverse()
    return block, path, prior


def apply_checkpoint_file(chain_manager, block: Block, path: str, record: dict, prior: list):
    """Verify a snapshot file once, then import it in chunks and jump."""
    root = verify_snapshot_file(
        path,
        expected_state_root=bytes(block.blockheader.state_root),
        expected_header_hash=bytes(block.headerhash),
        expected_block_number=int(block.block_number),
        expected_total_coin_supply=record.get('total_coin_supply'))
    chain_manager.bootstrap_from_checkpoint(
        block, path, record, prior_blocks=prior, verified_root=root)


def validate_prior_chain(block: Block, prior_blocks: list) -> None:
    """Authenticate every provided prior block against the checkpoint chain.

    The checkpoint hash commits its ``prev_headerhash``; recomputing each prior
    block's header hash and requiring it to match that link authenticates the
    whole provided chain back to the oldest block. Block numbers must be
    contiguous and end at the checkpoint's parent.
    """
    prior = sorted(list(prior_blocks or []), key=lambda item: int(item.block_number))
    if not prior:
        return
    expected_number = int(block.block_number) - 1
    expected_hash = bytes(block.prev_headerhash)
    for prior_block in reversed(prior):
        if int(prior_block.block_number) != expected_number:
            raise ValueError('prior block #%d is out of sequence' % prior_block.block_number)
        validate_block_header(prior_block, expected_hash=expected_hash,
                              expected_height=expected_number)
        validate_block_body(prior_block)
        expected_hash = bytes(prior_block.prev_headerhash)
        expected_number -= 1


def apply_checkpoint(chain_manager, block: Block, snapshot: dict, record: dict, prior: list):
    """Import the verified snapshot and jump the chain to the checkpoint height."""
    verify_snapshot(snapshot,
                    expected_state_root=bytes(block.blockheader.state_root),
                    expected_header_hash=bytes(block.headerhash),
                    expected_block_number=int(block.block_number),
                    expected_total_coin_supply=record.get('total_coin_supply'))
    chain_manager.bootstrap_from_checkpoint(block, snapshot, record, prior_blocks=prior)


def fast_sync_server(peer_ip: str) -> str:
    port = getattr(config.user, 'fast_sync_peer_api_port', 19009)
    return '%s:%d' % (peer_ip, int(port))
