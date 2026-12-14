# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Checkpoint-snapshot fast sync.

Instead of replaying every block from genesis, a far-behind node downloads the
state snapshot at a hardcoded checkpoint height, verifies its state root against
the signed checkpoint block hash, imports it, and then resumes normal block sync
from the checkpoint forward.

The trust anchor is ``config.user.manifest_checkpoints`` (a list of ``{height,
hash, block_difficulty, cumulative_difficulty, last_headers}``). A checkpoint
without difficulty metadata cannot be used for fast sync and is skipped.
"""
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from qsc.core import config, pos
from qsc.core.Block import Block
from qsc.core.checkpoints import CheckpointError, configured_checkpoint_records
from qsc.core.misc.grpc_config import channel as grpc_channel
from qsc.core.state_snapshot import fetch_snapshot
from qsc.generated import qsc_pb2, qsc_pb2_grpc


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


def fetch_checkpoint(server: str, checkpoint_height: int, prior_count: int = None):
    """Fetch the checkpoint block, its state snapshot and prior blocks (blocking)."""
    if prior_count is None:
        prior_count = default_prior_count()
    stub = qsc_pb2_grpc.PublicAPIStub(grpc_channel(server))
    response = stub.GetBlockByNumber(
        qsc_pb2.GetBlockByNumberReq(block_number=checkpoint_height), timeout=30)
    block = Block(response.block)
    if block.block_number != int(checkpoint_height):
        raise ValueError('peer returned block #%d for checkpoint #%d'
                         % (block.block_number, checkpoint_height))
    snapshot = fetch_snapshot(
        lambda request: stub.GetStateSnapshot(request, timeout=60),
        header_hash=block.headerhash)
    # The prior blocks are the checkpoint's ancestor chain. Fetch them in
    # parallel (the window is one epoch long) and verify the linkage here, so
    # an imported snapshot is anchored to the block it claims, not to an
    # unrelated list of blocks supplied by the peer.
    start = max(0, checkpoint_height - int(prior_count))
    numbers = list(range(checkpoint_height - 1, start - 1, -1))

    def grab(number):
        answer = stub.GetBlockByNumber(
            qsc_pb2.GetBlockByNumberReq(block_number=number), timeout=30)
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
        if bytes(prior_block.headerhash) != expected_hash:
            raise ValueError('prior blocks are not linked at height #%d' % number)
        prior.append(prior_block)
        expected_hash = bytes(prior_block.prev_headerhash)
    prior.reverse()
    return block, snapshot, prior


def apply_checkpoint(chain_manager, block: Block, snapshot: dict, record: dict, prior: list):
    """Import the verified snapshot and jump the chain to the checkpoint height."""
    chain_manager.bootstrap_from_checkpoint(block, snapshot, record, prior_blocks=prior)


def fast_sync_server(peer_ip: str) -> str:
    port = getattr(config.user, 'fast_sync_peer_api_port', 19009)
    return '%s:%d' % (peer_ip, int(port))
