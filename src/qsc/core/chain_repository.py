# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from typing import Optional

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.BlockMetadata import BlockMetadata
from qsc.generated import qsc_pb2


class BlockRepository:
    """Read-only block and header storage boundary."""

    def __init__(self, state, last_block_getter):
        self._state = state
        self._last_block = last_block_getter

    def get_cumulative_difficulty(self):
        last_block_metadata = BlockMetadata.get_block_metadata(
            self._state, self._last_block().headerhash)
        return last_block_metadata.cumulative_difficulty

    def get_block_by_number(self, block_number) -> Optional[Block]:
        return Block.get_block_by_number(self._state, block_number)

    def get_block_header_hash_by_number(self, block_number) -> Optional[bytes]:
        return Block.get_block_header_hash_by_number(self._state, block_number)

    def get_block(self, header_hash: bytes) -> Optional[Block]:
        return Block.get_block(self._state, header_hash)

    def get_block_metadata(self, header_hash: bytes) -> Optional[BlockMetadata]:
        return BlockMetadata.get_block_metadata(self._state, header_hash)

    def get_headerhashes(self, start_blocknumber):
        start_blocknumber = max(0, int(start_blocknumber))
        end_blocknumber = min(self._last_block().block_number,
                              start_blocknumber + 2 * config.dev.reorg_limit)
        node_header_hash = qsc_pb2.NodeHeaderHash()
        node_header_hash.block_number = start_blocknumber
        if end_blocknumber < start_blocknumber:
            return node_header_hash
        # Read the canonical hash by height directly. Walking metadata is an
        # optimization that fails open (misaligned list) when metadata is
        # missing, as it was for fast-synced blocks; a short window is cheap.
        for number in range(start_blocknumber, end_blocknumber + 1):
            headerhash = Block.get_block_header_hash_by_number(self._state, number)
            if not headerhash:
                node_header_hash.headerhashes[:] = []
                return node_header_hash
            node_header_hash.headerhashes.append(headerhash)
        return node_header_hash
