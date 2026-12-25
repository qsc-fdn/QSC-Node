# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.

import heapq
import threading
from collections import Counter

from qsc.crypto.qrllib_compat import bin2hstr
from qsc.crypto.misc import address_from_pk

from qsc.core import config
from qsc.core.misc import logger
from qsc.core.Block import Block
from qsc.core.txs.Transaction import Transaction
from qsc.core.txs.CoinBase import CoinBase
from qsc.core.TransactionInfo import TransactionInfo


def is_zero_fee_protocol_transaction(tx) -> bool:
    """True for protocol transactions that must carry ``fee == 0``.

    A configured relay minimum fee must not drop consensus evidence or
    validator lifecycle transactions that the protocol itself requires to be
    fee-free.
    """
    from qsc.core.txs.DeregisterValidatorTransaction import DeregisterValidatorTransaction
    from qsc.core.txs.PenalizeLivenessTransaction import PenalizeLivenessTransaction
    from qsc.core.txs.ReinstateValidatorTransaction import ReinstateValidatorTransaction
    from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction
    from qsc.core.txs.SlashTransaction import SlashTransaction
    return isinstance(tx, (SlashTransaction, PenalizeLivenessTransaction,
                           RegisterValidatorTransaction,
                           DeregisterValidatorTransaction,
                           ReinstateValidatorTransaction))


class TransactionPool:
    # FIXME: Remove tx pool from all method names
    def __init__(self, broadcast_tx):
        self.pending_tx_pool = []
        self._pending_tx_pool_size_in_bytes = 0

        self.pending_tx_pool_hash = set()

        self.transaction_pool = []  # FIXME: Everyone is touching this
        self.transaction_pool_hash = Counter()
        self._transaction_pool_size_in_bytes = 0

        self.broadcast_tx = broadcast_tx

        # Guards both heaps. Every reader and writer goes through this lock so
        # the heaps are never mutated while being read. The pool is touched from
        # several threads (reactor, miner, gRPC/p2p) and previously had no lock.
        self._lock = threading.RLock()

    @property
    def transactions(self):
        with self._lock:
            return heapq.nlargest(len(self.transaction_pool), self.transaction_pool)

    def set_broadcast_tx(self, broadcast_tx):
        self.broadcast_tx = broadcast_tx

    def get_pending_transactions(self) -> list:
        """
        Snapshot of the transactions currently held in the pool: the validated
        transaction pool plus the not-yet-validated pending pool. Best effort -
        reflects whatever the pools hold at the time of the call.
        """
        with self._lock:
            pooled = [tx_set[1].transaction for tx_set in self.transaction_pool]
            pending = [tx_set[1].transaction for tx_set in self.pending_tx_pool]
        return pooled + pending

    def get_pending_ots_index(self, address: bytes):
        """
        Highest OTS index consumed by a not-yet-mined transaction signed by
        ``address`` (in either pool), or ``None`` when there is none.

        Used to make OTS-index derivations aware of submitted transactions that
        the chain does not yet reflect. Node-local and therefore only a
        best-effort guard against one-time-key reuse.
        """
        max_ots_index = -1
        for tx in self.get_pending_transactions():
            if isinstance(tx, CoinBase):
                continue
            try:
                if address_from_pk(tx.PK) != address:
                    continue
            except Exception:
                continue
            try:
                ots_index = tx.ots_key
            except Exception:
                continue
            if ots_index is None:
                continue
            if ots_index > max_ots_index:
                max_ots_index = ots_index

        return max_ots_index if max_ots_index >= 0 else None

    def get_pending_transaction(self):
        with self._lock:
            if len(self.pending_tx_pool_hash) == 0:
                return None
            pending_tx_set = heapq.heappop(self.pending_tx_pool)
            pending_tx = pending_tx_set[1].transaction
            timestamp = pending_tx_set[1].timestamp
            ip = pending_tx_set[2]
            self._pending_tx_pool_size_in_bytes -= pending_tx.size

            self.pending_tx_pool_hash.remove(pending_tx.txhash)

            return pending_tx, timestamp, ip

    def is_full_pending_transaction_pool(self, ignore_reserve=True) -> bool:
        with self._lock:
            max_pool_size = config.user.pending_transaction_pool_size

            if ignore_reserve:
                max_pool_size = max_pool_size - config.user.pending_transaction_pool_reserve

            if len(self.pending_tx_pool) >= max_pool_size:
                return True

            if self._pending_tx_pool_size_in_bytes >= config.user.pending_transaction_pool_size_in_bytes:
                return True

            return False

    def is_full_transaction_pool(self) -> bool:
        with self._lock:
            if len(self.transaction_pool) >= config.user.transaction_pool_size:
                return True

            if self._transaction_pool_size_in_bytes >= config.user.transaction_pool_size_in_bytes:
                return True

            return False

    @staticmethod
    def _lowest_fee_index(pool, pending: bool) -> int:
        """Index of the entry with the worst fee per byte, or -1 when empty.

        Fee per byte, not the absolute fee: a large cheap transaction takes
        more block space than a small one at the same price, so it is the first
        to go. ``pending`` is kept for symmetry with the two heaps.
        """
        if not pool:
            return -1

        def rate(index):
            tx = pool[index][1].transaction
            try:
                size = int(tx.size) or 1
                return int(tx.fee) / size
            except (TypeError, ValueError, ZeroDivisionError):
                return float('inf')

        return min(range(len(pool)), key=rate)

    def _evict_lowest_fee(self, pending: bool) -> bool:
        """Drop the cheapest pooled transaction to make room. Lock is held."""
        pool = self.pending_tx_pool if pending else self.transaction_pool
        idx = self._lowest_fee_index(pool, pending)
        if idx < 0:
            return False
        entry = pool.pop(idx)
        tx = entry[1].transaction
        if pending:
            self._pending_tx_pool_size_in_bytes -= tx.size
            self.pending_tx_pool_hash.discard(tx.txhash)
            heapq.heapify(pool)
        else:
            self._transaction_pool_size_in_bytes -= tx.size
            self._discard_pool_hash(tx.txhash)
            heapq.heapify(pool)
        logger.info('Evicted tx %s (fee %s) to make room in the mempool',
                    bin2hstr(tx.txhash), tx.fee)
        return True

    def _beats_lowest_fee(self, tx, pending: bool) -> bool:
        """True when ``tx`` pays more than the cheapest entry in the pool."""
        pool = self.pending_tx_pool if pending else self.transaction_pool
        idx = self._lowest_fee_index(pool, pending)
        if idx < 0:
            return True
        lowest = pool[idx][1].transaction
        try:
            return (int(tx.fee) * int(lowest.size) >
                    int(lowest.fee) * int(tx.size))
        except (TypeError, ValueError, ZeroDivisionError):
            return int(tx.fee) > int(lowest.fee)

    def update_pending_tx_pool(self, tx, ip, ignore_reserve=True) -> bool:
        with self._lock:
            if (int(tx.fee) < int(config.user.transaction_minimum_fee)
                    and not is_zero_fee_protocol_transaction(tx)):
                logger.info('Rejecting tx %s: fee %s below the relay minimum %s',
                            bin2hstr(tx.txhash), tx.fee,
                            config.user.transaction_minimum_fee)
                return False
            idx = self.get_tx_index_from_pool(tx.txhash)
            if idx > -1:
                return False

            if isinstance(tx, CoinBase):
                logger.warning('Rejected CoinBase Transaction as received without block')
                return False

            if tx.txhash in self.pending_tx_pool_hash:
                return False

            if self.is_full_pending_transaction_pool(ignore_reserve):
                # A full pool rejects nothing cheap twice: the new transaction
                # displaces the cheapest one when it pays a better fee rate,
                # so spam cannot lock the pool until miners empty it.
                if not self._beats_lowest_fee(tx, pending=True) or \
                        not self._evict_lowest_fee(pending=True):
                    return False

            # Since its a min heap giving priority to lower number, negate the
            # fee per byte so smaller high-rate transactions validate first.
            try:
                priority = -(int(tx.fee) / (int(tx.size) or 1))
            except (TypeError, ValueError, ZeroDivisionError):
                priority = tx.fee * -1
            heapq.heappush(self.pending_tx_pool, [priority, TransactionInfo(tx, -1), ip])
            self._pending_tx_pool_size_in_bytes += tx.size

            self.pending_tx_pool_hash.add(tx.txhash)

            return True

    # Replacement rule: a transaction may replace a pooled one from the same
    # sender with the same nonce only if it pays at least this much more, and at
    # least one shor more, and its fee per byte does not fall. The bump stops a
    # sender from churning the pool for free; the fee-per-byte test stops a
    # replacement from taking more block space for the same money. Without a
    # replacement path a stuck transaction can only be waited out, and because
    # the miner orders a sender's transactions by nonce it also blocks every
    # later transaction from that sender.
    REPLACEMENT_FEE_BUMP_PERCENT = 10

    @classmethod
    def replacement_minimum_fee(cls, fee) -> int:
        """Lowest fee that may replace a pooled transaction paying ``fee``."""
        fee = int(fee)
        return fee + max(1, fee * cls.REPLACEMENT_FEE_BUMP_PERCENT // 100)

    def _conflicting_tx(self, tx):
        """Pooled transaction with the same sender and nonce, if any."""
        from qsc.core.txs.SlashTransaction import SlashTransaction
        if isinstance(tx, SlashTransaction):
            # Slash evidence carries fee=0 and does not consume sender nonces,
            # so distinct evidence payloads must not collide on (addr_from, 0).
            return None
        try:
            sender = bytes(tx.addr_from)
            nonce = int(tx.nonce)
        except (AttributeError, TypeError, ValueError):
            return None
        for item in self.transaction_pool:
            other = item[1].transaction
            if isinstance(other, SlashTransaction):
                continue
            try:
                if bytes(other.addr_from) == sender and int(other.nonce) == nonce:
                    return other
            except (AttributeError, TypeError, ValueError):
                continue
        return None

    def add_tx_to_pool(self, tx_class_obj, block_number, timestamp: int = None) -> bool:
        """Add a validated transaction, replacing or displacing an earlier one.

        Replacement is decided here rather than in the pending pool because a
        transaction only reaches this pool after validation. A replacement that
        arrives while the original is still pending is resolved when both are
        validated: the pending heap serves the higher fee first, so the loser is
        rejected on entry. A full pool evicts its cheapest entry for a better
        fee rate instead of rejecting every newcomer.
        """
        with self._lock:
            if (int(tx_class_obj.fee) < int(config.user.transaction_minimum_fee)
                    and not is_zero_fee_protocol_transaction(tx_class_obj)):
                logger.info('Rejecting tx %s: fee %s below the relay minimum %s',
                            bin2hstr(tx_class_obj.txhash), tx_class_obj.fee,
                            config.user.transaction_minimum_fee)
                return False
            replaced = False
            conflict = self._conflicting_tx(tx_class_obj)
            if conflict is not None:
                if tx_class_obj.txhash == conflict.txhash:
                    return False
                beats_fee = int(tx_class_obj.fee) >= self.replacement_minimum_fee(conflict.fee)
                beats_rate = (int(tx_class_obj.fee) * int(conflict.size) >=
                              int(conflict.fee) * int(tx_class_obj.size))
                if not (beats_fee and beats_rate):
                    logger.info('Rejecting replacement of %s: fee %s does not beat %s by %d%%',
                                bin2hstr(conflict.txhash), tx_class_obj.fee, conflict.fee,
                                self.REPLACEMENT_FEE_BUMP_PERCENT)
                    return False
                self.remove_tx_from_pool(conflict, should_heapify=False)
                replaced = True
            elif self.is_full_transaction_pool():
                if not self._beats_lowest_fee(tx_class_obj, pending=False) or \
                        not self._evict_lowest_fee(pending=False):
                    return False

            heapq.heappush(self.transaction_pool, [tx_class_obj.fee, TransactionInfo(tx_class_obj,
                                                                                     block_number,
                                                                                     timestamp)])
            self.transaction_pool_hash[tx_class_obj.txhash] += 1
            self._transaction_pool_size_in_bytes += tx_class_obj.size
            if replaced:
                # Removing the old entry left a hole in the heap.
                heapq.heapify(self.transaction_pool)
            return True

    def _discard_pool_hash(self, txhash):
        count = self.transaction_pool_hash.get(txhash, 0)
        if count <= 1:
            self.transaction_pool_hash.pop(txhash, None)
        else:
            self.transaction_pool_hash[txhash] = count - 1

    def get_tx_index_from_pool(self, txhash):
        with self._lock:
            # Most calls are duplicate checks for txs not in the pool; avoid
            # scanning the whole heap for that common case.
            if txhash not in self.transaction_pool_hash:
                return -1
            for i in range(len(self.transaction_pool)):
                txn = self.transaction_pool[i][1].transaction
                if txhash == txn.txhash:
                    return i

            return -1

    def remove_tx_from_pool(self, tx: Transaction, should_heapify=True) -> bool:
        with self._lock:
            idx = self.get_tx_index_from_pool(tx.txhash)
            if idx > -1:
                tx = self.transaction_pool[idx][1].transaction
                self._transaction_pool_size_in_bytes -= tx.size
                self._discard_pool_hash(tx.txhash)
                del self.transaction_pool[idx]
                if should_heapify:
                    heapq.heapify(self.transaction_pool)
                return True
            return False

    def remove_tx_in_block_from_pool(self, block_obj: Block):
        """Drop every pooled transaction that a block carries, in one pass.

        The old code searched the heap for each transaction in the block, so a
        block with many transactions scanned the pool once per transaction
        (P-05). One pass over the pool and one heapify cost the same whatever
        the block holds.
        """
        with self._lock:
            wanted = set()
            for protobuf_tx in block_obj.transactions[1:]:  # Ignore the coinbase
                wanted.add(bytes(Transaction.from_pbdata(protobuf_tx).txhash))
            if not wanted:
                return
            kept = []
            removed = 0
            for entry in self.transaction_pool:
                tx_obj = entry[1].transaction
                if bytes(tx_obj.txhash) in wanted and self.transaction_pool_hash.get(tx_obj.txhash, 0):
                    self._transaction_pool_size_in_bytes -= tx_obj.size
                    self._discard_pool_hash(tx_obj.txhash)
                    removed += 1
                    continue
                kept.append(entry)
            if not removed:
                return
            self.transaction_pool[:] = kept
            heapq.heapify(self.transaction_pool)

    def add_tx_from_block_to_pool(self, block: Block, current_block_number):
        """
        Move all transactions from block to transaction pool.
        :param block:
        :return:
        """
        with self._lock:
            for protobuf_tx in block.transactions[1:]:
                if not self.add_tx_to_pool(Transaction.from_pbdata(protobuf_tx), current_block_number):
                    logger.warning('Failed to Add transaction into transaction pool')
                    logger.warning('Block #%s %s', block.block_number, bin2hstr(block.headerhash))
                    continue

    def check_stale_txn(self, new_state_container, update_state_container, current_block_number):
        to_broadcast = []
        with self._lock:
            something_removed = False
            i = 0
            while i < len(self.transaction_pool):
                tx_info = self.transaction_pool[i][1]
                if tx_info.is_stale(current_block_number):
                    # Validate for the next block while tracking age at the current tip.
                    if not tx_info.validate(new_state_container, update_state_container, current_block_number + 1):
                        logger.warning('Txn validation failed for tx in tx_pool')
                        if self.remove_tx_from_pool(tx_info.transaction, False):
                            something_removed = True
                            continue

                    tx_info.update_block_number(current_block_number)
                    to_broadcast.append(tx_info.transaction)
                i += 1

            if something_removed:
                heapq.heapify(self.transaction_pool)

        # Broadcast outside the lock so a slow peer cannot stall the pool.
        for tx in to_broadcast:
            self.broadcast_tx(tx)
