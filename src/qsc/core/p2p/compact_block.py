# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Compact block relay.

A compact block carries the full header, the coinbase transaction and short
transaction ids for the rest of the block. A receiver rebuilds the block from
its mempool; if any transaction is missing or ambiguous it falls back to the
existing full-block request path.
"""
from qsc.core.Block import Block
from qsc.core.BlockHeader import BlockHeader
from qsc.crypto.misc import merkle_tx_hash, hash_for_height
from qsc.generated import qsc_pb2, qsclegacy_pb2

SHORT_TXID_LEN = 6
MAX_COMPACT_TXS = 20000
COMPACT_HASH_TAG = b'QSC-COMPACT-BLOCK'


class CompactBlockIncomplete(Exception):
    pass


def compact_msg_hash(headerhash: bytes, height=None) -> bytes:
    if height is None and len(bytes(headerhash)) == 64:
        from qsc.core import pos
        height = pos.KECCAK512_ACTIVATION_HEIGHT
    return hash_for_height(COMPACT_HASH_TAG + bytes(headerhash), height)


def build_compact(block: Block) -> qsclegacy_pb2.CBData:
    if not block.transactions:
        raise ValueError('block has no transactions')
    compact = qsclegacy_pb2.CBData(hash=compact_msg_hash(block.headerhash,
                                                         height=block.block_number))
    compact.header.CopyFrom(block.blockheader.pbdata)
    compact.coinbase.CopyFrom(block.transactions[0])
    for transaction in block.transactions[1:]:
        compact.short_txids.append(bytes(transaction.transaction_hash[:SHORT_TXID_LEN]))
    return compact


def reconstruct_compact(compact: qsclegacy_pb2.CBData, tx_pool) -> Block:
    header = BlockHeader(compact.header)
    if not header.headerhash:
        raise CompactBlockIncomplete('missing header hash')
    if not compact.coinbase.transaction_hash:
        raise CompactBlockIncomplete('missing coinbase')
    if len(compact.short_txids) > MAX_COMPACT_TXS:
        raise CompactBlockIncomplete('too many compact transactions')

    pool_by_prefix = {}
    for transaction in tx_pool.get_pending_transactions():
        prefix = bytes(transaction.txhash[:SHORT_TXID_LEN])
        pool_by_prefix.setdefault(prefix, []).append(transaction)

    transactions = [compact.coinbase]
    for short_txid in compact.short_txids:
        short_txid = bytes(short_txid)
        candidates = pool_by_prefix.get(short_txid, [])
        if len(candidates) != 1:
            raise CompactBlockIncomplete('unknown or ambiguous tx %s' % short_txid.hex())
        transactions.append(candidates[0].pbdata)

    block_pbdata = qsc_pb2.Block()
    block_pbdata.header.CopyFrom(compact.header)
    block_pbdata.transactions.extend(transactions)
    block = Block(block_pbdata)
    hashed_transactions = [transaction.transaction_hash for transaction in block.transactions]
    if merkle_tx_hash(hashed_transactions, height=block.block_number) != block.blockheader.tx_merkle_root:
        raise CompactBlockIncomplete('merkle root mismatch')
    return block
