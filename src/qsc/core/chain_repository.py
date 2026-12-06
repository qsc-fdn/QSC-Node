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
        start_blocknumber = max(0, start_blocknumber)
        end_blocknumber = min(self._last_block().block_number,
                              start_blocknumber + 2 * config.dev.reorg_limit)
        total_expected_headerhash = end_blocknumber - start_blocknumber + 1

        node_header_hash = qsc_pb2.NodeHeaderHash()
        node_header_hash.block_number = start_blocknumber

        block = Block.get_block_by_number(self._state, end_blocknumber)
        block_headerhash = block.headerhash
        node_header_hash.headerhashes.append(block_headerhash)
        end_blocknumber -= 1

        while end_blocknumber >= start_blocknumber:
            block_metadata = BlockMetadata.get_block_metadata(self._state, block_headerhash)
            for headerhash in block_metadata.last_N_headerhashes[-1::-1]:
                node_header_hash.headerhashes.append(headerhash)
            end_blocknumber -= len(block_metadata.last_N_headerhashes)
            if len(block_metadata.last_N_headerhashes) == 0:
                break
            block_headerhash = block_metadata.last_N_headerhashes[0]

        node_header_hash.headerhashes[:] = node_header_hash.headerhashes[-1::-1]
        del node_header_hash.headerhashes[:len(node_header_hash.headerhashes) - total_expected_headerhash]
        return node_header_hash
