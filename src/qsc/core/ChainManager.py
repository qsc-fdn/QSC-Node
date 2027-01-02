# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""ChainManager: owns the chain's state.

Adding and validating blocks, fork detection and recovery, and applying/reverting
transaction state changes against the state DB.
"""
import json
import os
import threading
import time
from collections import OrderedDict
from typing import Optional, Tuple
from math import ceil

import functools
from qsc.crypto.qrllib_compat import bin2hstr
from qsc.crypto.slhdsa import is_slhdsa_pk
from qsc.core.uint256 import string_to_uint256, uint256_to_string

from qsc.core import chainid, config, upgrades, BlockHeader
from qsc.core.config import DevConfig
from qsc.core.StateContainer import StateContainer
from qsc.core.StateMigration import StateMigration
from qsc.core.AddressState import AddressState
from qsc.core.VoteStats import VoteStats
from qsc.core.LastTransactions import LastTransactions
from qsc.core.TransactionMetadata import TransactionMetadata
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.PaginatedBitfield import PaginatedBitfield
from qsc.core.Indexer import Indexer
from qsc.core.Block import Block
from qsc.core.chain_repository import BlockRepository
from qsc.core.account_repository import AccountRepository
from qsc.core.checkpoints import (CheckpointError, certificate_verification_floor,
                                  configured_checkpoints, verify_block)
from qsc.core.BlockMetadata import BlockMetadata
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.genesis_state import (genesis_allocation_total, is_legacy_genesis,
                                    apply_genesis_transactions,
                                    validate_genesis_transactions)
from qsc.core.state_commitment import (account_value_overlay, address_key, build_overlay_index,
                                        build_persistent_tree,
                                        build_persistent_tree_from_container,
                                        build_persistent_tree_from_snapshot,
                                        build_persistent_tree_with_overlay,
                                        is_committed_address, root_for_container)
from qsc.core.network_history import allows_duplicate_coinbase
from qsc.core.state_tree import ContentAddressedStateTree
from qsc.core.policy import (POLICY_ADDRESS, POLICY_ADDRESS_KECCAK, policy_address_at,
                             policy_from_value, policy_value, record_rule)
from qsc.core import delegation
from qsc.core.delegation import (DELEGATION_BOOK_ADDRESS, DELEGATION_BOOK_ADDRESS_KECCAK,
                                 book_value, delegation_book_address_at)
from qsc.core import timelock
from qsc.core.validator_registry import (POS_REGISTRY_ADDRESS,
                                         POS_REGISTRY_ADDRESS_KECCAK,
                                         registry_address_at, registry_value)
from qsc.core.MultiSigAddressState import MultiSigAddressState
from qsc.core import pos
from qsc.core.txs.Transaction import Transaction
from qsc.core.txs.CoinBase import CoinBase
from qsc.core.txs.LatticeTransaction import LatticeTransaction
from qsc.core.txs.SlaveTransaction import SlaveTransaction
from qsc.core.txs.PenalizeLivenessTransaction import PenalizeLivenessTransaction
from qsc.core.txs.SlashTransaction import SlashTransaction
from qsc.core.txs.ReinstateValidatorTransaction import ReinstateValidatorTransaction
from qsc.core.txs.TransferTokenTransaction import TransferTokenTransaction
from qsc.core.txs.multisig.MultiSigVote import MultiSigVote
from qsc.core.TransactionPool import TransactionPool, is_zero_fee_protocol_transaction
from qsc.core.misc import logger, ntp
from qsc.generated import qsc_pb2, qscstateinfo_pb2


class _FrozenSnapshotBlock:
    """Header values a snapshot export needs, copied under the chain lock."""

    def __init__(self, block_number, headerhash, state_root):
        self.block_number = block_number
        self.headerhash = headerhash
        self.blockheader = _FrozenSnapshotHeader(state_root)


class _FrozenSnapshotHeader:
    def __init__(self, state_root):
        self.state_root = state_root


class ChainManager:
    """Chain state and consensus manager.

    All persistent chain/state mutations are serialized through ``self.lock``.
    Read-only repositories (``_blocks`` and ``_accounts``) must only be used
    while that lock is held by the caller.
    """

    def __init__(self, state):
        self._state = state
        self.tx_pool = TransactionPool(None)
        self._last_block = Block.deserialize(GenesisBlock().serialize())
        self._blocks = BlockRepository(self._state, lambda: self._last_block)
        self._accounts = AccountRepository(self._state)
        self.current_difficulty = string_to_uint256(str(config.user.genesis_difficulty))

        self.trigger_miner = False
        self.lock = threading.RLock()
        self._checkpoints_raw = None
        self._checkpoints_cache = {}
        self._state_tree = None
        self.validate_state_root = True
        # Pre-built state tree for the next hash-rule upgrade (see
        # pos.STATE_TREE_PREBUILD_LEAD_BLOCKS). The worker builds it from a DB
        # snapshot; blocks committed meanwhile are recorded and replayed onto
        # it before it is used.
        self._shadow_lock = threading.RLock()
        self._shadow_generation = 0
        self._shadow_cancel = None
        self._shadow_tree = None
        self._shadow_tree_height = None
        self._shadow_tree_target = None
        self._shadow_replay = []
        self._shadow_pending = None
        self._shadow_building = False
        self._shadow_base_hash = None
        self._finality_height = 0
        self._snapshot_archive_queue = None
        self._snapshot_archive_worker = None
        self._snapshot_archive_mutex = threading.Lock()
        self._certificates_pruned_to = 0
        self._pos_state = None
        self._precommit_support = None
        self._prevote_support = None
        self._finality_hash = None
        self._equivocated_keys = set()
        self._slash_evidence = []
        # The last finality vote this node signed, persisted so a restart
        # cannot sign a different block at the same height (equivocation).
        self._last_vote_height = 0
        self._last_vote_hash = None
        self._last_vote_round = 0
        # Lets chainid resolve the local tip for transaction signing/validation.
        chainid.set_height_getter(lambda: self.height)

    @property
    def re_org_limit(self):
        with self.lock:
            return self._state.get_re_org_limit()

    @property
    def height(self):
        with self.lock:
            if not self._last_block:
                return -1
            return self._last_block.block_number

    @property
    def last_block(self) -> Block:
        with self.lock:
            return self._last_block

    @property
    def total_coin_supply(self):
        with self.lock:
            return self._state.total_coin_supply

    def block_supply_delta(self, block) -> int:
        """Net change in total coin supply caused by applying `block`."""
        if block is None or not block.transactions:
            return 0
        from qsc.core.txs.Transaction import Transaction
        from qsc.core.txs.CoinBase import CoinBase

        txs = list(block.transactions)
        coinbase = Transaction.from_pbdata(txs[0])
        if not isinstance(coinbase, CoinBase):
            return 0
        delta = int(coinbase.amount)
        fee_reward = 0
        for proto in txs[1:]:
            tx = Transaction.from_pbdata(proto)
            fee_reward += int(tx.fee)
            kind = proto.WhichOneof('transactionType')
            if kind == 'slash':
                slash = proto.slash
                burned = int(slash.staked_amount) + int(slash.unbonding_amount)
                reward = pos.slash_reporter_reward(burned, int(block.block_number)) if slash.reporter else 0
                delta -= burned - reward
            elif kind == 'penalize_liveness':
                penalty = proto.penalize_liveness
                burned = int(penalty.burned_staked) + int(penalty.burned_unbonding)
                reward = (pos.liveness_reporter_reward(burned, int(block.block_number))
                          if penalty.reporter else 0)
                delta -= burned - reward
        return delta - fee_reward

    def total_coin_supply_at_hash(self, headerhash: bytes) -> Optional[int]:
        """Total coin supply after the block with `headerhash`.

        Fork-aware validation needs the supply committed by the parent block,
        not the current tip's supply. Walk the canonical chain back from the
        tip; a side branch is valued forwards from its common ancestor.
        """
        headerhash = bytes(headerhash)
        with self.lock:
            if self._last_block is not None and headerhash == bytes(self._last_block.headerhash):
                return self._state.total_coin_supply
            cache = getattr(self, '_supply_cache', None)
            if not isinstance(cache, dict):
                cache = {}
                self._supply_cache = cache
            if headerhash in cache:
                return cache[headerhash]
            target = self.get_block(headerhash)
            if target is None:
                return None
            limit = max(1, int(getattr(config.dev, 'reorg_limit', 0) or 0)) + 8
            supply = self._state.total_coin_supply
            block = self._last_block
            canonical = {}
            steps = 0
            while block is not None and steps <= limit:
                branch_hash = bytes(block.headerhash)
                canonical[branch_hash] = supply
                cache[branch_hash] = supply
                if branch_hash == headerhash:
                    return supply
                if int(block.block_number) == 0:
                    break
                parent = self.get_block(block.prev_headerhash)
                if parent is None:
                    break
                supply -= self.block_supply_delta(block)
                block = parent
                steps += 1
            side = []
            node = target
            seen = set()
            known = None
            for _ in range(limit + 2):
                node_hash = bytes(node.headerhash)
                if node_hash in seen:
                    break
                seen.add(node_hash)
                if node_hash in canonical:
                    known = canonical[node_hash]
                    break
                if node_hash in cache:
                    known = cache[node_hash]
                    break
                side.append(node)
                if int(node.block_number) == 0:
                    break
                parent = self.get_block(node.prev_headerhash)
                if parent is None:
                    break
                node = parent
            if known is None:
                return None
            supply = known
            for item in reversed(side):
                supply += self.block_supply_delta(item)
                cache[bytes(item.headerhash)] = supply
            if len(cache) > 10000:
                cache.clear()
                cache[bytes(self._last_block.headerhash)] = self._state.total_coin_supply
            return cache.get(headerhash)

    def get_cumulative_difficulty(self):
        with self.lock:
            return self._blocks.get_cumulative_difficulty()

    def get_block_by_number(self, block_number) -> Optional[Block]:
        with self.lock:
            return self._blocks.get_block_by_number(block_number)

    def get_staked_balance_at(self, height: int, address: bytes) -> int:
        """Staked balance at the canonical block at ``height``."""
        with self.lock:
            block = self.get_block_by_number(int(height))
            if block is None:
                return 0
            return self.get_staked_balance_at_hash(block.headerhash, address)

    def _committed_account(self, state_root: bytes, address: bytes):
        """Parsed primary account record committed at ``state_root``, or None.

        One Merkle proof per ``(root, address)`` is enough: the state tree is
        content addressed, so a value under a root cannot change. The coinbase
        check reads the stake and then the pending reward of every validator;
        the cache turns the second read into a lookup instead of a second
        proof (P-01).
        """
        from qsc.core.state_commitment import account_primary_from_value
        from qsc.generated import qsc_pb2

        if self._state_tree is None:
            return None
        state_root = bytes(state_root)
        address = bytes(address)
        cache = getattr(self, '_account_cache', None)
        if not isinstance(cache, OrderedDict):
            cache = OrderedDict()
            self._account_cache = cache
        key = (state_root, address)
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        pbdata = None
        try:
            proof = self._state_tree.prove_at(
                state_root, address_key(address, keccak=len(state_root) == 64))
        except (KeyError, ValueError):
            proof = None
        value = proof.get('value') if proof else None
        if value is not None:
            entry = account_primary_from_value(value, address)
            if entry is not None:
                parsed = qsc_pb2.OptimizedAddressState()
                try:
                    parsed.ParseFromString(entry)
                    pbdata = parsed
                except Exception:
                    pbdata = None
        cache[key] = pbdata
        while len(cache) > 8192:
            cache.popitem(last=False)
        return pbdata

    def committed_account_at_parent(self, parent_headerhash: bytes, address: bytes):
        """Account record committed in the block's parent state.

        ``parent_headerhash`` is a block header hash, so resolve its committed
        state root before asking the state tree. A fresh revert container does
        not carry the parent's in-memory account values.
        """
        with self.lock:
            parent = self.get_block(bytes(parent_headerhash))
            if parent is None:
                return None
            return self._committed_account(bytes(parent.blockheader.state_root),
                                           bytes(address))

    def get_staked_balance_at_hash(self, headerhash: bytes, address: bytes) -> int:
        """Staked balance at a specific block's committed state root.

        Fork-aware callers need this instead of the height lookup: two blocks at
        the same height may commit different stake.
        """
        with self.lock:
            block = self.get_block(bytes(headerhash))
            if block is None or self._state_tree is None:
                return 0
            pbdata = self._committed_account(block.blockheader.state_root, address)
            if pbdata is None:
                return 0
            return int(pbdata.staked_balance)

    def get_staked_balance(self, address: bytes) -> int:
        with self.lock:
            try:
                raw = self._state._db.get_raw(bytes(address))
            except KeyError:
                return 0
            from qsc.generated import qsc_pb2
            pbdata = qsc_pb2.OptimizedAddressState()
            pbdata.ParseFromString(bytes(raw))
            return int(pbdata.staked_balance)

    def get_validator_registry(self):
        """Current validator registry (from the live state DB)."""
        return self._state.get_validator_registry()

    def get_validator_registry_at(self, height: int):
        """Validator registry as committed at the canonical block ``height``."""
        from qsc.generated import qsc_pb2
        block = self.get_block_by_number(int(height))
        if block is None:
            return qsc_pb2.ValidatorRegistry()
        return self.get_validator_registry_at_hash(block.headerhash)

    def get_validator_registry_at_hash(self, headerhash: bytes):
        """Validator registry as committed at a specific block's state root."""
        from qsc.core.validator_registry import registry_from_value, POS_REGISTRY_ADDRESS
        from qsc.generated import qsc_pb2
        block = self.get_block(bytes(headerhash))
        if block is None or self._state_tree is None:
            return qsc_pb2.ValidatorRegistry()
        height = int(block.block_number)
        try:
            proof = self._state_tree.prove_at(
                bytes(block.blockheader.state_root),
                address_key(registry_address_at(height), height=height))
        except (KeyError, ValueError):
            return qsc_pb2.ValidatorRegistry()
        return registry_from_value(proof.get('value'))

    def _state_tree_uses_keccak(self, height) -> bool:
        return int(height) >= int(pos.KECCAK512_ACTIVATION_HEIGHT)

    def _ensure_state_tree_for_height(self, height, state_container=None, batch=None):
        """Make the live state tree match the hash rule at ``height``.

        At the migration fork every leaf key and node hash changes, so the tree
        is rebuilt from the state DB plus the current block's overlay unless a
        pre-built tree for this height is ready (see _maybe_prepare_shadow_tree).
        """
        want_keccak = self._state_tree_uses_keccak(height)
        if self._state_tree is not None and \
                bool(getattr(self._state_tree, 'keccak', False)) == want_keccak:
            return
        if self._adopt_shadow_tree(height):
            return
        if state_container is not None:
            self._state_tree = build_persistent_tree_with_overlay(
                self._state, state_container, self._state._db, batch, height=height)
        else:
            self._state_tree = build_persistent_tree(self._state, self._state._db,
                                                     batch, height=height)

    def _invalidate_shadow_tree(self):
        """Drop the pre-built tree and cancel any background build."""
        with self._shadow_lock:
            self._shadow_generation += 1
            cancel = self._shadow_cancel
            self._shadow_cancel = None
            self._shadow_tree = None
            self._shadow_tree_height = None
            self._shadow_tree_target = None
            self._shadow_replay = []
            self._shadow_pending = None
            self._shadow_building = False
            self._shadow_base_hash = None
        if cancel is not None:
            cancel.set()

    def _promote_shadow_pending_locked(self):
        """Adopt a finished background build and replay blocks applied since."""
        if self._shadow_pending is None:
            return
        pending = self._shadow_pending
        self._shadow_pending = None
        if len(pending) == 3:
            base_height, base_hash, tree = pending
        else:
            base_height, tree = pending
            base_hash = None
        replay = self._shadow_replay
        self._shadow_replay = []
        applied = int(base_height)
        try:
            tree.set_batch(None)
            tree.begin()
            for item in replay:
                if len(item) == 3:
                    entry_height, entry_hash, entries = item
                else:
                    entry_height, entries = item
                    entry_hash = None
                entry_height = int(entry_height)
                if entry_height <= applied:
                    continue
                if entry_height != applied + 1:
                    raise ValueError('gap in state-tree replay')
                for key, value in self._entries_to_tree_updates(
                        entries, self._shadow_tree_target):
                    tree.update(key, value)
                applied = entry_height
                if entry_hash is not None:
                    base_hash = bytes(entry_hash)
            tree.commit()
        except Exception as exc:
            logger.warning('State-tree pre-build replay failed: %s', exc)
            try:
                tree.rollback()
            except Exception:
                pass
            self._shadow_tree = None
            self._shadow_tree_height = None
            self._shadow_tree_target = None
            self._shadow_base_hash = None
            return
        self._shadow_tree = tree
        self._shadow_tree_height = applied
        self._shadow_base_hash = base_hash

    def _shadow_root_for_block(self, block, height):
        """Root of the pre-built tree at the block's parent, or None."""
        with self._shadow_lock:
            self._promote_shadow_pending_locked()
            tree = self._shadow_tree
            if tree is None or self._shadow_tree_target != int(height):
                return None
            if self._shadow_tree_height != int(height) - 1:
                return None
            last = self._last_block
            if last is None or int(last.block_number) != int(height) - 1:
                return None
            if bytes(last.headerhash) != bytes(block.prev_headerhash):
                return None
            if self._shadow_base_hash is None \
                    or bytes(self._shadow_base_hash) != bytes(last.headerhash):
                return None
            return tree.root

    def _adopt_shadow_tree(self, height):
        """Take over the pre-built tree for ``height``, or return False."""
        with self._shadow_lock:
            self._promote_shadow_pending_locked()
            tree = self._shadow_tree
            if tree is None:
                return False
            last = self._last_block
            valid = (self._shadow_tree_target == int(height)
                     and self._shadow_tree_height == int(height) - 1
                     and last is not None
                     and int(last.block_number) == int(height) - 1
                     and self._shadow_base_hash is not None
                     and bytes(self._shadow_base_hash) == bytes(last.headerhash))
            if not valid:
                self._invalidate_shadow_tree()
                return False
            self._shadow_tree = None
            self._shadow_tree_height = None
            self._shadow_tree_target = None
            self._shadow_base_hash = None
            self._shadow_building = False
            self._shadow_replay = []
            self._state_tree = tree
            return True

    def _maybe_prepare_shadow_tree(self):
        """Start building the next-format state tree when an upgrade is near."""
        height = self.height
        if height < 0 or self._state_tree is None:
            return
        upgrade = pos.next_state_tree_upgrade_height(height)
        lead = int(getattr(pos, 'STATE_TREE_PREBUILD_LEAD_BLOCKS', 0) or 0)
        if upgrade is None or upgrade - height > lead:
            with self._shadow_lock:
                active = (self._shadow_tree is not None or self._shadow_building
                          or self._shadow_pending is not None)
            if active:
                self._invalidate_shadow_tree()
            return
        with self._shadow_lock:
            self._promote_shadow_pending_locked()
            if self._shadow_tree_target == int(upgrade) and (
                    self._shadow_building or self._shadow_pending is not None
                    or self._shadow_tree is not None):
                return
        self._invalidate_shadow_tree()
        with self._shadow_lock:
            generation = self._shadow_generation
            cancel = threading.Event()
            self._shadow_cancel = cancel
            self._shadow_tree_target = int(upgrade)
            self._shadow_building = True
            self._shadow_replay = []
            self._shadow_tree = None
            self._shadow_tree_height = None
            self._shadow_base_hash = None
            self._shadow_pending = None
            base_hash = (bytes(self._last_block.headerhash)
                         if self._last_block is not None else None)
        try:
            snapshot = self._state._db.db.snapshot()
        except Exception as exc:
            logger.warning('Could not snapshot state for tree pre-build: %s', exc)
            with self._shadow_lock:
                self._shadow_building = False
                self._shadow_tree_target = None
            return
        db = self._state._db
        worker = threading.Thread(target=self._shadow_tree_worker,
                                  args=(snapshot, db, int(upgrade), int(height),
                                        base_hash, generation, cancel),
                                  name='qsc-state-tree-preload', daemon=True)
        worker.start()
        logger.info('Started state-tree pre-build for height #%s from #%s', upgrade, height)

    def _shadow_tree_worker(self, snapshot, db, tree_height, base_height, base_hash,
                            generation, cancel):
        tree = None
        try:
            tree = build_persistent_tree_from_snapshot(
                snapshot, db, height=tree_height, cancelled=cancel.is_set)
        except Exception as exc:
            logger.warning('State-tree pre-build for #%s failed: %s', tree_height, exc)
        finally:
            try:
                snapshot.close()
            except Exception:
                pass
        with self._shadow_lock:
            if generation != self._shadow_generation or cancel.is_set():
                return
            self._shadow_building = False
            if tree is not None:
                tree._db = db
                self._shadow_pending = (int(base_height), base_hash, tree)

    def _block_tree_entries(self, state_container, overlay_index=None):
        """Leaf values a block writes to the state tree, without keys.

        Keys depend on the tree format (SHA-256 or Keccak-512) and are built
        for a height by _entries_to_tree_updates. Values do not depend on the
        format, so they are computed once for both the live tree and a
        pre-built tree in the next format.
        """
        entries = []
        if overlay_index is None and state_container.addresses_state:
            overlay_index = build_overlay_index(state_container)
        for address, account in state_container.addresses_state.items():
            if is_committed_address(address):
                entries.append(('address', bytes(address),
                                account_value_overlay(self._state._db, address, account,
                                                      state_container,
                                                      overlay_index=overlay_index)))
        reg = state_container.validator_registry
        if reg is None or len(reg.entries) == 0:
            entries.append(('registry', None, None))
        else:
            entries.append(('registry', None, registry_value(reg)))
        book = state_container.delegation_book
        if book is None or len(book.entries) == 0:
            entries.append(('delegation', None, None))
        else:
            entries.append(('delegation', None, book_value(book)))
        added, removed = self._timelock_change_ids(state_container)
        records = {bytes(record.timelock): record
                   for record in (state_container.timelock_set.records
                                  if state_container.timelock_set is not None else [])}
        for lock_id in added:
            record = records.get(bytes(lock_id))
            if record is not None:
                entries.append(('timelock', bytes(lock_id), timelock.entry_value(record)))
        for lock_id in removed:
            entries.append(('timelock', bytes(lock_id), None))
        record = getattr(state_container, 'policy_record', None)
        if record is None or not (record.revision or len(record.active) or len(record.scheduled)):
            entries.append(('policy', None, None))
        else:
            entries.append(('policy', None, policy_value(record)))
        return entries

    @staticmethod
    def _entries_to_tree_updates(entries, key_height):
        """Turn leaf entries into (key, value) updates for a tree format."""
        updates = []
        for kind, ident, value in entries:
            if kind == 'address':
                key = address_key(ident, height=key_height)
            elif kind == 'registry':
                key = address_key(registry_address_at(key_height), height=key_height)
            elif kind == 'delegation':
                key = address_key(delegation_book_address_at(key_height), height=key_height)
            elif kind == 'timelock':
                key = timelock.entry_key(ident, height=key_height)
            else:
                key = address_key(policy_address_at(key_height), height=key_height)
            updates.append((key, value))
        return updates

    def _mirror_block_updates_to_shadow(self, block_height, entries, batch,
                                        block_hash=None, parent_hash=None):
        """Keep the pre-built tree in step with an applied block."""
        with self._shadow_lock:
            self._promote_shadow_pending_locked()
            if self._shadow_building:
                if len(self._shadow_replay) >= max(64, int(pos.STATE_TREE_PREBUILD_LEAD_BLOCKS)):
                    self._invalidate_shadow_tree()
                    return
                self._shadow_replay.append((int(block_height), block_hash, entries))
                return
            tree = self._shadow_tree
            if tree is None or self._shadow_tree_height != int(block_height) - 1:
                return
            if parent_hash is not None and (
                    self._shadow_base_hash is None
                    or bytes(self._shadow_base_hash) != bytes(parent_hash)):
                self._invalidate_shadow_tree()
                return
            # Keep the shadow tree's writes out of the block batch: a failed
            # mirror must not leave queued tree nodes behind when the block
            # batch is discarded or committed.
            try:
                updates = self._entries_to_tree_updates(entries, self._shadow_tree_target)
                shadow_batch = self._state.batch
                tree.set_batch(shadow_batch)
                tree.begin()
                for key, value in updates:
                    tree.update(key, value)
                tree.commit()
                self._state.write_batch(shadow_batch)
            except Exception as exc:
                logger.warning('State-tree pre-build update failed at #%s: %s',
                               block_height, exc)
                try:
                    tree.rollback()
                except Exception:
                    pass
                self._shadow_tree = None
                self._shadow_tree_height = None
                self._shadow_tree_target = None
                self._shadow_base_hash = None
                return
            self._shadow_tree_height = int(block_height)
            if block_hash is not None:
                self._shadow_base_hash = bytes(block_hash)

    def _commit_validator_registry(self, state_container, height=None):
        reg = state_container.validator_registry
        if height is None:
            height = state_container.block_number
        key = address_key(registry_address_at(height), height=height)
        if reg is None or len(reg.entries) == 0:
            self._state_tree.update(key, None)
        else:
            self._state_tree.update(key, registry_value(reg))

    def get_delegation_book(self):
        """Delegation book from the live state DB (empty before any delegation)."""
        return self._state.get_delegation_book()

    def get_delegation_book_at(self, height: int):
        """Delegation book as committed at the canonical block ``height``."""
        block = self.get_block_by_number(int(height))
        if block is None:
            from qsc.generated import qsc_pb2
            return qsc_pb2.DelegationBook()
        return self.get_delegation_book_at_hash(block.headerhash)

    def get_delegation_book_at_hash(self, headerhash: bytes):
        """Delegation book as committed at a specific block's state root."""
        from qsc.core.delegation import DELEGATION_BOOK_ADDRESS, book_from_value
        from qsc.generated import qsc_pb2
        block = self.get_block(bytes(headerhash))
        if block is None or self._state_tree is None:
            return qsc_pb2.DelegationBook()
        height = int(block.block_number)
        try:
            proof = self._state_tree.prove_at(
                bytes(block.blockheader.state_root),
                address_key(delegation_book_address_at(height), height=height))
        except (KeyError, ValueError):
            return qsc_pb2.DelegationBook()
        return book_from_value(proof.get('value'))

    def get_timelock_set(self):
        """Outstanding timelocks from the live state DB."""
        return self._state.get_timelock_set()

    @staticmethod
    def _timelock_change_ids(state_container):
        """Locks this block added and settled, relative to the parent's set."""
        if state_container.timelock_set is None:
            return set(), set()
        return timelock.changes(state_container.timelock_set,
                                getattr(state_container, 'timelock_ids_at_load', ()))

    def _commit_timelock_set(self, state_container, height=None):
        """Write only the leaves of the locks this block added or settled.

        Each lock has its own leaf, so creating or claiming one no longer
        re-serialises every outstanding lock into the state root.
        """
        added, removed = self._timelock_change_ids(state_container)
        records = {bytes(record.timelock): record
                   for record in (state_container.timelock_set.records
                                  if state_container.timelock_set is not None else [])}
        if height is None:
            height = state_container.block_number
        for lock_id in added:
            record = records.get(bytes(lock_id))
            if record is not None:
                self._state_tree.update(timelock.entry_key(lock_id, height=height),
                                        timelock.entry_value(record))
        for lock_id in removed:
            self._state_tree.update(timelock.entry_key(lock_id, height=height), None)

    def _commit_delegation_book(self, state_container, height=None):
        book = state_container.delegation_book
        if height is None:
            height = state_container.block_number
        key = address_key(delegation_book_address_at(height), height=height)
        if book is None or len(book.entries) == 0:
            self._state_tree.update(key, None)
        else:
            self._state_tree.update(key, book_value(book))

    def get_policy(self):
        """Policy record from the live state DB (empty record = defaults in force)."""
        return self._state.get_policy()

    def get_policy_at(self, height: int):
        """Policy record as committed at the canonical block ``height``."""
        block = self.get_block_by_number(int(height))
        if block is None:
            return policy_from_value(b'')
        return self.get_policy_at_hash(block.headerhash)

    def get_policy_at_hash(self, headerhash: bytes):
        """Policy record as committed at a specific block's state root."""
        block = self.get_block(bytes(headerhash))
        if block is None or self._state_tree is None:
            return policy_from_value(b'')
        height = int(block.block_number)
        try:
            proof = self._state_tree.prove_at(
                bytes(block.blockheader.state_root),
                address_key(policy_address_at(height), height=height))
        except (KeyError, ValueError):
            return policy_from_value(b'')
        return policy_from_value(proof.get('value'))

    def _policy_at_root(self, state_root: bytes):
        """Policy record committed at ``state_root``, or an empty record.

        Consensus-role checks read the record from the state root they are
        already validating against, so they never need the canonical block: a
        node without a state tree (tests, a pruned or legacy data dir) gets the
        empty record, which retires nothing.
        """
        tree = getattr(self, '_state_tree', None)
        if tree is None or not state_root:
            return policy_from_value(b'')
        state_root = bytes(state_root)
        keccak = len(state_root) == 64
        address = POLICY_ADDRESS_KECCAK if keccak else POLICY_ADDRESS
        try:
            proof = tree.prove_at(state_root, address_key(address, keccak=keccak))
        except (KeyError, ValueError):
            return policy_from_value(b'')
        return policy_from_value(proof.get('value'))

    def _policy_for_parent(self, prev_headerhash: bytes):
        """Policy record in the parent block's state, or None when unknown."""
        if getattr(self, '_state_tree', None) is None:
            return None
        try:
            parent = self.get_block(bytes(prev_headerhash))
        except (AttributeError, KeyError):
            return None
        if parent is None:
            return None
        return self._policy_at_root(parent.blockheader.state_root)

    def _commit_policy(self, state_container, height=None):
        record = getattr(state_container, 'policy_record', None)
        if height is None:
            height = state_container.block_number
        key = address_key(policy_address_at(height), height=height)
        if record is None or not (record.revision or len(record.active) or len(record.scheduled)):
            self._state_tree.update(key, None)
        else:
            self._state_tree.update(key, policy_value(record))

    def approval_rule_in_force(self, state_container, height=None):
        """Rule a policy update is judged by: the record's, else the bootstrap."""
        record = getattr(state_container, 'policy_record', None)
        if height is None:
            height = getattr(state_container, 'policy_effective_height',
                             state_container.block_number)
        return record_rule(record, int(pos.min_stake_at(height)), height=height)

    def get_unbonding_height(self, address: bytes) -> int:
        with self.lock:
            try:
                raw = self._state._db.get_raw(bytes(address))
            except KeyError:
                return 0
            from qsc.generated import qsc_pb2
            pbdata = qsc_pb2.OptimizedAddressState()
            pbdata.ParseFromString(bytes(raw))
            return int(pbdata.unbonding_height)

    def get_unbonding_balance(self, address: bytes) -> int:
        with self.lock:
            try:
                raw = self._state._db.get_raw(bytes(address))
            except KeyError:
                return 0
            from qsc.generated import qsc_pb2
            pbdata = qsc_pb2.OptimizedAddressState()
            pbdata.ParseFromString(bytes(raw))
            return int(pbdata.unbonding_balance)

    def get_block_header_hash_by_number(self, block_number) -> Optional[bytes]:
        with self.lock:
            return self._blocks.get_block_header_hash_by_number(block_number)

    def get_block(self, header_hash: bytes) -> Optional[Block]:
        with self.lock:
            return self._blocks.get_block(header_hash)

    def get_address_balance(self, address: bytes) -> int:
        with self.lock:
            return self.get_optimized_address_state(address).balance

    def get_pending_reward(self, address: bytes) -> int:
        with self.lock:
            address_state = self.get_optimized_address_state(address)
            if address_state is None:
                return 0
            return int(address_state.pending_reward)

    def get_pending_reward_at_hash(self, headerhash: bytes, address: bytes) -> int:
        """Pending reward at a specific block's committed state root."""
        with self.lock:
            block = self.get_block(bytes(headerhash))
            if block is None or self._state_tree is None:
                return 0
            pbdata = self._committed_account(block.blockheader.state_root, address)
            if pbdata is None:
                return 0
            return int(pbdata.pending_reward)

    def get_address_is_used(self, address: bytes) -> bool:
        with self.lock:
            return self._accounts.get_address_is_used(address)

    def get_address_state(self,
                          address: bytes,
                          exclude_ots_bitfield: bool = False,
                          exclude_transaction_hashes: bool = False) -> AddressState:
        """
        Transform Optimized Address State into Older Address State format
        This should only be used by API.
        """
        optimized_address_state = self.get_optimized_address_state(address)
        ots_bitfield = []
        transaction_hashes = list()
        tokens = OrderedDict()
        slave_pks_access_type = OrderedDict()

        max_bitfield_page = ceil((2 ** optimized_address_state.height) / config.dev.ots_tracking_per_page)
        if not exclude_ots_bitfield:
            ots_bitfield = [b'\x00'] * max(1024, int(ceil((2 ** optimized_address_state.height) / 8)))
            for page in range(1, max_bitfield_page + 1):
                offset = (page - 1) * config.dev.ots_tracking_per_page
                page_data = self.get_bitfield(address, page)
                for data in page_data:
                    if offset >= len(ots_bitfield):
                        break
                    ots_bitfield[offset] = data
                    offset += 1

        if not exclude_transaction_hashes:
            max_transaction_hash_page = ceil(optimized_address_state.transaction_hash_count() / config.dev.data_per_page)

            for page in range(0, max_transaction_hash_page + 1):
                page_data = self.get_transaction_hashes(address, page * config.dev.data_per_page)
                transaction_hashes.extend(page_data)

            max_token_page = ceil(optimized_address_state.tokens_count() / config.dev.data_per_page)

            for page in range(0, max_token_page + 1):
                page_data = self.get_token_transaction_hashes(address, page * config.dev.data_per_page)
                for token_txn_hash in page_data:
                    token_balance = self.get_token(address, token_txn_hash)
                    # token_balance None is only possible when the token transaction
                    # is done by a QRL address as an owner, which has not been
                    # assigned any token balance.
                    if token_balance is None:
                        continue
                    tokens[token_txn_hash] = token_balance.balance

            max_slave_page = ceil(optimized_address_state.slaves_count() / config.dev.data_per_page)

            for page in range(0, max_slave_page + 1):
                page_data = self.get_slave_transaction_hashes(address, page * config.dev.data_per_page)
                for slave_txn_hash in page_data:
                    metadata = self.get_tx_metadata(slave_txn_hash)
                    if metadata is None:
                        continue
                    tx, _ = metadata
                    for slave_pk in tx.slave_pks:
                        slave_meta_data = self.get_slave_pk_access_type(address, slave_pk)
                        slave_pks_access_type[str(slave_pk)] = slave_meta_data.access_type

        addr_state = AddressState.create(address=optimized_address_state.address,
                                         nonce=optimized_address_state.nonce,
                                         balance=optimized_address_state.balance,
                                         ots_bitfield=ots_bitfield,
                                         tokens=tokens,
                                         slave_pks_access_type=slave_pks_access_type,
                                         ots_counter=0,
                                         staked_balance=optimized_address_state.staked_balance,
                                         unbonding_balance=optimized_address_state.unbonding_balance,
                                         unbonding_height=optimized_address_state.unbonding_height)
        addr_state.transaction_hashes.extend(transaction_hashes)

        return addr_state

    def get_optimized_address_state(self, address: bytes) -> OptimizedAddressState:
        with self.lock:
            return self._accounts.get_optimized_address_state(address)

    def get_multi_sig_address_state(self, address: bytes) -> MultiSigAddressState:
        with self.lock:
            return self._accounts.get_multi_sig_address_state(address)

    def get_bitfield(self, address: bytes, page: int):
        with self.lock:
            return self._accounts.get_bitfield(address, page)

    def is_slave(self, master_address: bytes, slave_pk: bytes) -> bool:
        with self.lock:
            return self._accounts.is_slave(master_address, slave_pk)

    def get_slave_pk_access_type(self, address: bytes, slave_pk: bytes) -> qsc_pb2.SlaveMetadata:
        with self.lock:
            return self._accounts.get_slave_pk_access_type(address, slave_pk)

    def get_transaction_hashes(self, address: bytes, item_index: int) -> list:
        with self.lock:
            return self._accounts.get_transaction_hashes(address, item_index)

    def get_multi_sig_spend_txn_hashes(self, multi_sig_address: bytes, item_index: int) -> list:
        with self.lock:
            return self._accounts.get_multi_sig_spend_txn_hashes(multi_sig_address, item_index)

    def get_token_transaction_hashes(self, address: bytes, item_index: int) -> list:
        with self.lock:
            return self._accounts.get_token_transaction_hashes(address, item_index)

    def get_slave_transaction_hashes(self, address: bytes, item_index: int) -> list:
        with self.lock:
            return self._accounts.get_slave_transaction_hashes(address, item_index)

    def get_lattice_pks_transaction_hashes(self, address: bytes, item_index: int) -> list:
        with self.lock:
            return self._accounts.get_lattice_pks_transaction_hashes(address, item_index)

    def get_multi_sig_addresses(self, address: bytes, item_index: int) -> list:
        with self.lock:
            return self._accounts.get_multi_sig_addresses(address, item_index)

    def get_inbox_message_transaction_hashes(self, address: bytes, item_index: int) -> list:
        with self.lock:
            return self._accounts.get_inbox_message_transaction_hashes(address, item_index)

    def get_vote_stats(self, multi_sig_spend_txn_hash: bytes) -> VoteStats:
        with self.lock:
            return self._accounts.get_vote_stats(multi_sig_spend_txn_hash)

    def get_token(self, address: bytes, token_txhash: bytes) -> qsc_pb2.TokenBalance:
        with self.lock:
            return self._accounts.get_token(address, token_txhash)

    def validate_all(self, tx: Transaction, check_nonce: bool) -> bool:
        with self.lock:
            addresses_set = set()
            tx.set_affected_address(addresses_set)
            # The next block extends the current tip, so its liveness window is
            # the one ending here.
            tip = getattr(self._last_block, 'headerhash', b'') if self._last_block else b''
            state_container = self.new_state_container(addresses_set, self.height + 1, True, None,
                                                       parent_headerhash=tip)
            if state_container is None:
                return False
            if not self.update_state_container(tx, state_container):
                return False
            return tx.validate_all(state_container, check_nonce)

    def validate_tx(self,
                    tx: Transaction,
                    addresses_state: dict,
                    addresses_bitfield: dict,
                    tokens: dict,
                    slaves: dict) -> bool:
        with self.lock:
            return self._state.validate_tx(tx, addresses_state, addresses_bitfield, tokens, slaves)

    def apply_txn(self, tx: Transaction, state_container: StateContainer) -> bool:
        with self.lock:
            return tx.apply(self._state, state_container)

    def get_tx_metadata(self, transaction_hash) -> list:
        with self.lock:
            return TransactionMetadata.get_tx_metadata(self._state, transaction_hash)

    def get_last_transactions(self):
        with self.lock:
            return LastTransactions.get_last_txs(self._state)

    def get_unconfirmed_transaction(self, transaction_hash) -> list:
        with self.lock:
            for tx_set in self.tx_pool.transactions:
                tx = tx_set[1].transaction
                if tx.txhash == transaction_hash:
                    return [tx, tx_set[1].timestamp]
            if transaction_hash in self.tx_pool.pending_tx_pool_hash:
                for tx_set in self.tx_pool.pending_tx_pool:
                    tx = tx_set[1].transaction
                    if tx.txhash == transaction_hash:
                        return [tx, tx_set[1].timestamp]

            return []

    def get_block_metadata(self, header_hash: bytes) -> Optional[BlockMetadata]:
        with self.lock:
            return self._blocks.get_block_metadata(header_hash)

    def get_blockheader_and_metadata(self, block_number=0) -> Tuple:
        with self.lock:
            block_number = block_number or self.height  # if both are non-zero, then block_number takes priority

            result = (None, None)
            block = self._blocks.get_block_by_number(block_number)
            if block:
                blockheader = block.blockheader
                blockmetadata = self._blocks.get_block_metadata(blockheader.headerhash)
                result = (blockheader, blockmetadata)

            return result

    @staticmethod
    def transaction_meets_base_fee(block, tx) -> bool:
        # Slashing and liveness charges carry chain-derivable evidence and a
        # zero fee by rule, so they are never judged against the base fee.
        if isinstance(tx, CoinBase) or is_zero_fee_protocol_transaction(tx):
            return True
        return tx.fee >= int(block.blockheader.base_fee) * tx.size

    @staticmethod
    def transaction_pays_base_fee(block, tx) -> bool:
        """Whether ``tx`` pays for the block space it occupies."""
        return int(tx.fee) >= int(block.blockheader.base_fee) * int(tx.size)

    @staticmethod
    def free_tx_budget(height: int) -> int:
        """How many zero-fee transactions a block may carry.

        Before the activation height the rule does not exist, so the budget is
        unlimited and the old behaviour is reproduced exactly.
        """
        if int(height) < pos.HARDENING_ACTIVATION_HEIGHT:
            return 1 << 30
        return int(pos.MAX_FREE_TXS_PER_BLOCK)

    def next_base_fee(self, parent_block) -> int:
        """EIP-1559-lite per-byte base fee for the child of ``parent_block``."""
        if parent_block is None:
            return 0
        blockheader = getattr(parent_block, 'blockheader', None)
        if blockheader is None:
            return 0
        parent_fee = int(blockheader.base_fee)
        size_limit = self.get_block_size_limit(parent_block, config.dev)
        if not size_limit:
            size_limit = config.dev.block_min_size_limit_in_bytes
        target = max(1, int(size_limit) // 2)
        parent_size = int(parent_block.size)
        if parent_size > target:
            delta = max(1, parent_fee * (parent_size - target) // target // 8)
            next_fee = min(int(config.dev.base_fee_max), parent_fee + delta)
        elif parent_size < target:
            if parent_fee == 0:
                next_fee = 0
            else:
                delta = max(1, parent_fee * (target - parent_size) // target // 8)
                next_fee = max(0, parent_fee - delta)
        else:
            next_fee = parent_fee
        try:
            child_height = int(parent_block.block_number) + 1
        except (AttributeError, TypeError, ValueError):
            child_height = 0
        if child_height >= int(pos.PARAMETER_FIX_ACTIVATION_HEIGHT):
            next_fee = max(int(pos.BASE_FEE_MIN), next_fee)
        return next_fee

    def get_block_size_limit(self, block: Block, dev_config: DevConfig):
        with self.lock:
            return Block.get_block_size_limit(self._state, block, dev_config)

    def reconsider_side_block(self, headerhash: bytes) -> bool:
        """Switch to a stored sibling block when fork choice now prefers it.

        The block was checked when it first arrived, so only the fork-choice
        preference can change. A later precommit can make a sibling the only
        block the chain can still finalize. Never crosses the finalized height.
        """
        headerhash = bytes(headerhash)
        with self.lock:
            last = self._last_block
            if last is None or headerhash == bytes(last.headerhash):
                return False
            block = self.get_block(headerhash)
            if block is None:
                return False
            if int(block.block_number) != int(last.block_number):
                return False
            if bytes(block.prev_headerhash) != bytes(last.prev_headerhash):
                return False
            if int(block.block_number) <= int(self.finalized_height()):
                return False
            if not self._pos_branch_should_win(block):
                return False
            fork_state = qscstateinfo_pb2.ForkState(initiator_headerhash=headerhash)
            self._state.put_fork_state(fork_state)
            return self._fork_recovery(block, fork_state)

    def discard_unfinalized_tip(self, headerhash: bytes) -> bool:
        """Remove an unfinalized local tip that became stale before broadcast."""
        headerhash = bytes(headerhash)
        with self.lock:
            last = getattr(self, '_last_block', None)
            if last is None or bytes(last.headerhash) != headerhash:
                return False
            if int(last.block_number) <= int(self.finalized_height()):
                return False
            parent_hash = bytes(last.prev_headerhash)
            removed, ok = self._rollback(parent_hash)
            if ok:
                self.trigger_miner = True
                logger.warning('Discarded stale local block #%s %s',
                               last.block_number, bin2hstr(headerhash))
            return bool(ok)

    def is_stale_proposal_block(self, block) -> bool:
        """Whether a live block arrived after its proposal round ended."""
        try:
            height = int(block.block_number)
            if height < int(pos.ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT):
                return False
            block_round = pos.proposal_round(block.blockheader)
            if block_round < 0:
                return False
            parent = self.get_block(block.prev_headerhash)
            if parent is None:
                return False
            interval = max(1, int(getattr(config.user, 'pos_block_interval', 5)))
            current = pos.current_proposal_round(
                parent.timestamp, height, interval, ntp.getTime())
            return current > block_round
        except Exception:
            return False

    def rollback_to_block(self, headerhash: bytes):
        """Drop unfinalized blocks down to the given hash, for fork recovery.

        Returns (removed_hashes, ok). It refuses to cross the finalized height,
        so a node can only ever abandon blocks the network has not settled on.
        """
        with self.lock:
            return self._rollback(headerhash)

    def restore_removed_chain(self, removed_hashes: list) -> bool:
        """Re-apply a chain path removed by rollback_to_block.

        Used when a competing branch fails after it forced a rollback. The
        old block rows and metadata are still stored; applying them from the
        fork point restores the old tip and state in one pass per block.
        """
        hashes = [bytes(item) for item in (removed_hashes or [])]
        if not hashes:
            return True
        with self.lock:
            self._invalidate_shadow_tree()
            for header_hash in reversed(hashes):
                block = Block.get_block(self._state, header_hash)
                if block is None:
                    logger.warning('Cannot restore removed block %s', bin2hstr(header_hash))
                    return False
                batch = self._state.batch
                if not self._apply_state_changes(block, batch):
                    logger.warning('Failed to restore removed block #%s', block.block_number)
                    return False
                Block.put_block(self._state, block, batch)
                if not self._update_chainstate(block, batch):
                    return False
                self._state.write_batch(batch)
            self.trigger_miner = True
            return True

    def get_block_is_duplicate(self, block: Block) -> bool:
        with self.lock:
            return block.get_block(self._state, block.headerhash) is not None

    def get_config_by_block_number(self, block_number: int) -> config.DevConfig:
        dev_config = config.dev
        if block_number == 0:
            return dev_config

        with self.lock:
            while dev_config.activation_block_number >= block_number:
                dev_config_pb_data = self._state.get_dev_config_state(dev_config.prev_state_key)
                dev_config = config.DevConfig(dev_config_pb_data, True, True)
            return dev_config

    def _certificate_signers(self, state_hash: bytes, height: int = None):
        """Keyring and stake weights a certificate for that state must satisfy.

        Read from the parent's parent state, which is committed: a validator
        that registered in the parent block cannot vote on the parent, and two
        nodes validating the same block see the same set on every branch.
        """
        from qsc.crypto.misc import address_from_pk
        state_hash = bytes(state_hash)
        cache = getattr(self, '_certificate_signer_cache', None)
        if not isinstance(cache, dict):
            cache = {}
            try:
                self._certificate_signer_cache = cache
            except AttributeError:
                pass
        # The weight rule depends on the height, so a caller that knows it must
        # pass it. A state hash that names a stored block gives it too.
        basis = None if height is None else int(height)
        if basis is None:
            try:
                state_block = self.get_block(bytes(state_hash))
                basis = int(state_block.block_number) if state_block is not None else 0
            except Exception:
                basis = 0
        cache_key = (bytes(state_hash), int(basis))
        if cache_key in cache:
            return cache[cache_key]
        keyring = {}
        weights = {}
        try:
            registry = self.get_validator_registry_at_hash(state_hash)
        except Exception:
            registry = None
        try:
            book = self.get_delegation_book_at_hash(state_hash)
        except Exception:
            book = None
        try:
            # Delegated stake is weight the validator was given, so it counts
            # toward the certificate quorum, like it does for the proposer draw.
            delegated = delegation.delegated_totals(book) if book is not None else {}
            delegated_out = (delegation.delegated_out_totals(book)
                             if book is not None else {})
        except Exception:
            delegated = {}
            delegated_out = {}
        for entry in getattr(registry, 'entries', []) or []:
            key_id = str(getattr(entry, 'key_id', '') or '')
            if not key_id or key_id in keyring:
                continue
            if bool(getattr(entry, 'slashed', False)):
                continue
            from qsc.core.validator_registry import entry_is_active
            if (int(basis) >= int(pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT) and
                    not entry_is_active(entry, int(basis))):
                continue
            try:
                public_key = bytes(entry.public_key)
            except (TypeError, ValueError):
                continue
            if not public_key:
                continue
            keyring[key_id] = {'algorithm': str(entry.algorithm),
                               'public_key': public_key.hex()}
            address = address_from_pk(public_key)
            try:
                stake = int(self.get_staked_balance_at_hash(state_hash, address))
            except Exception:
                stake = 0
            # Only a bonded key carries weight. A registered key below the bond
            # is an attester: it signs, but its vote cannot certify a block.
            # The bond is the key's own stake: the principal it delegated out
            # stays in its balance but already backs another validator.
            own = stake
            if int(basis) >= int(pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT):
                own = max(0, stake - int(delegated_out.get(address, 0)))
            if own >= int(pos.eligibility_min_stake_at(basis)):
                weights[key_id] = pos.delegated_weight(
                    stake, delegated.get(address, 0), delegated_out.get(address, 0),
                    basis)
        cache[cache_key] = (keyring, weights)
        while len(cache) > 16:
            cache.pop(next(iter(cache)))
        return keyring, weights

    def certificate_signers(self, state_hash: bytes, height: int = None):
        """Public form of ``_certificate_signers`` for the finality manager."""
        return self._certificate_signers(bytes(state_hash), height)

    def eligible_attesters(self, state_hash: bytes, height: int) -> set:
        """Key ids that may sign ``height`` as an unstaked attester.

        Read from the state before the certified block, so every node derives
        the same set on every branch: registered, not slashed, not exited at
        that height, and holding less than ``pos.MIN_STAKE``. An entry at or
        above the bond is a proposer and cannot also be paid as an attester.
        From ``pos.ATTESTER_REWARD_ACTIVATION_HEIGHT`` until
        ``pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT`` an entry also needs
        ``pos.ATTESTER_MIN_STAKE``, so an empty key is not drawn.
        """
        from qsc.core import validator_registry

        eligible = set()
        try:
            registry = self.get_validator_registry_at_hash(bytes(state_hash))
        except Exception:
            return eligible
        for entry in getattr(registry, 'entries', []) or []:
            key_id = str(getattr(entry, 'key_id', '') or '')
            if not key_id:
                continue
            if not validator_registry.entry_is_active(entry, int(height)):
                continue
            try:
                stake = int(self.get_staked_balance_at_hash(bytes(state_hash),
                                                            bytes(entry.address)))
            except Exception:
                stake = 0
            if stake < int(pos.eligibility_min_stake_at(height)):
                # Between the reward fork and the free-join fork a bond-free
                # key still has to hold the small attester stake, or the tier
                # would cost nothing to farm with empty keys. From the
                # free-join fork the tier is free for ordinary users again.
                if (not pos.attester_stake_required(height) or
                        stake >= int(pos.attester_min_stake_at(height))):
                    eligible.add(key_id)
        return eligible

    def attester_committee(self, state_hash: bytes, height: int,
                           parent_hash: bytes = b'') -> set:
        """Attesters drawn to sign and earn in the epoch that holds ``height``.

        The tier holds up to ``pos.MAX_FREE_ATTESTERS`` keys, but an epoch pays
        only ``pos.ATTESTER_COMMITTEE_SIZE`` of them. The draw reads the
        committed epoch seed and the registry and stakes at the epoch anchor,
        so one set stands for the whole epoch and every node derives the same
        one. Before ``pos.ATTESTER_DRAW_ACTIVATION_HEIGHT`` every active key
        may sign, which is the rule a chain with history was built under.
        """
        from qsc.core import pos

        height = int(height)
        if height < int(pos.ATTESTER_ONLY_ACTIVATION_HEIGHT):
            return set()
        # The chain's early blocks were certified under the rule of their time:
        # any active attester in the state before the certified block could
        # sign. The epoch-anchor draw came later and is not allowed to judge
        # those blocks, or a node could not replay them from block 1.
        if height < int(pos.AUDIT_FIX_ACTIVATION_HEIGHT):
            return self.eligible_attesters(bytes(state_hash), height)
        epoch_start = pos.attester_epoch_start(height)
        # Read the anchor along the branch only from the fork height on: an
        # older block keeps the canonical read it was built under.
        branch_parent = (bytes(parent_hash or b'')
                         if height >= int(pos.AUDIT_FIX_ACTIVATION_HEIGHT) else b'')
        anchor_hash = self._attester_draw_state_hash(
            epoch_start, state_hash, branch_parent)
        eligible = self.eligible_attesters(anchor_hash, epoch_start)
        if not eligible:
            return set()
        if height < int(pos.ATTESTER_DRAW_ACTIVATION_HEIGHT):
            return eligible
        seed = pos.epoch_seed_for(self, height, bytes(parent_hash or b''))
        cache = getattr(self, '_attester_draw_cache', None)
        if not isinstance(cache, dict):
            cache = {}
            try:
                self._attester_draw_cache = cache
            except AttributeError:
                pass
        hash_rule = int(height) >= int(pos.KECCAK512_ACTIVATION_HEIGHT)
        key = (epoch_start, bytes(anchor_hash), bytes(seed), hash_rule)
        drawn = cache.get(key)
        if drawn is None:
            size = min(int(pos.ATTESTER_COMMITTEE_SIZE), len(eligible))
            drawn = pos.attester_committee(eligible, seed, size=size, height=height)
            cache[key] = drawn
            while len(cache) > 8:
                cache.pop(next(iter(cache)))
        return drawn

    def _attester_draw_state_hash(self, anchor_height: int,
                                  fallback: bytes,
                                  parent_hash: bytes = b'') -> bytes:
        """State hash the attester draw reads: the epoch anchor block's.

        With a parent hash the anchor is read along that branch, not from the
        canonical chain: a side branch near an epoch boundary must not be drawn
        with the main chain's seed.
        """
        anchor_height = int(anchor_height)
        parent_hash = bytes(parent_hash or b'')
        if not parent_hash:
            try:
                block = self.get_block_by_number(anchor_height)
            except Exception:
                block = None
            if block is None:
                return bytes(fallback or b'')
            return bytes(block.headerhash)
        try:
            block = self.get_block(parent_hash)
        except Exception:
            block = None
        steps = 0
        limit = int(pos.EPOCH_LENGTH) + int(pos.EPOCH_SEED_DELAY)
        while block is not None and int(block.block_number) > anchor_height and steps < limit:
            try:
                block = self.get_block(bytes(block.prev_headerhash))
            except Exception:
                block = None
            steps += 1
        if block is None or int(block.block_number) > anchor_height:
            # The anchor is not on this branch. Do not read the canonical block.
            return bytes(fallback or b'')
        return bytes(block.headerhash)

    def attester_addresses(self, parent_block, certificate: bytes) -> list:
        """Addresses to pay for the attester signatures in ``certificate``.

        The certificate is the one the child block carries for ``parent_block``,
        so the key ids are read from it and the addresses from the registry the
        parent was built on. Only eligible attesters are paid: the same set the
        certificate check used, in the same order.
        """
        from qsc.core import finality

        if parent_block is None:
            return []
        if int(parent_block.block_number) < int(pos.ATTESTER_ONLY_ACTIVATION_HEIGHT):
            return []
        try:
            cert = finality.decode_certificate(bytes(certificate or b''))
        except Exception:
            cert = None
        if not cert:
            return []
        key_ids = [str(entry.get('key_id', '')) for entry in cert.get('attesters') or []]
        if not key_ids:
            return []
        try:
            registry = self.get_validator_registry_at_hash(bytes(parent_block.prev_headerhash))
        except Exception:
            return []
        eligible = self.attester_committee(
            parent_block.prev_headerhash, parent_block.block_number,
            parent_block.prev_headerhash)
        by_key = {}
        for entry in getattr(registry, 'entries', []) or []:
            key_id = str(getattr(entry, 'key_id', '') or '')
            if key_id and key_id in eligible:
                by_key[key_id] = bytes(entry.address)
        return [by_key[key_id] for key_id in key_ids if key_id in by_key]

    def count_attester_liveness(self, block, state_container) -> list:
        """Count the drawn attester slots of ``block``; return evicted key ids.

        A block carries the certificate of its parent, so the draw for the
        parent height says which attester keys were expected to sign and the
        certificate says which did. Both are in the block, so the counters are
        maintained from the block itself: no node has to keep certificates from
        the rest of the window to check the rule. The counters live on the entry
        and are judged when a window rolls over (see ``record_attester_slot``).
        """
        from qsc.core import finality
        from qsc.core.validator_registry import entry_is_active, record_attester_slot

        height = int(block.block_number)
        if height < int(pos.EVICTION_ACTIVATION_HEIGHT):
            return []
        registry = getattr(state_container, 'validator_registry', None)
        if registry is None or not len(getattr(registry, 'entries', []) or []):
            return []
        try:
            parent = self.get_block(bytes(block.prev_headerhash))
        except Exception:
            parent = None
        if parent is None:
            return []
        drawn = self.attester_committee(bytes(parent.prev_headerhash),
                                        int(parent.block_number),
                                        bytes(parent.prev_headerhash))
        if not drawn:
            return []
        try:
            cert = finality.decode_certificate(bytes(block.pos_certificate or b''))
        except Exception:
            cert = None
        if not cert:
            # No certificate, no evidence: a block that carries none (genesis, or
            # one built by a node that could not collect votes) must not count as
            # a miss for a whole tier.
            return []
        signed = {str(item.get('key_id', ''))
                  for item in cert.get('attesters') or []}
        by_key = {str(getattr(entry, 'key_id', '') or ''): entry
                  for entry in registry.entries}
        evicted = []
        for key_id in drawn:
            entry = by_key.get(str(key_id))
            if entry is None:
                continue
            if bool(getattr(entry, 'slashed', False)):
                continue
            if not entry_is_active(entry, height):
                continue
            if record_attester_slot(entry, str(key_id) in signed, height):
                logger.info('Evicted attester %s at block #%s: it missed its '
                            'slots in the window', key_id, height)
                evicted.append(str(key_id))
        return evicted

    def finality_committee(self, state_hash: bytes, height: int, block_hash: bytes):
        """Committee that may certify ``block_hash`` at ``height``, or ``None``.

        One derivation, used by certificate validation and by local
        finalisation. They must agree on membership or two nodes disagree about
        whether the chain is final; and they hold different stake snapshots if
        each computes its own.

        The draw is seeded by ``state_hash``, the ancestor the certified block
        builds on, and not by ``block_hash``: a proposer chooses its own hash,
        so a hash-based seed lets it retry until the committee favours it. Both
        forks at one height therefore share a committee; the vote message still
        binds the hash, so signing two of them stays attributable.
        """
        from qsc.core import finality
        state_hash = bytes(state_hash)
        block_hash = bytes(block_hash)
        height = int(height)
        # Local finalisation asks again on every vote for the same block, and a
        # height is retried on each one: the derivation is cheap but not free.
        cache = getattr(self, '_finality_committee_cache', None)
        if not isinstance(cache, dict):
            cache = {}
            try:
                self._finality_committee_cache = cache
            except AttributeError:
                pass
        cache_key = (state_hash, height)
        if cache_key in cache:
            return cache[cache_key]
        keyring, weights = self._certificate_signers(state_hash, height)
        committee = None
        if finality.committee_applies(keyring, height, weights):
            committee = finality.committee_draws(keyring, weights, height, state_hash)
        cache[cache_key] = committee
        while len(cache) > 8:
            cache.pop(next(iter(cache)))
        return committee

    def validate_pos_certificate(self, parent_block, certificate: bytes,
                                 child_height: int = None,
                                 log_failure: bool = True) -> bool:
        """Check the quorum certificate a child block commits for its parent.

        Before activation there is no certificate and nothing to check. After
        it, a block is invalid unless it carries a certificate that two thirds
        of the parent's bonded stake signed for exactly the parent hash: the
        same object every other node can read, which is what makes a conflicting
        finalisation attributable rather than invisible.

        Blocks below the lowest signed checkpoint are exempt: the checkpoint
        hash fixes them, so the certificate adds no trust and may already have
        been pruned. Everything at and above the checkpoint is still checked.
        """
        from qsc.core import finality
        if parent_block is None:
            return False
        height = int(child_height if child_height is not None
                     else parent_block.block_number + 1)
        if height < pos.CERTIFICATE_ACTIVATION_HEIGHT:
            return True
        # Below the lowest signed checkpoint the parent is already pinned by a
        # hash the network agreed on, and its certificate may have been pruned,
        # so requiring it would make pruned history unsyncable for no gain.
        # The checkpoint block itself is equally pinned, so its own certificate
        # is exempt too: a node that fast-synced its state has nothing before
        # the checkpoint to check that certificate against.
        checkpoints = self._get_checkpoints() or {}
        floor = certificate_verification_floor(checkpoints)
        if floor is not None and (
                parent_block.block_number <= floor
                or int(parent_block.block_number) in {int(h) for h in checkpoints}):
            return True
        certificate = bytes(certificate or b'')
        if not certificate:
            if log_failure:
                logger.warning('Block #%s has no finality certificate for its parent', height)
            return False
        cert = finality.decode_certificate(certificate)
        if cert is None:
            if log_failure:
                logger.warning('Block #%s carries a malformed finality certificate', height)
            return False
        if int(cert['height']) != int(parent_block.block_number):
            if log_failure:
                logger.warning('Finality certificate at block #%s is for height %s',
                               height, cert['height'])
            return False
        if bytes(cert['headerhash']) != bytes(parent_block.headerhash):
            if log_failure:
                logger.warning('Finality certificate at block #%s is for another hash', height)
            return False
        keyring, weights = self._certificate_signers(parent_block.prev_headerhash,
                                                     parent_block.block_number)
        # Above the committee threshold only the sampled set may certify, which
        # is what keeps the certificate (and so every block header) from growing
        # with the validator set.
        committee = self.finality_committee(parent_block.prev_headerhash,
                                            parent_block.block_number,
                                            bytes(parent_block.headerhash))
        # Before the attester tier exists no attester entry is valid; from its
        # activation only a registered key below the bond, drawn for this
        # block, may be listed. The draw keeps the certificate at 64 attester
        # entries however many keys the tier holds.
        eligible_attesters = self.attester_committee(
            parent_block.prev_headerhash, parent_block.block_number,
            parent_block.prev_headerhash)
        # A certificate may use the live-set rule local finalisation uses: the
        # validators that proposed in the window before the parent, with the
        # same more-than-one-third floor. Read it from the parent's own branch
        # so every node derives the same set for the same block.
        live_weights = None
        if committee is None and weights:
            try:
                live_weights = pos.live_stake_weights(
                    self, int(parent_block.block_number), weights,
                    tip_hash=bytes(parent_block.prev_headerhash))
            except Exception:
                live_weights = None
        if not finality.verify_certificate(
                cert, keyring, stake_weights=weights, committee=committee,
                policy_record=self._policy_at_root(
                    parent_block.blockheader.state_root),
                eligible_attesters=eligible_attesters,
                live_weights=live_weights):
            if log_failure:
                logger.warning('Finality certificate at block #%s does not meet the quorum',
                               height)
            return False
        return True

    def _validate_pos_proposer(self, blockheader: BlockHeader) -> bool:
        # Protocol constant, not a local setting: every node must agree on
        # which blocks require a proposer signature.
        if blockheader.block_number < pos.SIGNED_ACTIVATION_HEIGHT:
            return True
        # The expected signer is derived from the committed validator registry
        # and the block's own parent. It must not fall back to a locally
        # configured key: two nodes with different keys would then disagree
        # about whether the same bootstrap block is valid.
        # The proposal round decides *which* validator may sign this height. It
        # is a header field committed in the header hash, so a relabelled round
        # changes the block's identity and the signature no longer verifies.
        round_number = pos.proposal_round(blockheader)
        if round_number < 0:
            logger.warning('PoS proposal round out of range on block #%s',
                           blockheader.block_number)
            return False
        selected = pos.proposer_for(self, blockheader.block_number,
                                    blockheader.prev_headerhash,
                                    round_number)
        if selected is None:
            logger.warning('No bonded proposer is registered for block #%s',
                           blockheader.block_number)
            return False
        expected = selected.public_key
        algorithm = selected.algorithm
        if not algorithm or not expected:
            logger.warning('Selected proposer has no registered public key')
            return False
        try:
            expected = bytes.fromhex(expected) if isinstance(expected, str) else bytes(expected)
            signature = bytes(blockheader.pbdata.proposer_signature)
            public_key = bytes(blockheader.pbdata.proposer_public_key)
        except (TypeError, ValueError):
            return False
        if public_key != expected:
            logger.warning('PoS proposer public key mismatch')
            return False
        for chain_id in chainid.verification_chain_ids(blockheader.block_number):
            if pos.verify_header(expected, algorithm, blockheader.headerhash,
                                 signature, chain_id, round_number,
                                 policy_record=self._policy_for_parent(
                                     blockheader.prev_headerhash),
                                 height=blockheader.block_number):
                return True
        logger.warning('PoS proposer signature verification failed for block #%s '
                       '(chain ID fork height %s; see docs/chain-id.rst)',
                       blockheader.block_number, chainid.activation_height())
        return False

    def validate_block_proposer(self, blockheader: BlockHeader, dev_config: config.DevConfig, enable_logging=True):
        # PoS-only: block validity is the proposer signature, not a PoW nonce.
        return self._validate_pos_proposer(blockheader)

    def expected_coinbase_rewards(self, parent_block, reward_total: int,
                                 certificate: bytes = b'') -> list:
        """Protocol split of one block's reward, from the parent's committed state.

        The miner and the validator both call this, so the two derivations
        cannot drift. The attester pool is a fixed fraction of the reward; its
        bonded part is split by stake over the validator set, and its attester
        slice is split equally over the attesters that signed the parent's
        certificate -- the certificate the child block carries. An attester
        share is paid by Mode 2, so it accrues in the pending pool and stakes
        in full when the pool reaches the bond.
        """
        parent_hash = bytes(parent_block.headerhash)
        pool = int(reward_total) * int(pos.ATTESTER_FRACTION_BPS) // 10000
        if int(parent_block.block_number) < int(pos.ATTESTER_ONLY_ACTIVATION_HEIGHT):
            # Before the tier exists the whole pool is the bonded split, exactly
            # as it was: a fork height must not change an older block's coinbase.
            bonded_pool, attester_slice = pool, 0
        else:
            bonded_pool, attester_slice = pos.attester_only_split(pool)
        child_height = int(parent_block.block_number) + 1
        min_stake = pos.eligibility_min_stake_at(child_height)
        validators = pos.validators_from_registry(self, parent_block.block_number,
                                                  min_stake=min_stake,
                                                  parent_hash=parent_hash,
                                                  active_height=child_height)
        pending_lookup = (lambda address:
                          self.get_pending_reward_at_hash(parent_hash, address))
        book = self.get_delegation_book_at_hash(parent_hash)
        attesters = (self.attester_addresses(parent_block, certificate)
                     if attester_slice > 0 else [])
        if (attester_slice > 0 and not attesters and
                child_height >= int(pos.PARAMETER_FIX_ACTIVATION_HEIGHT)):
            # With no eligible attester signature the whole pool belongs to
            # the bonded set; the proposer does not keep the 5% slice.
            bonded_pool, attester_slice = pool, 0
        expected = pos.attester_distribution(
            validators, bonded_pool, pending_lookup, min_stake,
            delegators_lookup=(lambda address: delegation.delegators_of(book, address)),
            commission_bps=pos.DELEGATION_COMMISSION_BPS,
            height=child_height)
        if attester_slice <= 0:
            return expected
        return expected + pos.attester_only_distribution(
            attesters, attester_slice, seen=[entry[0] for entry in expected],
            pending_lookup=pending_lookup, min_stake=min_stake,
            height=child_height)

    def validate_coinbase_rewards(self, block: Block, parent_block: Block,
                                  fee_reward: int) -> bool:
        """Check the coinbase against the protocol reward distribution.

        Rewards are a deterministic function of the parent's committed state:
        the attester pool is a fixed fraction of the block reward, split over
        the bonded validator set by stake, and each validator's payout/stake
        split follows ``reward_allocation`` from its pending reward. Without
        this check a proposer could pay itself the attester pool (or pay
        unbonded keys), because ``CoinBase`` validation can only see totals.
        """
        if block.block_number == 0:
            return True
        if parent_block is None or not block.transactions:
            return False
        coinbase = Transaction.from_pbdata(block.transactions[0])
        if not isinstance(coinbase, CoinBase):
            logger.warning('Block #%s does not start with a coinbase', block.block_number)
            return False

        parent_hash = bytes(parent_block.headerhash)
        reward_total = int(block.blockheader.block_reward)
        # The split is recomputed from the parent's committed book and from the
        # certificate this block carries, so a proposer cannot pay a delegator
        # or an attester differently from the rule.
        expected = self.expected_coinbase_rewards(
            parent_block, reward_total, bytes(block.pbdata.pos_certificate or b''))
        actual = sorted(coinbase.rewards)
        if actual != sorted(expected):
            logger.warning('Coinbase rewards do not match the protocol distribution: '
                           'expected %d entries, got %d', len(expected), len(actual))
            return False

        proposer_staked = self.get_staked_balance_at_hash(parent_hash, coinbase.addr_to)
        proposer_pending = self.get_pending_reward_at_hash(parent_hash, coinbase.addr_to)
        proposer_credit = reward_total + int(fee_reward) - sum(item[1] for item in expected)
        payout, stake = pos.reward_allocation(
            proposer_staked, proposer_pending, proposer_credit,
            pos.eligibility_min_stake_at(int(parent_block.block_number) + 1))
        if int(coinbase.proposer_payout) != int(payout) or int(coinbase.proposer_stake) != int(stake):
            logger.warning('Coinbase proposer split does not match the protocol rule')
            return False
        return True

    def get_headerhashes(self, start_blocknumber):
        with self.lock:
            return self._blocks.get_headerhashes(start_blocknumber)

    def set_pos_state(self, pos_state):
        with self.lock:
            self._pos_state = pos_state

    def set_precommit_support(self, func):
        """Set the callback that reports local precommit stake per block."""
        with self.lock:
            self._precommit_support = func

    def set_prevote_support(self, func):
        """Set the callback that reports local prevote support per block."""
        with self.lock:
            self._prevote_support = func

    def _committed_votes(self, blocks) -> dict:
        """Latest vote per key, taken from the certificates in ``blocks``.

        A block carries the certificate of its parent, so the vote a validator
        cast is committed data, not local P2P state. Fork choice reads this map
        instead of ``PoSState.latest_votes``: two honest nodes that received
        different votes then still derive the same head from the same chain.
        """
        from qsc.core import finality

        latest = {}
        cache = getattr(self, '_committed_vote_cache', None)
        if not isinstance(cache, dict):
            cache = {}
            try:
                self._committed_vote_cache = cache
            except AttributeError:
                pass
        for header_hash in dict(blocks):
            header_hash = bytes(header_hash)
            signers = cache.get(header_hash)
            if signers is None:
                signers = []
                try:
                    block = self.get_block(header_hash)
                    certificate = b''
                    if block is not None:
                        certificate, problem = block.finality_certificate()
                        if problem:
                            certificate = b''
                    cert = (finality.decode_certificate(bytes(certificate))
                            if certificate else None)
                    if cert:
                        signers = [str(item.get('key_id', ''))
                                   for item in cert.get('signers') or ()]
                except Exception:
                    signers = []
                cache[header_hash] = signers
                while len(cache) > 512:
                    cache.pop(next(iter(cache)))
            if not signers:
                continue
            try:
                vote_block = self.get_block(header_hash)
            except Exception:
                vote_block = None
            if vote_block is None:
                continue
            height = int(vote_block.block_number) - 1
            voted_hash = bytes(vote_block.prev_headerhash)
            for key_id in signers:
                if not key_id:
                    continue
                previous = latest.get(key_id)
                if previous is None or height > previous[0]:
                    latest[key_id] = (height, voted_hash)
        return latest

    def _branch_preferred_by_height(self, block) -> bool:
        """Higher height wins; at equal height the higher header hash wins."""
        height = int(block.block_number)
        tip_height = int(self.height)
        if height != tip_height:
            return height > tip_height
        tip = getattr(self, '_last_block', None)
        if tip is None:
            return True
        return bytes(block.headerhash) > bytes(tip.headerhash)

    def _pos_branch_should_win(self, block) -> bool:
        if self._pos_state is None or self._last_block is None:
            return block.block_number > self.height

        blocks = {}
        node = self._last_block.headerhash
        for _ in range(self.re_org_limit + 2):
            canonical = self.get_block(node)
            if canonical is None:
                break
            blocks[node] = canonical.prev_headerhash
            if canonical.block_number == 0:
                break
            node = canonical.prev_headerhash

        side = {}
        node = block.headerhash
        for _ in range(self.re_org_limit + 2):
            if node in blocks:
                break
            side_block = self.get_block(node)
            if side_block is None:
                break
            side[node] = side_block.prev_headerhash
            node = side_block.prev_headerhash

        if not side:
            return True

        # Weights come from the common ancestor's committed registry, not from
        # the tip: a side branch has to be judged by the validator set that was
        # in force where the two chains diverge. Reading the tip's set made the
        # comparison wrong as soon as a validator registered or restaked.
        ancestor_height = 0
        ancestor_hash = b''
        if node in blocks:
            ancestor = self.get_block(node)
            if ancestor is not None:
                ancestor_height = ancestor.block_number
                ancestor_hash = bytes(ancestor.headerhash)
        validators = pos.validators_from_registry(
            self, ancestor_height,
            min_stake=pos.eligibility_min_stake_at(ancestor_height),
            parent_hash=ancestor_hash)

        if not validators:
            return self._branch_preferred_by_height(block)

        from qsc.core import finality
        if (self._last_block is not None
                and int(block.block_number) == int(self._last_block.block_number)
                and bytes(block.prev_headerhash) == bytes(self._last_block.prev_headerhash)
                and finality.vote_rounds_active(block.block_number)
                and callable(self._precommit_support)):
            # A sibling at the current unfinalized height with local precommit
            # votes beats the block with fewer. Only one block can still reach
            # a precommit quorum under the one-precommit rule, so following the
            # precommits is the way to finish the height.
            try:
                side_support = int(self._precommit_support(
                    int(block.block_number), bytes(block.headerhash)) or 0)
                tip_support = int(self._precommit_support(
                    int(block.block_number), bytes(self._last_block.headerhash)) or 0)
            except Exception:
                side_support = tip_support = 0
            if side_support != tip_support:
                return side_support > tip_support
            if (int(block.block_number) >=
                    int(pos.ROUND0_SPLIT_FIX_ACTIVATION_HEIGHT)
                    and callable(self._prevote_support)):
                # A 3-2 prevote split has no precommit and no certificate.
                # Follow the sibling with more prevote support so the minority
                # can move and form a quorum in the next round.
                try:
                    side_prevotes = int(self._prevote_support(
                        int(block.block_number), bytes(block.headerhash)) or 0)
                    tip_prevotes = int(self._prevote_support(
                        int(block.block_number),
                        bytes(self._last_block.headerhash)) or 0)
                except Exception:
                    side_prevotes = tip_prevotes = 0
                if side_prevotes != tip_prevotes:
                    return side_prevotes > tip_prevotes

        combined = dict(blocks)
        combined.update(side)
        if int(block.block_number) < int(pos.AUDIT_FIX_ACTIVATION_HEIGHT):
            # Before the fork the historical rule applies, so an old block is
            # judged exactly as it was when it was produced.
            try:
                head = self._pos_state.head(validators, combined)
            except Exception:
                return self._branch_preferred_by_height(block)
            return head in side
        # Score the branches from the certificates committed in the blocks, so
        # every node derives the same head from the same chain.
        votes = self._committed_votes(combined)
        if not votes:
            return self._branch_preferred_by_height(block)
        try:
            head = pos.ghost_head(validators, combined, votes)
        except Exception:
            return self._branch_preferred_by_height(block)
        return head in side

    def set_broadcast_tx(self, broadcast_tx):
        with self.lock:
            self.tx_pool.set_broadcast_tx(broadcast_tx)

    def load(self, genesis_block):
        # load() has the following tasks:
        # Write Genesis Block into State immediately
        # Register block_number <-> blockhash mapping
        # Calculate difficulty Metadata for Genesis Block
        # Generate AddressStates from Genesis Block balances
        # Apply Genesis Block's transactions to the state
        # Detect if we are forked from genesis block and if so initiate recovery.

        # Finish or restore a snapshot import that was interrupted by a crash.
        try:
            from qsc.core.state_snapshot import recover_snapshot_import
            recover_snapshot_import(self._state)
        except Exception as exc:
            logger.error('Could not recover interrupted snapshot import: %s', exc)
            return False

        # Loading Current Dev Config from State
        current_state_key = self._state.get_dev_config_current_state_key()
        if current_state_key is None:
            dev_config = config.DevConfig.create(None,
                                                 config.DevConfig.get_state_key(genesis_block.headerhash),
                                                 genesis_block.headerhash,
                                                 0,
                                                 ignore_check=True)
            dev_config_pbdata = dev_config.pbdata
            self._state.put_dev_config_state(dev_config_pbdata, None)
            current_state_key = dev_config.current_state_key
            self._state.put_dev_config_current_state_key(current_state_key, None)

        dev_config_pbdata = self._state.get_dev_config_state(current_state_key)
        config.dev.update_from_pbdata(dev_config_pbdata)

        state_migration = StateMigration()
        is_state_migration_needed = self._state.is_older_state_version()
        state_version = self._state.get_state_version()
        if is_state_migration_needed and state_version == 0:
            # Version 0 has a different layout: copy it aside and replay it into
            # the current layout before the semantic migrations run.
            state_migration.state_migration_step_1(self._state)

        height = self._state.get_mainchain_height()

        if height == -1:
            Block.put_block(self._state, genesis_block, None)
            block_number_mapping = qsc_pb2.BlockNumberMapping(headerhash=genesis_block.headerhash,
                                                              prev_headerhash=genesis_block.prev_headerhash)
            Block.put_block_number_mapping(self._state, genesis_block.block_number, block_number_mapping, None)
            parent_difficulty = string_to_uint256(str(config.user.genesis_difficulty))
            # PoS has no mining; difficulty is a fixed constant.
            self.current_difficulty = parent_difficulty

            block_metadata = BlockMetadata.create()
            block_metadata.set_block_difficulty(self.current_difficulty)
            block_metadata.set_cumulative_difficulty(self.current_difficulty)

            BlockMetadata.put_block_metadata(self._state, genesis_block.headerhash, block_metadata, None)
            if not validate_genesis_transactions(genesis_block):
                logger.error('Genesis transaction validation failed')
                return False
            state_container = apply_genesis_transactions(self._state, genesis_block)
            if state_container is None:
                return False

            if is_legacy_genesis(genesis_block):
                # The live genesis predates strict supply accounting: its
                # tracked supply starts at supplied_coins (see docs/tokenomics.rst).
                expected_supply = int(config.dev.supplied_coins)
            else:
                # A new genesis funds every balance and stake from the max-supply
                # account, so the whole allocation is tracked from block 0.
                expected_supply = genesis_allocation_total(genesis_block)
            root = root_for_container(self._state._db, state_container)
            if bytes(genesis_block.blockheader.state_root) != root:
                if is_legacy_genesis(genesis_block):
                    # Packaged legacy genesis blocks predate the current state
                    # commitment scheme; their header hash pins the allocation,
                    # so a root computed under the new scheme cannot match.
                    logger.warning('Legacy genesis state root %s != computed %s; '
                                   'accepting pinned legacy genesis',
                                   bin2hstr(genesis_block.blockheader.state_root),
                                   bin2hstr(root))
                else:
                    raise Exception('Genesis state root mismatch: header %s, computed %s' %
                                    (bin2hstr(genesis_block.blockheader.state_root), bin2hstr(root)))

            state_container.paginated_tx_hash.put_paginated_data(None)
            AddressState.put_addresses_state(self._state, state_container.addresses_state)
            self._state.put_validator_registry(state_container.validator_registry)
            self._state.put_policy(state_container.policy_record)
            state_container.paginated_bitfield.put_addresses_bitfield(None)
            TransactionMetadata.update_tx_metadata(self._state, genesis_block, None)
            # Supply is written from the per-block accounting, not from the
            # transaction metadata, so seed the genesis allocation explicitly.
            self._state._db.put_raw(b'total_coin_supply',
                                    int(expected_supply).to_bytes(8, 'big'), None)
            if self._state.total_coin_supply != expected_supply:
                raise Exception('Genesis supply mismatch: tracked %s, expected %s' %
                                (self._state.total_coin_supply, expected_supply))
            self._state_tree = build_persistent_tree_from_container(
                self._state, state_container, self._state._db, None, height=0)
            self._state._db.put_raw(b'state_root', root)
            self._state.update_mainchain_height(0, None)
            self._last_block = genesis_block
        else:
            self._last_block = self.get_block_by_number(height)
            self.current_difficulty = BlockMetadata.get_block_metadata(self._state,
                                                                       self._last_block.headerhash).block_difficulty
            tip_root = bytes(self._last_block.blockheader.state_root)
            if tip_root:
                self._state_tree = ContentAddressedStateTree(self._state._db, root=tip_root)
                self._state_tree.check_root(tip_root)
            else:
                # Legacy chain without a committed state root: rebuild once.
                self._state_tree = build_persistent_tree(
                    self._state, self._state._db, None,
                    height=int(self._last_block.block_number))
                tip_root = self._state_tree.root
            self._state._db.put_raw(b'state_root', tip_root)
            fork_state = self._state.get_fork_state()
            if fork_state:
                block = Block.get_block(self._state, fork_state.initiator_headerhash)
                self._fork_recovery(block, fork_state)

        if is_state_migration_needed:
            upgrades.run_state_migrations(self, state_version, state_migration)

        upgrades.load_schedule(self._state)
        self._load_finality()

        if getattr(config.user, 'prune_state_history_on_load', True):
            try:
                deleted = self.prune_state_history()
                if deleted:
                    logger.info('Pruned %d stale state-tree entries', deleted)
            except Exception as exc:
                logger.warning('State history pruning failed on load: %s', exc)

        self._maybe_prepare_shadow_tree()
        return True

    def _update_chainstate(self, block: Block, batch):
        """
        Make `block` the new chain tip: update the last-block/height pointers,
        remove its transactions from the pool, and write transaction metadata.
        """
        self._last_block = block
        self._update_block_number_mapping(block, batch)
        self.tx_pool.remove_tx_in_block_from_pool(block)
        self._state.update_mainchain_height(block.block_number, batch)
        self._state.update_re_org_limit(block.block_number, batch)
        if not TransactionMetadata.update_tx_metadata(self._state, block, batch):
            logger.error('Could not persist transaction metadata for block #%s', block.block_number)
            return False
        if block.block_number >= config.dev.hard_fork_heights[2]:
            banned_addr = OptimizedAddressState.get_optimized_address_state(self._state, config.dev.banned_address[0])
            if banned_addr.pbdata.balance > 0:
                banned_addr.pbdata.balance = 0
                addresses_state = {banned_addr.address: banned_addr}
                banned_addr.put_optimized_addresses_state(self._state, addresses_state)
        return True

    def _try_branch_add_block(self, block, dev_config: DevConfig, check_stale=True) -> bool:
        """
        This function returns list of bool types. The first bool represent
        if the block has been added successfully and the second bool
        represent the fork_flag, which becomes true when a block triggered
        into fork recovery.
        :param block:
        :param batch:
        :return: [Added successfully, fork_flag]
        """
        batch = self._state.batch

        # The main emission is self-bounded: the exponential decay sums to
        # exactly coin_remaining_at_genesis, so block_reward() can never exceed
        # the emission pool. Tail emission (annual inflation) is additive and
        # intentionally unbounded, so there is no total-supply ceiling here.

        if self._last_block.headerhash == block.prev_headerhash:
            if not self._apply_state_changes(block, batch):
                return False

        pos_mode = getattr(config.user, 'pos_enabled', False)
        Block.put_block(self._state, block, batch)

        last_block_metadata = BlockMetadata.get_block_metadata(self._state, self._last_block.headerhash)
        if last_block_metadata is None:
            logger.warning("Could not find log metadata for %s", bin2hstr(self._last_block.headerhash))
            self._invalidate_shadow_tree()
            return False

        last_block_difficulty = int(uint256_to_string(last_block_metadata.cumulative_difficulty))

        # Fork choice is a chain rule, not a property of whether this node
        # produces blocks. Gating it on ``pos_enabled`` let a follower accept a
        # losing side block, store it and gossip it as if it were the
        # mainchain; the branch rule has to run on every node.
        if self._last_block.headerhash != block.prev_headerhash:
            if not self._pos_branch_should_win(block):
                logger.debug('Ignoring side block #%s (loses fork choice)',
                             block.block_number)
                self._invalidate_shadow_tree()
                return False

        new_block_metadata = self._add_block_metadata(block, dev_config, batch)
        new_block_difficulty = int(uint256_to_string(new_block_metadata.cumulative_difficulty))

        if pos_mode:
            if self._last_block.headerhash != block.prev_headerhash:
                fork_state = qscstateinfo_pb2.ForkState(initiator_headerhash=block.headerhash)
                self._state.put_fork_state(fork_state, batch)
                self._state.write_batch(batch)
                return self._fork_recovery(block, fork_state)
            if not self._update_chainstate(block, batch):
                self._invalidate_shadow_tree()
                return False
            if check_stale:
                self.tx_pool.check_stale_txn(self.new_state_container,
                                             self.update_state_container,
                                             block.block_number)
            self.trigger_miner = True
        elif new_block_difficulty > last_block_difficulty:
            if self._last_block.headerhash != block.prev_headerhash:
                fork_state = qscstateinfo_pb2.ForkState(initiator_headerhash=block.headerhash)
                self._state.put_fork_state(fork_state, batch)
                self._state.write_batch(batch)
                return self._fork_recovery(block, fork_state)

            if not self._update_chainstate(block, batch):
                self._invalidate_shadow_tree()
                return False
            if check_stale:
                self.tx_pool.check_stale_txn(self.new_state_container,
                                             self.update_state_container,
                                             block.block_number)
            self.trigger_miner = True

        self._state.write_batch(batch)

        if self._last_block.headerhash == block.headerhash:
            self._archive_checkpoint_snapshot(block)

        return True

    _INTERVAL_SNAPSHOT_INDEX = 'interval_snapshots.json'

    def _archive_checkpoint_snapshot(self, block: Block):
        """Queue a state snapshot at checkpoint and interval heights.

        Configured checkpoints archive only when the block hash matches the
        pinned hash. Interval heights (every
        ``checkpoint_archive_interval_blocks``) archive unconditionally so a
        fresh fast-sync checkpoint can be published from an archived height
        later; the snapshot is still verified against the block header hash
        and state root by whoever imports it, and the checkpoint record
        published in the node defaults remains the trust anchor.

        Only the LevelDB snapshot and the block header values are taken under
        the chain lock. The export, compression, file write and pruning run in
        a background worker, so block application never waits for them.
        """
        try:
            height = int(block.block_number)
            if height == 0:
                return
            checkpoints = configured_checkpoints()
            is_checkpoint = height in checkpoints
            if is_checkpoint and checkpoints[height] != block.headerhash:
                return
            interval = int(getattr(
                config.user, 'checkpoint_archive_interval_blocks', 0) or 0)
            is_interval = interval > 0 and height % interval == 0
            if not is_checkpoint and not is_interval:
                return
            directory = os.path.join(config.user.qsc_dir, 'state_snapshots')
            frozen_block = _FrozenSnapshotBlock(
                height, bytes(block.headerhash),
                bytes(block.blockheader.state_root))
            db_snapshot = self._state._db.db.snapshot()
            job = (height, directory, dict(checkpoints), is_interval,
                   db_snapshot, frozen_block)
        except Exception as exc:
            logger.warning('Could not archive checkpoint snapshot #%s: %s',
                           block.block_number, exc)
            return
        try:
            self._submit_snapshot_archive(job)
        except Exception as exc:
            try:
                db_snapshot.close()
            except Exception:
                pass
            logger.warning('Could not queue snapshot archive for #%s: %s',
                           height, exc)

    def _submit_snapshot_archive(self, job):
        mutex = getattr(self, '_snapshot_archive_mutex', None)
        if mutex is None:
            mutex = threading.Lock()
            self._snapshot_archive_mutex = mutex
        with mutex:
            jobs = getattr(self, '_snapshot_archive_queue', None)
            if jobs is None:
                import queue
                jobs = queue.Queue(maxsize=4)
                self._snapshot_archive_queue = jobs
            worker = getattr(self, '_snapshot_archive_worker', None)
            if worker is None or not worker.is_alive():
                worker = threading.Thread(
                    target=self._snapshot_archive_loop, args=(jobs,),
                    name='qsc-snapshot-archive', daemon=True)
                self._snapshot_archive_worker = worker
                worker.start()
            try:
                jobs.put_nowait(job)
            except Exception:
                snapshot = job[4] if isinstance(job, tuple) and len(job) > 4 else None
                if snapshot is not None:
                    try:
                        snapshot.close()
                    except Exception:
                        pass
                raise

    def _snapshot_archive_loop(self, jobs):
        while True:
            job = jobs.get()
            try:
                if isinstance(job, threading.Event):
                    job.set()
                elif job is None:
                    return
                else:
                    delay = 0.1
                    for attempt in range(3):
                        try:
                            self._run_snapshot_archive_job(job)
                            break
                        except Exception as exc:
                            if attempt >= 2:
                                logger.warning('Snapshot archive job failed: %s', exc)
                            else:
                                time.sleep(delay)
                                delay = min(2.0, delay * 2)
            finally:
                if isinstance(job, tuple) and len(job) > 4:
                    try:
                        job[4].close()
                    except Exception:
                        pass
                jobs.task_done()

    def _run_snapshot_archive_job(self, job):
        (height, directory, checkpoints, is_interval,
         db_snapshot, frozen_block) = job
        from qsc.core.state_snapshot import (
            export_snapshot_from_db_snapshot_to_file, SNAPSHOT_SUFFIX)
        os.makedirs(directory, exist_ok=True)
        filename = os.path.join(directory, '%d%s' % (height, SNAPSHOT_SUFFIX))
        export_snapshot_from_db_snapshot_to_file(db_snapshot, frozen_block, filename)
        if is_interval:
            self._record_interval_snapshot(directory, height)
        self._prune_interval_snapshots(directory, checkpoints)

    def close_snapshot_archives(self, timeout=5.0):
        """Close queued archive snapshots and stop the worker."""
        mutex = getattr(self, '_snapshot_archive_mutex', None)
        if mutex is None:
            return
        with mutex:
            jobs = getattr(self, '_snapshot_archive_queue', None)
            worker = getattr(self, '_snapshot_archive_worker', None)
            if jobs is None:
                return
            while True:
                try:
                    job = jobs.get_nowait()
                except Exception:
                    break
                if isinstance(job, tuple) and len(job) > 4:
                    try:
                        job[4].close()
                    except Exception:
                        pass
                jobs.task_done()
            try:
                jobs.put(None, timeout=timeout)
            except Exception:
                pass
        if worker is not None and worker.is_alive():
            worker.join(timeout)

    def _wait_snapshot_archives(self, timeout=10.0):
        """Wait until queued snapshot archive jobs finish. Used by tests."""
        mutex = getattr(self, '_snapshot_archive_mutex', None)
        if mutex is None:
            return True
        with mutex:
            jobs = getattr(self, '_snapshot_archive_queue', None)
            worker = getattr(self, '_snapshot_archive_worker', None)
        if jobs is None or worker is None or not worker.is_alive():
            return True
        done = threading.Event()
        jobs.put(done)
        return done.wait(timeout)

    def _load_interval_snapshot_heights(self, directory):
        path = os.path.join(directory, self._INTERVAL_SNAPSHOT_INDEX)
        try:
            with open(path, 'rb') as handle:
                data = json.loads(handle.read().decode('utf-8'))
        except (OSError, ValueError):
            return []
        heights = data.get('heights') if isinstance(data, dict) else None
        if not isinstance(heights, list):
            return []
        return sorted({int(h) for h in heights
                       if isinstance(h, int) and not isinstance(h, bool)})

    def _write_interval_snapshot_heights(self, directory, heights):
        from qsc.core.misc.fileutils import atomic_write
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, self._INTERVAL_SNAPSHOT_INDEX)
        atomic_write(path, json.dumps({'heights': sorted(set(heights))}).encode('utf-8'))

    def _record_interval_snapshot(self, directory, height):
        heights = self._load_interval_snapshot_heights(directory)
        if height not in heights:
            heights.append(height)
        self._write_interval_snapshot_heights(directory, heights)

    def _prune_interval_snapshots(self, directory, checkpoints):
        """Keep a bounded number of snapshots and never prune checkpoints.

        Old unrecorded archive files are included, so archives left by an
        older version do not fill the disk. Configured checkpoint snapshots are
        never pruned. At least two interval snapshots are kept so the previous
        archive stays available until the new one is verified.
        """
        from qsc.core.state_snapshot import (
            SNAPSHOT_SUFFIX, LEGACY_ZSTD_SNAPSHOT_SUFFIX,
            LEGACY_SNAPSHOT_SUFFIX)
        keep = int(getattr(config.user, 'checkpoint_archive_keep', 2) or 0)
        if keep <= 0:
            return
        keep = max(2, keep)
        protected = {int(h) for h in checkpoints}
        recorded = self._load_interval_snapshot_heights(directory)
        suffixes = (SNAPSHOT_SUFFIX, LEGACY_ZSTD_SNAPSHOT_SUFFIX,
                    LEGACY_SNAPSHOT_SUFFIX)
        heights = set(recorded)
        try:
            names = os.listdir(directory)
        except OSError:
            names = []
        for name in names:
            for suffix in suffixes:
                if name.endswith(suffix):
                    stem = name[:-len(suffix)]
                    if stem.isdigit():
                        heights.add(int(stem))
        candidates = sorted(h for h in heights if h not in protected)
        survivors = set(candidates[-keep:])
        for height in candidates:
            if height in survivors:
                continue
            for suffix in suffixes:
                path = os.path.join(directory, '%d%s' % (height, suffix))
                for candidate in (path, path + '.pages', path + '.pages.idx'):
                    try:
                        os.remove(candidate)
                    except OSError:
                        pass
        wanted = sorted((set(recorded) & survivors) | (set(recorded) & protected))
        if wanted != recorded:
            self._write_interval_snapshot_heights(directory, wanted)
    def _remove_block_from_mainchain(self, block: Block, latest_block_number: int, batch) -> bool:
        # Reverting Dev Config to older state, if any new config
        # was activated after addition of this block number
        if config.dev.activation_block_number == block.block_number:
            older_dev_config_pb_data = self._state.get_dev_config_state(config.dev.prev_state_key)
            self._state.put_dev_config_current_state_key(config.dev.prev_state_key, batch)
            config.dev.update_from_pbdata(older_dev_config_pb_data)

        if not self.revert_state_changes(block, batch):
            logger.warning("Fork Recovery: Revert State Changes Failed")
            return False

        self.tx_pool.add_tx_from_block_to_pool(block, latest_block_number)
        self._state.update_mainchain_height(block.block_number - 1, batch)
        TransactionMetadata.rollback_tx_metadata(self._state, block, batch)
        Block.remove_blocknumber_mapping(self._state, block.block_number, batch)

        return True

    def _get_fork_point(self, block: Block):
        tmp_block = block
        hash_path = []
        while True:
            mainchain_block = Block.get_block_by_number(self._state, block.block_number)
            if mainchain_block and mainchain_block.headerhash == block.headerhash:
                break

            if block.block_number <= self.re_org_limit:
                return None, [], True

            if block.block_number == 0:
                raise Exception('[_get_fork_point] Alternate chain genesis is different, Initiator %s' % bin2hstr(tmp_block.headerhash))
            hash_path.append(block.headerhash)
            new_block = Block.get_block(self._state, block.prev_headerhash)
            if not new_block:
                raise Exception('[_get_fork_point] No Block Found %s, Initiator %s' % (bin2hstr(block.prev_headerhash), bin2hstr(tmp_block.headerhash)))
            block = new_block

        return block.headerhash, hash_path, False

    def _rollback(self, forked_header_hash: bytes, fork_state: qscstateinfo_pb2.ForkState = None):
        """
        Rollback from last block to the block just before the forked_header_hash
        :param forked_header_hash:
        :param fork_state:
        :return:
        """
        hash_path = []
        while self._last_block.headerhash != forked_header_hash:
            if self._last_block.block_number <= self.finalized_height():
                logger.warning('Refusing rollback across finalized height %s',
                               self.finalized_height())
                return hash_path, False
            block = Block.get_block(self._state, self._last_block.headerhash)
            if block is None:
                logger.warning("self.state.get_block(self.last_block.headerhash) returned None")
                return hash_path, False

            mainchain_block = Block.get_block_by_number(self._state, block.block_number)
            if mainchain_block is None:
                logger.warning("self.get_block_by_number(block.block_number) returned None")
                return hash_path, False

            if block.headerhash != mainchain_block.headerhash:
                break
            hash_path.append(self._last_block.headerhash)

            batch = self._state.batch
            if not self._remove_block_from_mainchain(self._last_block, block.block_number, batch):
                return hash_path, False

            if fork_state:
                fork_state.old_mainchain_hash_path.extend([self._last_block.headerhash])
                self._state.put_fork_state(fork_state, batch)

            self._state.write_batch(batch)

            self._last_block = Block.get_block(self._state, self._last_block.prev_headerhash)

        return hash_path, True

    def add_chain(self, hash_path: list, fork_state: qscstateinfo_pb2.ForkState) -> bool:
        """
        Add series of blocks whose headerhash mentioned into hash_path
        :param hash_path:
        :param fork_state:
        :param batch:
        :return:
        """
        with self.lock:
            self._invalidate_shadow_tree()
            start = 0
            try:
                start = hash_path.index(self._last_block.headerhash) + 1
            except ValueError:
                # Following condition can only be true if the fork recovery was interrupted last time
                if self._last_block.headerhash in fork_state.old_mainchain_hash_path:
                    return False

            for i in range(start, len(hash_path)):
                header_hash = hash_path[i]
                block = Block.get_block(self._state, header_hash)

                batch = self._state.batch

                if not self._apply_state_changes(block, batch):
                    return False

                # Re-persist the block after applying it. _apply_state_changes()
                # mutates apply-time transaction fields on the in-memory block
                # object (e.g. MultiSigVote.prev_tx_hash, which is derived from
                # VoteStats during application and is not part of the signed tx
                # data). On the canonical-tip path these mutations are already
                # captured because _try_branch_add_block() applies before it
                # calls put_block(). A side branch, however, is persisted before
                # it is applied, so without re-persisting here the stored block
                # bytes stay stale. A later reorg or restart that rolls this
                # block back loads the stale bytes and feeds an inconsistent
                # prev_tx_hash into VoteStats.revert_vote_stats(), corrupting
                # vote history. Writing the normalized block back keeps storage
                # consistent with applied state.
                Block.put_block(self._state, block, batch)

                self._update_chainstate(block, batch)

                logger.debug('Apply block #%d - [batch %d | %s]', block.block_number, i, hash_path[i])
                self._state.write_batch(batch)

            self._state.delete_fork_state()

            return True

    def _fork_recovery(self, block: Block, fork_state: qscstateinfo_pb2.ForkState) -> bool:
        """
        Switch the main chain to the branch ending at `block` when it wins.

        Finds the fork point, rolls the state back to it, and replays the new
        branch; if replay fails it restores the old chain. Fork progress is
        persisted in `fork_state` so an interrupted recovery can resume. Returns
        True on a successful switch, False if it bailed (e.g. beyond re-org limit).
        """
        logger.info("Triggered Fork Recovery")
        self._invalidate_shadow_tree()
        # This condition only becomes true, when fork recovery was interrupted
        if fork_state.fork_point_headerhash:
            logger.info("Recovering from last fork recovery interruption")
            forked_header_hash, hash_path = fork_state.fork_point_headerhash, fork_state.new_mainchain_hash_path
        else:
            forked_header_hash, hash_path, beyond_re_org_limit = self._get_fork_point(block)
            if beyond_re_org_limit:
                logger.info('[_fork_recovery] Block #%s hash %s | current height %d | beyond re-org limit',
                            block.block_number, bin2hstr(block.headerhash), self.height)
                self._state.delete_fork_state()
                self.trigger_miner = True
                return False
            fork_state.fork_point_headerhash = forked_header_hash
            fork_state.new_mainchain_hash_path.extend(hash_path)
            self._state.put_fork_state(fork_state)

        rollback_done = False
        if fork_state.old_mainchain_hash_path:
            b = Block.get_block(self._state, fork_state.old_mainchain_hash_path[-1])
            if b and b.prev_headerhash == fork_state.fork_point_headerhash:
                rollback_done = True

        success = True
        if not rollback_done:
            logger.info("Rolling back")
            old_hash_path, success = self._rollback(forked_header_hash, fork_state)
        else:
            old_hash_path = fork_state.old_mainchain_hash_path

        if not success or not self.add_chain(hash_path[-1::-1], fork_state):
            logger.warning("Fork Recovery Failed... Recovering back to old mainchain")
            # If above condition is true, then it means, the node failed to add_chain
            # Thus old chain state, must be retrieved
            self._rollback(forked_header_hash)
            restored = self.add_chain(old_hash_path[-1::-1], fork_state)  # Restores the old chain state
            if not restored and (not old_hash_path or self._last_block.headerhash in old_hash_path):
                self._state.delete_fork_state()
            return False

        logger.info("Fork Recovery Finished")

        self.trigger_miner = True
        return True

    def _add_block(self, block, check_stale=True) -> bool:
        """Enforce the block-size limit, then attempt to add the block to a branch."""
        dev_config = self.get_config_by_block_number(block.block_number)
        self.trigger_miner = False

        block_size_limit = self.get_block_size_limit(block, dev_config)
        if block_size_limit and block.size > block_size_limit:
            logger.info('Block Size greater than threshold limit %s > %s', block.size, block_size_limit)
            return False

        return self._try_branch_add_block(block, dev_config, check_stale)

    def _get_checkpoints(self) -> dict:
        """Parse the current manifest checkpoints once per manifest version."""
        raw = getattr(config.user, 'manifest_checkpoints', None)
        if raw is not self._checkpoints_raw:
            self._checkpoints_raw = raw
            self._checkpoints_cache = configured_checkpoints()
        return self._checkpoints_cache

    def bootstrap_from_checkpoint(self, block: Block, snapshot: dict, record: dict,
                                  prior_blocks: list = None, verified_root: bytes = None) -> bool:
        """Start a node from a signed checkpoint header and a verified snapshot."""
        with self.lock:
            return self._bootstrap_from_checkpoint_locked(
                block, snapshot, record, prior_blocks, verified_root=verified_root)

    def _bootstrap_from_checkpoint_locked(self, block: Block, snapshot: dict, record: dict,
                                          prior_blocks: list = None,
                                          verified_root: bytes = None) -> bool:
        from qsc.core import fast_sync
        from qsc.core.checkpoints import validate_block_body, validate_block_header
        from qsc.core.state_snapshot import (SnapshotFileImport, import_snapshot,
                                            verify_snapshot, verify_snapshot_file)
        from qsc.core.state_tree import ContentAddressedStateTree

        from qsc.core.state_snapshot import _state_is_empty
        empty_state = _state_is_empty(self._state)
        genesis_only = False
        if not empty_state:
            # A normally started fresh node has loaded the genesis block and
            # its state rows before P2P starts. That genesis-only state can be
            # replaced after the checkpoint and snapshot are authenticated.
            last = self._last_block
            if int(self._state.get_mainchain_height()) == 0 and last is not None \
                    and int(getattr(last, 'block_number', -1)) == 0:
                genesis_only = True
            else:
                raise ValueError('checkpoint bootstrap needs an empty or genesis-only state DB')

        if bytes(block.headerhash) != bytes(record['hash']):
            raise ValueError('checkpoint block hash mismatch')
        validate_block_header(block, expected_hash=record['hash'],
                              expected_height=block.block_number)
        validate_block_body(block)
        prior = list(prior_blocks or [])
        fast_sync.validate_prior_chain(block, prior)
        expected_supply = record.get('total_coin_supply')
        if expected_supply is None:
            raise ValueError('checkpoint has no authenticated total supply')
        snapshot_file = isinstance(snapshot, (str, bytes, os.PathLike))
        if snapshot_file:
            if verified_root is not None:
                root = bytes(verified_root)
            else:
                root = verify_snapshot_file(
                    snapshot,
                    expected_state_root=bytes(block.blockheader.state_root),
                    expected_header_hash=bytes(block.headerhash),
                    expected_block_number=int(block.block_number),
                    expected_total_coin_supply=expected_supply)
        else:
            root = verify_snapshot(
                snapshot,
                expected_state_root=bytes(block.blockheader.state_root),
                expected_header_hash=bytes(block.headerhash),
                expected_block_number=int(block.block_number),
                expected_total_coin_supply=expected_supply)

        prior_sorted = sorted(prior, key=lambda item: int(item.block_number))
        if getattr(config.user, 'pos_enabled', False):
            difficulty = string_to_uint256(str(config.user.genesis_difficulty))
            diff_value = int(uint256_to_string(difficulty))
            cumulative = string_to_uint256(str(diff_value * (block.block_number + 1)))
            metadata = BlockMetadata.create(block_difficulty=difficulty,
                                            cumulative_difficulty=cumulative)
        else:
            if record.get('block_difficulty') is None or record.get('cumulative_difficulty') is None:
                raise ValueError('checkpoint is missing fast-sync difficulty metadata')
            difficulty = bytes(record['block_difficulty'])
            cumulative = bytes(record['cumulative_difficulty'])
            metadata = BlockMetadata.create(block_difficulty=difficulty,
                                            cumulative_difficulty=cumulative)
        # Build metadata for every prior block too, so header inventory and
        # metadata lookups work across the checkpoint boundary after fast sync.
        diff_value = int(uint256_to_string(difficulty))
        checkpoint_cumulative = int(uint256_to_string(cumulative))
        prior_metadata = {}
        parent_hashes = []
        for prior_block in prior_sorted:
            number = int(prior_block.block_number)
            if getattr(config.user, 'pos_enabled', False):
                prior_cumulative = diff_value * (number + 1)
            else:
                prior_cumulative = max(0, checkpoint_cumulative
                                       - diff_value * (int(block.block_number) - number))
            prior_meta = BlockMetadata.create(
                block_difficulty=difficulty,
                cumulative_difficulty=string_to_uint256(str(prior_cumulative)))
            prior_meta.update_last_headerhashes(parent_hashes,
                                                bytes(prior_block.prev_headerhash))
            parent_hashes = list(prior_meta.last_N_headerhashes)
            prior_metadata[number] = prior_meta
        for index, prior_block in enumerate(prior_sorted):
            prior_meta = prior_metadata[int(prior_block.block_number)]
            if index + 1 < len(prior_sorted):
                prior_meta.add_child_headerhash(bytes(prior_sorted[index + 1].headerhash))
            else:
                prior_meta.add_child_headerhash(bytes(block.headerhash))
        if prior_sorted:
            metadata.update_last_headerhashes(
                prior_metadata[int(prior_sorted[-1].block_number)].last_N_headerhashes,
                bytes(block.prev_headerhash))
        elif record.get('last_headers'):
            metadata.pbdata.last_N_headerhashes.extend(record['last_headers'])

        # Validate every block, header and metadata field before mutating the
        # database. The dictionary import shares one batch with the block and
        # metadata rows. The streaming file import commits account chunks, so
        # it keeps a rollback log and is undone if the final write fails.
        snapshot_operation = None
        if snapshot_file:
            snapshot_operation = SnapshotFileImport(
                self._state, snapshot, replace=genesis_only,
                expected_state_root=bytes(block.blockheader.state_root),
                expected_header_hash=bytes(block.headerhash),
                expected_block_number=int(block.block_number),
                expected_total_coin_supply=expected_supply,
                verified_root=root)
            root = snapshot_operation.root
            batch = self._state.batch
        else:
            batch = self._state.batch
            root = import_snapshot(
                self._state, snapshot, batch=batch, replace=genesis_only,
                expected_state_root=bytes(block.blockheader.state_root),
                expected_header_hash=bytes(block.headerhash),
                expected_block_number=int(block.block_number),
                expected_total_coin_supply=expected_supply)
        try:
            for prior_block in prior_sorted:
                Block.put_block(self._state, prior_block, batch)
                mapping = qsc_pb2.BlockNumberMapping(headerhash=prior_block.headerhash,
                                                     prev_headerhash=prior_block.prev_headerhash)
                Block.put_block_number_mapping(self._state, prior_block.block_number, mapping, batch)
                BlockMetadata.put_block_metadata(
                    self._state, prior_block.headerhash,
                    prior_metadata[int(prior_block.block_number)], batch)
            Block.put_block(self._state, block, batch)
            mapping = qsc_pb2.BlockNumberMapping(headerhash=block.headerhash,
                                                 prev_headerhash=block.prev_headerhash)
            Block.put_block_number_mapping(self._state, block.block_number, mapping, batch)
            BlockMetadata.put_block_metadata(self._state, block.headerhash, metadata, batch)
            self._state.update_mainchain_height(block.block_number, batch)
            self._state.update_re_org_limit(block.block_number, batch)
            self._state._db.put_raw(b'state_root', root, batch)
            self._state.write_batch(batch)
        except BaseException:
            if snapshot_operation is not None:
                try:
                    snapshot_operation.rollback()
                except Exception:
                    pass
            raise
        if snapshot_operation is not None:
            snapshot_operation.commit()

        self._last_block = block
        self.current_difficulty = string_to_uint256(uint256_to_string(bytes(metadata.block_difficulty)))
        self._state_tree = ContentAddressedStateTree(self._state._db, root=root)
        self._state_tree.check_root(root)
        return True

    def prune_block_bodies(self, keep_blocks: int = 1000):
        """Replace old full blocks with header-only records.

        The last ``keep_blocks`` blocks, genesis and checkpoints remain fully
        available. Older transaction bodies and their metadata are removed;
        this is an explicit pruned-node maintenance operation and the node can
        no longer serve those historical transactions to peers.
        """
        with self.lock:
            keep_blocks = int(keep_blocks)
            if keep_blocks < config.dev.reorg_limit:
                raise ValueError('keep below reorg limit %d' % config.dev.reorg_limit)
            tip = self._last_block.block_number
            cutoff = tip - keep_blocks
            if cutoff <= 1:
                return 0, 0
            batch = self._state.batch
            blocks = 0
            txs = 0
            for number in range(1, cutoff + 1):
                block = self.get_block_by_number(number)
                if block is None or not block.transactions:
                    continue
                for protobuf_txn in block.transactions:
                    txn = Transaction.from_pbdata(protobuf_txn)
                    if TransactionMetadata.remove_tx_metadata(self._state, txn, batch):
                        txs += 1
                block.pbdata.ClearField('transactions')
                Block.put_block(self._state, block, batch)
                blocks += 1
            self._state.write_batch(batch)
            self._state.compact()
            return blocks, txs

    def prune_block_certificates(self, keep_blocks: int = None, batch=None) -> int:
        """Drop finality certificates from blocks outside the retention window.

        From ``pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT`` a header commits only
        the certificate digest, so clearing the certificate bytes leaves the
        header hash, the proposer signature and the rest of the block intact.
        Those heights keep their headers and transactions; only the quorum
        signatures that proved the parent final are gone.

        With no explicit window the cutoff is the lowest signed checkpoint: by
        then the checkpoint hash has already fixed those blocks, verification no
        longer consults their certificates
        (``certificate_verification_floor``) and a peer below the checkpoint
        accepts them without one. That makes pruning a consequence of shipping a
        checkpoint rather than a local guess at a safe window, so it keeps
        nothing a syncing node still needs. ``certificate_retention_blocks``
        overrides it for a node that wants a larger window regardless.

        Genesis, the reorg window, the finalized height and every configured
        checkpoint stay untouched.
        """
        from qsc.core import pos
        with self.lock:
            tip = self._last_block.block_number
            keep = int(keep_blocks if keep_blocks is not None
                       else getattr(config.user, 'certificate_retention_blocks', 0) or 0)
            if keep > 0:
                if keep < config.dev.reorg_limit:
                    raise ValueError('keep below reorg limit %d' % config.dev.reorg_limit)
                cutoff = tip - keep
            else:
                floor = certificate_verification_floor(self._get_checkpoints())
                if floor is None:
                    return 0
                cutoff = min(int(floor) - 1, tip - config.dev.reorg_limit)
            if cutoff <= 1:
                return 0
            protected = {0, int(self._last_block.block_number)}
            if self._finality_height:
                protected.add(int(self._finality_height))
            try:
                protected.update(int(height) for height in configured_checkpoints())
            except CheckpointError:
                pass
            batch = batch if batch is not None else self._state.batch
            pruned = 0
            # Scan only what this process has not already been over. A restart
            # rescans from the bottom once, which is idempotent; the blocks
            # skipped are far below the reorg window, so none can come back.
            start = max(1, int(self._certificates_pruned_to) + 1)
            for number in range(start, cutoff + 1):
                if number in protected:
                    continue
                if number < pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT:
                    # Certificates before activation are header data committed by
                    # the header hash: there is nothing to drop without rewriting
                    # the block, and the rule says a header must not carry the
                    # certificate once it activates.
                    continue
                block = self.get_block_by_number(number)
                if block is None or not getattr(block.pbdata, 'pos_certificate', b''):
                    continue
                block.pbdata.ClearField('pos_certificate')
                Block.put_block(self._state, block, batch)
                pruned += 1
            self._certificates_pruned_to = max(int(self._certificates_pruned_to), cutoff)
            self._state.write_batch(batch)
            return pruned

    def prune_state_history(self, keep_blocks: int = None, batch=None) -> int:
        """Drop content-addressed state nodes outside the retention window."""
        with self.lock:
            return self._prune_state_history_locked(keep_blocks, batch)

    def _prune_state_history_locked(self, keep_blocks: int = None, batch=None) -> int:
        if self._state_tree is None:
            return 0
        keep = keep_blocks or getattr(config.user, 'state_root_retention_blocks', 1000)
        with self._shadow_lock:
            if self._shadow_building or self._shadow_pending is not None:
                return 0
            shadow_root = (bytes(self._shadow_tree.root)
                           if self._shadow_tree is not None else None)
        roots = set()
        if shadow_root:
            roots.add(shadow_root)
        genesis_block = self.get_block_by_number(0)
        if genesis_block is not None:
            roots.add(bytes(genesis_block.blockheader.state_root))
        roots.add(bytes(self._last_block.blockheader.state_root))
        start = max(0, self._last_block.block_number - keep + 1)
        for number in range(start, self._last_block.block_number + 1):
            block = self.get_block_by_number(number)
            if block is not None:
                roots.add(bytes(block.blockheader.state_root))
        try:
            for height in configured_checkpoints():
                block = self.get_block_by_number(height)
                if block is not None:
                    roots.add(bytes(block.blockheader.state_root))
        except CheckpointError:
            pass
        if self._finality_height:
            block = self.get_block_by_number(self._finality_height)
            if block is not None:
                roots.add(bytes(block.blockheader.state_root))
        deleted = self._state_tree.prune(roots, batch)
        if batch is not None:
            self._state.write_batch(batch)
        return deleted

    def finalized_height(self) -> int:
        """Highest signed checkpoint or quorum-attested height on the mainchain."""
        try:
            checkpoints = configured_checkpoints()
        except CheckpointError:
            checkpoints = {}
        finalized = 0
        for height, expected in sorted(checkpoints.items()):
            block = self.get_block_by_number(height)
            if block is not None and bytes(block.headerhash) == expected:
                finalized = height
        if self._finality_height > finalized:
            block = self.get_block_by_number(self._finality_height)
            if block is not None and (
                    self._finality_hash is None or
                    bytes(block.headerhash) == self._finality_hash):
                finalized = self._finality_height
        return finalized

    def is_finalized(self, height: int) -> bool:
        return height <= self.finalized_height()

    def set_finalized(self, height: int, headerhash: bytes) -> bool:
        """Record a quorum-attested mainchain block and persist the certificate."""
        with self.lock:
            height = int(height)
            headerhash = bytes(headerhash)
            if height <= self._finality_height:
                if height == self._finality_height and self._finality_hash != headerhash:
                    logger.error('Conflicting finality certificate at #%d', height)
                    return False
                return height == self._finality_height
            block = self.get_block_by_number(height)
            if block is None or bytes(block.headerhash) != headerhash:
                side = self.get_block(headerhash)
                if side is not None and int(side.block_number) == height:
                    logger.warning('Switching mainchain to finalized sibling #%d %s',
                                   height, bin2hstr(headerhash))
                    fork_state = qscstateinfo_pb2.ForkState(
                        initiator_headerhash=headerhash)
                    self._state.put_fork_state(fork_state)
                    if self._fork_recovery(side, fork_state):
                        block = self.get_block_by_number(height)
                if block is None or bytes(block.headerhash) != headerhash:
                    logger.warning('Refusing to finalize unknown/fork block #%d', height)
                    return False
            self._finality_height = height
            self._finality_hash = headerhash
            self._persist_finality()
            return True

    def _persist_finality(self):
        try:
            from qsc.core.misc.fileutils import atomic_write
            os.makedirs(config.user.qsc_dir, exist_ok=True)
            path = os.path.join(config.user.qsc_dir, 'finality.json')
            payload = {'height': self._finality_height,
                       'hash': self._finality_hash.hex() if self._finality_hash else ''}
            if self._equivocated_keys:
                payload['equivocated'] = sorted(self._equivocated_keys)
            if self._slash_evidence:
                payload['slash_evidence'] = list(self._slash_evidence)
            if self._last_vote_height > 0 and self._last_vote_hash is not None:
                payload['last_vote_height'] = int(self._last_vote_height)
                payload['last_vote_hash'] = bytes(self._last_vote_hash).hex()
                payload['last_vote_round'] = int(self._last_vote_round)
            atomic_write(path, json.dumps(payload, sort_keys=True).encode('utf-8'))
        except OSError as exc:
            logger.warning('Could not persist finality state: %s', exc)

    def record_equivocation(self, key_id: str):
        with self.lock:
            if key_id not in self._equivocated_keys:
                self._equivocated_keys.add(key_id)
                self._persist_finality()

    def get_equivocated_keys(self):
        return set(self._equivocated_keys)

    def clear_equivocation(self, key_id: str):
        """Forget a local equivocation record after the chain reinstates a key."""
        key_id = str(key_id)
        with self.lock:
            changed = False
            if key_id in self._equivocated_keys:
                self._equivocated_keys.discard(key_id)
                changed = True
            kept = [entry for entry in self._slash_evidence
                    if str(entry.get('key_id', '')) != key_id]
            if len(kept) != len(self._slash_evidence):
                self._slash_evidence = kept
                changed = True
            if changed:
                self._persist_finality()

    def record_last_vote(self, height: int, headerhash: bytes, round_number: int = 0):
        """Persist the highest (height, block) this node has signed a vote for."""
        height = int(height)
        headerhash = bytes(headerhash)
        expected_len = 64 if height >= int(pos.KECCAK512_ACTIVATION_HEIGHT) else 32
        if len(headerhash) != expected_len:
            return
        with self.lock:
            if height < self._last_vote_height:
                return
            if height == self._last_vote_height:
                if self._last_vote_hash is None:
                    self._last_vote_hash = headerhash
                    self._last_vote_round = int(round_number)
                elif bytes(self._last_vote_hash) == headerhash:
                    return
                else:
                    return
            else:
                self._last_vote_height = height
                self._last_vote_hash = headerhash
                self._last_vote_round = int(round_number)
            self._persist_finality()

    def get_last_vote(self):
        if self._last_vote_height > 0 and self._last_vote_hash is not None:
            return (int(self._last_vote_height), bytes(self._last_vote_hash))
        return None

    def get_last_vote_round(self):
        return int(self._last_vote_round)

    def record_slash_evidence(self, first_vote, second_vote):
        with self.lock:
            if first_vote.key_id != second_vote.key_id:
                return
            record = {
                'key_id': first_vote.key_id,
                'algorithm': first_vote.algorithm,
                'height': int(first_vote.height),
                'hash_a': bytes(first_vote.headerhash).hex(),
                'signature_a': bytes(first_vote.signature).hex(),
                'hash_b': bytes(second_vote.headerhash).hex(),
                'signature_b': bytes(second_vote.signature).hex(),
            }
            if record in self._slash_evidence:
                return
            self._slash_evidence.append(record)
            while len(self._slash_evidence) > 100:
                self._slash_evidence.pop(0)
            self._persist_finality()

    def get_slash_evidence(self):
        return list(self._slash_evidence)

    def _load_finality(self):
        path = os.path.join(config.user.qsc_dir, 'finality.json')
        try:
            with open(path) as finality_file:
                data = json.load(finality_file)
            self._equivocated_keys = {str(key) for key in data.get('equivocated', [])}
            evidence = data.get('slash_evidence', [])
            self._slash_evidence = [entry for entry in evidence
                                    if isinstance(entry, dict)][:100]
            last_height = int(data.get('last_vote_height', 0) or 0)
            last_hash_hex = str(data.get('last_vote_hash', '') or '')
            if last_height > 0 and last_hash_hex:
                last_hash = bytes.fromhex(last_hash_hex)
                expected_len = (64 if last_height >= int(pos.KECCAK512_ACTIVATION_HEIGHT)
                                else 32)
                if len(last_hash) == expected_len:
                    self._last_vote_height = last_height
                    self._last_vote_hash = last_hash
                    self._last_vote_round = int(data.get('last_vote_round', 0) or 0)
            height = int(data.get('height', 0))
            hash_hex = data.get('hash', '')
            headerhash = bytes.fromhex(hash_hex) if hash_hex else None
        except (OSError, ValueError, TypeError, KeyError):
            return
        if height <= 0 or headerhash is None:
            return
        block = self.get_block_by_number(height)
        if block is None or bytes(block.headerhash) != headerhash:
            logger.warning('Ignoring finality certificate that does not match the mainchain')
            return
        self._finality_height = height
        self._finality_hash = headerhash

    def verify_checkpoints(self) -> bool:
        """Check the current mainchain against every signed checkpoint we have."""
        try:
            checkpoints = self._get_checkpoints()
        except CheckpointError as exc:
            logger.error('Invalid signed checkpoints: %s', exc)
            return False
        for height in sorted(checkpoints):
            block = self.get_block_by_number(height)
            if block is None:
                continue
            if bytes(block.headerhash) != checkpoints[height]:
                logger.error('Mainchain block #%d %s conflicts with the signed checkpoint %s',
                             height, bin2hstr(block.headerhash), bin2hstr(checkpoints[height]))
                return False
        return True

    def add_block(self, block: Block, check_stale=True, check_admission=True,
                  prevalidated=False) -> bool:
        """
        Add a block to the chain (thread-safe entry point).

        Skips blocks below the re-org limit or already known, runs the header
        admission checks (see ``Block.validate_admission``) and delegates to
        _add_block. Returns True only if the block was added.

        ``check_admission=False`` exists for unit tests that build a header
        without a proposer signature; production callers leave it on.

        ``prevalidated=True`` is only for a caller that has just run the
        full ``Block.validate`` on this block against the current tip
        (the P2P sync path). It skips repeating the admission and
        economics passes -- proposer/certificate signature verification
        and the merkle/coinbase rebuild -- a second time. It is honoured
        only while the block still extends the tip under the lock;
        otherwise the full checks run. Checkpoint, finalized-height and
        duplicate checks always run, and ``_add_block`` still re-checks
        economics while applying state.
        """
        with self.lock:
            try:
                checkpoints = self._get_checkpoints()
                verify_block(block, checkpoints)
            except CheckpointError as exc:
                logger.error('Rejecting block #%s: %s', block.block_number, exc)
                return False

            finalized = self.finalized_height()
            if block.block_number <= finalized:
                existing = self.get_block_by_number(block.block_number)
                if existing is None or existing.headerhash != block.headerhash:
                    logger.error('Rejecting block #%s below finalized height %s',
                                 block.block_number, finalized)
                    return False

            if block.block_number <= self.re_org_limit:
                logger.debug('Skipping block #%s as beyond re-org limit', block.block_number)
                return False

            if self.get_block_is_duplicate(block):
                logger.warning("Duplicate Block found #%s", block.block_number)
                return False

            # Defence in depth: the header-level consensus checks run here too,
            # so a new caller (fast sync, an RPC path, tooling) cannot reach
            # _add_block with unchecked bytes. Transaction and coinbase
            # economics are re-checked in _apply_state_changes. This pass is
            # cheap: it does not rebuild the state or verify every transaction.
            extends_tip = (self._last_block is not None
                           and bytes(block.prev_headerhash)
                           == bytes(self._last_block.headerhash))
            try:
                if check_admission and not (prevalidated and extends_tip) \
                        and not block.validate_admission(self, OrderedDict()):
                    logger.warning('Rejecting block #%s: failed admission checks',
                                   block.block_number)
                    return False
                if check_admission and not (prevalidated and extends_tip) \
                        and not block.validate_economics(self):
                    logger.warning('Rejecting block #%s: failed header/coinbase economics',
                                   block.block_number)
                    return False
            except Exception as exc:
                logger.warning('Rejecting block #%s: admission checks raised %s',
                               block.block_number, exc)
                return False

            try:
                block_flag = self._add_block(block, check_stale=check_stale)
            except Exception as exc:
                logger.error('Exception while adding block #%s: %s',
                             block.block_number, exc)
                logger.exception(exc)
                self._invalidate_shadow_tree()
                block_flag = False
            if not block_flag:
                logger.warning("[ChainManager] Failed to Add Block #%s", block.block_number)
                return False

            logger.info('Added Block #%s %s', block.block_number, bin2hstr(block.headerhash))
            self._maybe_prepare_shadow_tree()
            interval = int(getattr(config.user, 'state_prune_interval_blocks', 0) or 0)
            if interval > 0 and block.block_number % interval == 0:
                try:
                    deleted = self._prune_state_history_locked()
                    if deleted:
                        logger.info('Pruned %d stale state-tree entries at #%s',
                                    deleted, block.block_number)
                except Exception as exc:
                    logger.warning('Periodic state-history pruning failed: %s', exc)
            # Certificates below the lowest signed checkpoint are dead weight:
            # no node checks them any more, so they go as soon as a checkpoint
            # covers them. An explicit retention window also turns this on.
            if interval > 0 and block.block_number % interval == 0 \
                    and (int(getattr(config.user, 'certificate_retention_blocks', 0) or 0) > 0
                         or certificate_verification_floor(self._get_checkpoints()) is not None):
                try:
                    pruned = self.prune_block_certificates()
                    if pruned:
                        logger.info('Pruned %d block certificates at #%s',
                                    pruned, block.block_number)
                except Exception as exc:
                    logger.warning('Certificate pruning failed: %s', exc)
            return True

    def _add_block_metadata(self,
                            block: Block,
                            dev_config: DevConfig,
                            batch):
        block_metadata = BlockMetadata.get_block_metadata(self._state, block.headerhash)
        if not block_metadata:
            block_metadata = BlockMetadata.create()

        parent_metadata = BlockMetadata.get_block_metadata(self._state, block.prev_headerhash)

        parent_block_difficulty = parent_metadata.block_difficulty
        parent_cumulative_difficulty = parent_metadata.cumulative_difficulty

        block_metadata.update_last_headerhashes(parent_metadata.last_N_headerhashes, block.prev_headerhash)

        # PoS has no mining; keep a fixed difficulty so cumulative difficulty
        # is just a deterministic counter rather than PoW difficulty.
        block_difficulty = parent_block_difficulty

        block_cumulative_difficulty = string_to_uint256(str(
            int(uint256_to_string(block_difficulty)) + int(uint256_to_string(parent_cumulative_difficulty))))

        block_metadata.set_block_difficulty(block_difficulty)
        block_metadata.set_cumulative_difficulty(block_cumulative_difficulty)

        parent_metadata.add_child_headerhash(block.headerhash)
        BlockMetadata.put_block_metadata(self._state, block.prev_headerhash, parent_metadata, batch)
        BlockMetadata.put_block_metadata(self._state, block.headerhash, block_metadata, batch)

        return block_metadata

    def _update_block_number_mapping(self, block, batch):
        block_number_mapping = qsc_pb2.BlockNumberMapping(headerhash=block.headerhash,
                                                          prev_headerhash=block.prev_headerhash)
        Block.put_block_number_mapping(self._state, block.block_number, block_number_mapping, batch)

    @staticmethod
    def set_affected_address(block: Block) -> set:
        addresses_set = set()
        for proto_tx in block.transactions:
            tx = Transaction.from_pbdata(proto_tx)
            tx.set_affected_address(addresses_set)

        for genesis_balance in GenesisBlock().genesis_balance:
            bytes_addr = genesis_balance.address
            if bytes_addr not in addresses_set:
                addresses_set.add(bytes_addr)

        return addresses_set

    def new_state_container(self,
                            address_set: set,
                            block_number: int,
                            write_access: bool,
                            batch,
                            parent_headerhash: bytes = b'') -> Optional[StateContainer]:
        tokens = Indexer(b'token', self._state._db)
        slaves = Indexer(b'slave', self._state._db)
        lattice_pk = Indexer(b'lattice_pk', self._state._db)
        multi_sig_spend_txs = dict()
        votes_stats = dict()

        dev_config = self.get_config_by_block_number(block_number)

        addresses_state, success = self.get_state_mainchain(address_set)
        if not success:
            logger.warning("Failed to get state mainchain for coinbase_tx")
            return None

        container = StateContainer(addresses_state,
                                   tokens,
                                   slaves,
                                   lattice_pk,
                                   multi_sig_spend_txs,
                                   votes_stats,
                                   block_number,
                                   self._state.total_coin_supply,
                                   dev_config,
                                   write_access,
                                   self._state._db,
                                   batch)
        # Approval weight is read at the parent's committed root, never from the
        # live DB, so a fork is judged against its own parent (design §4.3).
        if parent_headerhash:
            parent_hash = bytes(parent_headerhash)
        else:
            parent = self._last_block
            parent_hash = bytes(parent.headerhash) if parent is not None else None
        container.chain_manager = self
        if parent_hash is not None and self._state_tree is not None:
            container.stake_lookup = (
                lambda address, _hash=parent_hash: self.get_staked_balance_at_hash(_hash, address))
        # Liveness accounting is defined over a specific chain: the window ends
        # at the block this one extends. Callers applying a block pass its
        # prev_headerhash, so a penalty in a side-branch block is judged against
        # that branch instead of whatever is canonical right now.
        container.parent_headerhash = bytes(parent_headerhash or b'')
        if container.parent_headerhash:
            container.liveness_lookup = (
                lambda address: pos.missed_proposals(
                    self, bytes(address), pos.LIVENESS_WINDOW_BLOCKS,
                    container.parent_headerhash))
        # Governance approval weight reads the same parent state as consensus
        # weights: the committed delegation book at the parent root when one
        # is named, otherwise the container's book.
        policy_book = container.delegation_book
        if parent_hash is not None and self._state_tree is not None:
            try:
                policy_book = self.get_delegation_book_at_hash(parent_hash)
            except Exception:
                policy_book = container.delegation_book
        try:
            delegated_in = delegation.delegated_totals(policy_book)
            delegated_out = delegation.delegated_out_totals(policy_book)
        except Exception:
            delegated_in = {}
            delegated_out = {}
        container.delegated_lookup = (
            lambda address: int(delegated_in.get(bytes(address), 0) or 0))
        container.delegated_out_lookup = (
            lambda address: int(delegated_out.get(bytes(address), 0) or 0))
        return container

    def update_state_container(self,
                               tx: Transaction,
                               state_container: StateContainer) -> bool:
        address_set = set()
        tx.set_affected_address(address_set)
        tokens = Indexer(b'token', self._state._db)
        slaves = Indexer(b'slave', self._state._db)
        lattice_pk = Indexer(b'lattice_pk', self._state._db)
        multi_sig_spend_txs = dict()
        votes_stats = dict()

        if not isinstance(tx, CoinBase):
            slave_addr = Transaction.get_slave(tx)
            if slave_addr is not None:
                key = (tx.addr_from, tx.PK)
                if key not in state_container.slaves.data:
                    slaves.load(key, qsc_pb2.SlaveMetadata())

        if isinstance(tx, TransferTokenTransaction):
            key = (tx.addr_from, tx.token_txhash)
            if key not in state_container.tokens.data:
                tokens.load(key, qsc_pb2.TokenBalance())

            for address in tx.addrs_to:
                key = (address, tx.token_txhash)
                if key in state_container.tokens.data:
                    continue
                tokens.load(key, qsc_pb2.TokenBalance())
        elif isinstance(tx, SlaveTransaction):
            for slave_pk in tx.slave_pks:
                key = (tx.addr_from, slave_pk)
                if key not in state_container.slaves.data:
                    slaves.load(key, qsc_pb2.SlaveMetadata())
        elif isinstance(tx, LatticeTransaction):
            key = (tx.addr_from, tx.pk1, tx.pk2, tx.pk3)
            if key not in state_container.lattice_pk.data:
                lattice_pk.load(key, qsc_pb2.LatticePKMetadata())
        # elif isinstance(tx, TokenTransaction):
        #     for initial_balance in tx.initial_balances:
        #         if (initial_balance.address, tx.txhash) not in tokens:
        #             tokens[(initial_balance.address, tx.txhash)] = 0
        elif isinstance(tx, MultiSigVote):
            if tx.shared_key not in state_container.multi_sig_spend_txs:
                tx_meta_data = TransactionMetadata.get_tx_metadata(self._state, tx.shared_key)
                if tx_meta_data is None:
                    logger.warning("[MultiSigVote] TransactionMetaData not found for the shared_key %s", tx.shared_key)
                    return False

                multi_sig_spend_tx = tx_meta_data[0]
                multi_sig_spend_txs[tx.shared_key] = multi_sig_spend_tx

                if tx.shared_key not in state_container.votes_stats:
                    votes_stats[tx.shared_key] = VoteStats.get_state(self._state,
                                                                     tx.shared_key)

                # Adding address whose address state will be affected on the execution of multi_sig txn.
                if multi_sig_spend_tx.multi_sig_address not in state_container.addresses_state:
                    address_set.add(multi_sig_spend_tx.multi_sig_address)
                for address in multi_sig_spend_tx.addrs_to:
                    if address not in state_container.addresses_state:
                        address_set.add(address)

        addresses_state, success = self.get_state_mainchain(address_set,
                                                            ignore_addresses_set=state_container.addresses_state.keys())
        if not success:
            logger.warning("get_state_mainchain failed")
            return False

        return state_container.update(addresses_state,
                                      tokens,
                                      slaves,
                                      lattice_pk,
                                      multi_sig_spend_txs,
                                      votes_stats)

    def _apply_state_changes(self, block, batch) -> bool:
        """
        Validate and apply every transaction in `block` to the state, updating
        balances and paginated indexes. Rejects a second coinbase (except the
        historical block 2078158). Returns False if any transaction is invalid.
        """
        state_container = self.new_state_container(set(),
                                                   block.block_number,
                                                   True,
                                                   batch,
                                                   parent_headerhash=block.prev_headerhash)
        if state_container is None:
            return False

        if self.validate_state_root and block.block_number > 0:
            expected_base_fee = self.next_base_fee(self._last_block)
            if int(block.blockheader.base_fee) != expected_base_fee:
                logger.warning('Invalid base fee for block #%s: expected %s got %s',
                               block.block_number, expected_base_fee,
                               block.blockheader.base_fee)
                return False

        # Processing Rest of the Transaction
        free_txs = 0
        for index, proto_tx in enumerate(block.transactions):
            if index > 0 and not allows_duplicate_coinbase(block.block_number):
                if proto_tx.WhichOneof('transactionType') == 'coinbase':
                    logger.warning("Multiple coinbase transaction found")
                    return False

            try:
                tx = Transaction.from_pbdata(proto_tx)
                if not self.update_state_container(tx, state_container):
                    return False

                if not tx.validate_all(state_container):
                    return False
                if not self.transaction_meets_base_fee(block, tx):
                    logger.warning('Base fee not met for tx %s: fee %s size %s base_fee %s',
                                   bin2hstr(tx.txhash), tx.fee, tx.size,
                                   block.blockheader.base_fee)
                    return False

                if index > 0 and not self.transaction_pays_base_fee(block, tx):
                    # Zero-fee block space is capped: a proposer must not be able
                    # to fill a block with free transactions and crowd out the
                    # ones that pay. Coinbase is never charged.
                    free_txs += 1
                    if free_txs > self.free_tx_budget(block.block_number):
                        logger.warning('Block #%s carries more than %d zero-fee '
                                       'transactions', block.block_number,
                                       self.free_tx_budget(block.block_number))
                        return False

                if not tx.apply(self._state, state_container):
                    logger.warning('Transaction %s failed to apply', bin2hstr(tx.txhash))
                    return False
            except Exception as exc:
                # A malformed transaction must never escape as an exception:
                # the caller aborts the block and the state is discarded.
                logger.error('Transaction %s raised while applying block #%s: %s',
                             bin2hstr(getattr(proto_tx, 'transaction_hash', b'')),
                             block.block_number, exc)
                logger.exception(exc)
                return False

        # Timelock claims and refunds sweep the whole escrow balance. Keep the
        # exact swept amount for this block so a fresh revert container can
        # restore same-block escrow credits as well as the parent balance.
        settled_amounts = getattr(state_container, 'timelock_settled_amounts', None)
        if isinstance(settled_amounts, dict):
            for txhash, amount in settled_amounts.items():
                if isinstance(txhash, (bytes, bytearray)) and int(amount) >= 0:
                    timelock.put_settled_amount(self._state, batch, bytes(txhash), amount)

        # Slashing burns stake and the coinbase mints the block reward. Both
        # change the supply, so accumulate them on the container and write the
        # counter once: a per-transaction read-modify-write would not see the
        # pending writes of earlier transactions in the same batch.
        coinbase_tx_obj = Transaction.from_pbdata(block.transactions[0])
        fee_reward = sum(Transaction.from_pbdata(tx).fee for tx in block.transactions[1:])
        state_container.total_supply_delta = (
            int(getattr(state_container, 'total_supply_delta', 0))
            + int(coinbase_tx_obj.amount) - int(fee_reward))
        supply_delta = int(getattr(state_container, 'total_supply_delta', 0))
        if supply_delta:
            supply = int(self._state.total_coin_supply) + supply_delta
            if supply < 0:
                # A negative supply is an accounting bug or a transaction that
                # minted value it never held. Clamping it to zero hides the
                # error and commits a counter nobody can reconcile, so fail the
                # block. Gated: nodes on the old rule must still agree on
                # pre-activation history.
                if block.block_number >= pos.HARDENING_ACTIVATION_HEIGHT:
                    logger.error('Supply would go negative at block #%s (%s)',
                                 block.block_number, supply)
                    return False
                logger.warning('Clamping negative supply at block #%s (%s)',
                               block.block_number, supply)
                supply = 0
            self._state._db.put_raw(b'total_coin_supply', supply.to_bytes(8, 'big'), batch)

        # This should be done before put_addresses_state & paginated_tx_hash
        # as it make changes on the balance and add more txn hash that needed
        # to be added
        VoteStats.put_all(self._state, state_container)

        # Attester liveness changes the registry leaf, so it runs before the
        # registry is committed. Every node derives the same counters from the
        # block and its certificate, so the same key is evicted at the same
        # height everywhere.
        self.count_attester_liveness(block, state_container)

        block_height = int(block.block_number)
        self._ensure_state_tree_for_height(block_height, state_container, batch)
        self._state_tree.set_batch(batch)
        self._state_tree.begin()
        overlay_index = (build_overlay_index(state_container)
                         if state_container.addresses_state else None)
        entries = self._block_tree_entries(state_container, overlay_index)
        for key, value in self._entries_to_tree_updates(entries, block_height):
            self._state_tree.update(key, value)
        computed_root = self._state_tree.root
        if self.validate_state_root and bytes(block.blockheader.state_root) != computed_root:
            self._state_tree.rollback()
            logger.warning('State root mismatch for block #%s: expected %s got %s',
                           block.block_number, bin2hstr(block.blockheader.state_root),
                           bin2hstr(computed_root))
            return False
        self._state_tree.commit()
        self._mirror_block_updates_to_shadow(block_height, entries, batch,
                                            block_hash=bytes(block.headerhash),
                                            parent_hash=bytes(block.prev_headerhash))
        self._state._db.put_raw(b'state_root', computed_root, batch)
        self._state.put_validator_registry(state_container.validator_registry, batch)
        self._state.put_delegation_book(state_container.delegation_book, batch)
        added, removed = self._timelock_change_ids(state_container)
        self._state.put_timelock_set(state_container.timelock_set, batch,
                                     changed_ids=added, removed_ids=removed)
        self._state.put_policy(state_container.policy_record, batch)
        state_container.paginated_tx_hash.put_paginated_data(batch)

        state_container.paginated_lattice_pk.put_paginated_data(batch)

        state_container.paginated_multisig_address.put_paginated_data(batch)

        state_container.paginated_multi_sig_spend.put_paginated_data(batch)

        state_container.paginated_inbox_message.put_paginated_data(batch)

        # TODO: Add Key value storage to lattice pk
        state_container.tokens.put(batch)
        # This is needed to show list of tokens owned by an address on Web Wallet
        state_container.paginated_tokens_hash.put_paginated_data(batch)

        state_container.slaves.put(batch)
        # This is to retrieve the list of slaves of any particular address
        # Could be removed if not needed
        state_container.paginated_slaves_hash.put_paginated_data(batch)

        state_container.lattice_pk.put(batch)

        state_container.paginated_bitfield.put_addresses_bitfield(batch)


        AddressState.put_addresses_state(self._state, state_container.addresses_state, batch)

        return True

    def compute_block_state_root(self, block: Block):
        """Apply a candidate block on a throwaway batch and return its state root."""
        batch = self._state.batch
        state_container = self.new_state_container(set(), block.block_number, True, batch,
                                                   parent_headerhash=block.prev_headerhash)
        if state_container is None:
            return None
        for proto_tx in block.transactions:
            tx = Transaction.from_pbdata(proto_tx)
            if not self.update_state_container(tx, state_container):
                return None
            if not tx.validate_all(state_container):
                return None
            if not tx.apply(self._state, state_container):
                logger.error('[compute_block_state_root] Transaction failed to apply')
                return None

        return self.compute_state_root_from_container(block, state_container)

    def compute_state_root_from_container(self, block: Block, state_container,
                                          batch=None) -> bytes:
        if batch is None:
            batch = self._state.batch
        block_height = int(block.block_number)
        # The candidate block must carry the same attester liveness update the
        # block will get when it is applied, or the state root it publishes is
        # not the root its peers compute.
        self.count_attester_liveness(block, state_container)
        want_keccak = self._state_tree_uses_keccak(block_height)
        if self._state_tree is None or \
                bool(getattr(self._state_tree, 'keccak', False)) != want_keccak:
            # A fork boundary (or a missing tree) starts from the pre-built
            # tree when it is ready, or rebuilds from DB state plus this
            # block's already-applied overlay; do not mutate the live tree
            # while evaluating a candidate block.
            shadow_root = self._shadow_root_for_block(block, block_height)
            if shadow_root is not None:
                temp_tree = ContentAddressedStateTree(self._state._db, batch=batch,
                                                      root=shadow_root)
                entries = self._block_tree_entries(state_container)
                for key, value in self._entries_to_tree_updates(entries, block_height):
                    temp_tree.update(key, value)
                return temp_tree.root
            temp_tree = build_persistent_tree_with_overlay(
                self._state, state_container, self._state._db, batch,
                height=block_height)
            return temp_tree.root
        self._state_tree.set_batch(batch)
        self._state_tree.begin()
        overlay_index = (build_overlay_index(state_container)
                         if state_container.addresses_state else None)
        for address, account in state_container.addresses_state.items():
            if is_committed_address(address):
                self._state_tree.update(address_key(address, height=block_height),
                                        account_value_overlay(self._state._db, address, account, state_container,
                                                              overlay_index=overlay_index))
        self._commit_validator_registry(state_container, height=block_height)
        self._commit_delegation_book(state_container, height=block_height)
        self._commit_timelock_set(state_container, height=block_height)
        self._commit_policy(state_container, height=block_height)
        root = self._state_tree.root
        self._state_tree.rollback()
        return root

    def revert_state_changes(self, block, batch) -> bool:
        self._invalidate_shadow_tree()
        address_set = set()

        coinbase_tx = Transaction.from_pbdata(block.transactions[0])
        coinbase_tx.set_affected_address(address_set)
        state_container = self.new_state_container(address_set,
                                                   block.block_number,
                                                   True,
                                                   batch,
                                                   parent_headerhash=block.prev_headerhash)
        if state_container is None:
            return False

        # Processing Rest of the Transaction
        len_transactions = len(block.transactions)
        for tx_idx in range(len_transactions - 1, 0, -1):
            tx = Transaction.from_pbdata(block.transactions[tx_idx])
            if not self.update_state_container(tx, state_container):
                logger.warning("Failed to update state_container in fork recovery")
                return False

            addr_from_pk_state = state_container.addresses_state[tx.addr_from]
            addr_from_pk = Transaction.get_slave(tx)
            if addr_from_pk:
                addr_from_pk_state = state_container.addresses_state[addr_from_pk]

            if tx.type != 'slash' and tx.nonce != addr_from_pk_state.nonce:
                logger.warning('nonce incorrect while reverting state')
                logger.warning('subtype: %s', tx.type)
                logger.warning('%s actual: %s expected: %s', tx.addr_from, tx.nonce, addr_from_pk_state.nonce)
                return False

            if not is_slhdsa_pk(tx.PK) and \
                    not state_container.paginated_bitfield.load_bitfield_and_ots_key_reuse(
                        addr_from_pk_state.address, tx.ots_key):
                logger.warning('pubkey reuse not detected: invalid tx %s', bin2hstr(tx.txhash))
                logger.warning('subtype: %s', tx.type)
                return False

            if not tx.revert(self._state, state_container):
                return False

        # The block also advanced the attester liveness counters and may have
        # evicted a key; no transaction reverts that. The registry committed at
        # the parent's root is the exact state before this block, so take it
        # from there instead of inverting the arithmetic.
        if int(block.block_number) >= int(pos.EVICTION_ACTIVATION_HEIGHT):
            restored = self.get_validator_registry_at_hash(bytes(block.prev_headerhash))
            if restored is not None and len(getattr(restored, 'entries', []) or []):
                state_container.validator_registry = restored
            else:
                logger.warning('Cannot restore the validator registry for block #%s '
                               'from its parent', block.block_number)

        # Undo the block reward mint in the same accumulated counter used by
        # _apply_state_changes, so a reorg restores the exact prior supply.
        block_reward_minted = int(coinbase_tx.amount) - sum(
            Transaction.from_pbdata(tx).fee for tx in block.transactions[1:])
        state_container.total_supply_delta = (
            int(getattr(state_container, 'total_supply_delta', 0)) - block_reward_minted)
        supply_delta = int(getattr(state_container, 'total_supply_delta', 0))
        if supply_delta:
            supply = max(0, int(self._state.total_coin_supply) + supply_delta)
            self._state._db.put_raw(b'total_coin_supply', supply.to_bytes(8, 'big'), batch)

        # Reverting CoinBase Txn
        coinbase_tx.revert(self._state, state_container)

        # Invalid if slave_key doesnt exists in state
        for address_slave_pk in state_container.slaves.data:
            address, slave_pk = address_slave_pk
            access_type = self.get_slave_pk_access_type(address, slave_pk)
            if access_type is None:
                logger.warning("Failed No Access Type Found")
                return False

        # This should be done before put_addresses_state, paginated_tx_hash &
        # after vote_txn as it make changes on the balance and add more txn hash that
        # needed to be removed, as well as total weight is checked before
        # reverting the multi sig execution.
        if not VoteStats.revert_all(self._state, state_container):
            logger.warning("Failed to Revert Vote Stats")
            return False

        parent_height = int(block.block_number) - 1
        parent_block = Block.get_block(self._state, block.prev_headerhash)
        parent_root = (bytes(parent_block.blockheader.state_root or b'')
                       if parent_block is not None else b'')
        self._ensure_state_tree_for_height(parent_height, state_container, batch)
        self._state_tree.set_batch(batch)
        self._state_tree.begin()
        overlay_index = (build_overlay_index(state_container)
                         if state_container.addresses_state else None)
        for address, account in state_container.addresses_state.items():
            if is_committed_address(address):
                key = address_key(address, height=parent_height)
                value = account_value_overlay(self._state._db, address, account, state_container,
                                              overlay_index=overlay_index)
                if parent_root:
                    # An account first touched in this block has no leaf at the
                    # parent root. Writing its reverted (empty) value would keep
                    # a leaf the parent never had, so the parent root would not
                    # match and the reorg would be refused.
                    try:
                        proof = self._state_tree.prove_at(parent_root, key)
                    except (KeyError, ValueError):
                        proof = None
                    if proof is not None and proof.get('value') is None:
                        value = None
                self._state_tree.update(key, value)
        self._commit_validator_registry(state_container, height=parent_height)
        self._commit_delegation_book(state_container, height=parent_height)
        self._commit_timelock_set(state_container, height=parent_height)
        self._commit_policy(state_container, height=parent_height)
        computed_root = self._state_tree.root
        parent = Block.get_block(self._state, block.prev_headerhash)
        parent_root = bytes(parent.blockheader.state_root) if parent else None
        if self.validate_state_root and parent_root and parent_root != computed_root:
            self._state_tree.rollback()
            logger.warning('State root mismatch after reverting block #%s: parent %s got %s',
                           block.block_number, bin2hstr(parent_root), bin2hstr(computed_root))
            return False
        self._state_tree.commit()
        self._state._db.put_raw(b'state_root', computed_root, batch)
        self._state.put_validator_registry(state_container.validator_registry, batch)
        self._state.put_delegation_book(state_container.delegation_book, batch)
        added, removed = self._timelock_change_ids(state_container)
        self._state.put_timelock_set(state_container.timelock_set, batch,
                                     changed_ids=added, removed_ids=removed)
        self._state.put_policy(state_container.policy_record, batch)
        if not state_container.paginated_tx_hash.put_paginated_data(batch):
            logger.warning("Failed Revert Addresses Transaction Hashes")
            return False

        if not state_container.paginated_lattice_pk.put_paginated_data(batch):
            logger.warning("Failed Revert Addresses Lattice PK Hashes")
            return False

        # TODO: Put token should delete tokens address map with 0 balance
        state_container.tokens.put(batch)

        if not state_container.paginated_tokens_hash.put_paginated_data(batch):
            logger.warning("Failed Revert Tokens Hash")
            return False

        state_container.slaves.put(batch)

        if not state_container.paginated_slaves_hash.put_paginated_data(batch):
            logger.warning("Failed Revert Slaves Hash")
            return False

        state_container.lattice_pk.put(batch)

        if not state_container.paginated_multi_sig_spend.put_paginated_data(batch):
            logger.warning("Failed Revert Multi Sig Spend")
            return False

        if not state_container.paginated_inbox_message.put_paginated_data(batch):
            logger.warning("Failed Revert Inbox Message")
            return False

        if not state_container.paginated_multisig_address.put_paginated_data(batch):
            logger.warning("Failed Revert Multi Sig Addresses")
            return False

        state_container.paginated_bitfield.put_addresses_bitfield(batch)


        # All state which records page numbers, must be saved at last
        AddressState.put_addresses_state(self._state, state_container.addresses_state, batch)

        return True

    def get_state_mainchain(self, addresses_set: set, ignore_addresses_set: set = None) -> [dict, bool]:
        addresses_state = dict()
        for address in addresses_set:
            if ignore_addresses_set is not None:
                if address in ignore_addresses_set:
                    continue
            if OptimizedAddressState.address_is_valid(address) or address == config.dev.coinbase_address:
                addresses_state[address] = self.get_optimized_address_state(address)
            elif MultiSigAddressState.address_is_valid(address):
                multi_sig_address_state = MultiSigAddressState.get_multi_sig_address_state_by_address(self._state._db,
                                                                                                      address)
                # A syntactically valid multi-sig address (0x11 prefix, valid checksum) need not
                # exist in the DB - e.g. a transfer whose addr_to is a crafted nonexistent multi-sig
                # address. Reject cleanly here instead of dereferencing None on .signatories below
                # (consistent with the `return None, False` rejections elsewhere in this method).
                # This lets the transaction fail validation gracefully rather than raising.
                if multi_sig_address_state is None:
                    return None, False
                addresses_state[address] = multi_sig_address_state

                # Load Address State of signatories as it needs to be processed by MultiSigSpend Txn
                # for inserting txn hash of MultiSigSpend to all signatories
                for signatory in multi_sig_address_state.signatories:
                    # Ignore signatore which are in ignore_addresses_set as their address state is already loaded
                    if ignore_addresses_set is not None:
                        if signatory in ignore_addresses_set:
                            continue
                    if OptimizedAddressState.address_is_valid(signatory):
                        addresses_state[signatory] = self.get_optimized_address_state(signatory)
                    elif MultiSigAddressState.address_is_valid(signatory):
                        addresses_state[signatory] = MultiSigAddressState.get_multi_sig_address_state_by_address(self._state._db,
                                                                                                                 signatory)
                    else:
                        return None, False
            else:
                return None, False

        return addresses_state, True

    def get_all_address_state(self) -> list:
        addresses_state = []

        try:
            for address, _ in self._state._db.db:
                if AddressState.address_is_valid(address) or address == config.dev.coinbase_address:
                    addresses_state.append(self.get_address_state(address).pbdata)
            return addresses_state
        except Exception as e:
            logger.error("Exception in get_all_address_state %s", e)

        return []

    def get_measurement(self,
                        dev_config: DevConfig,
                        block_timestamp,
                        parent_headerhash,
                        parent_metadata: BlockMetadata):
        count_headerhashes = len(parent_metadata.last_N_headerhashes)

        if count_headerhashes == 0:
            return dev_config.block_timing_in_seconds
        elif count_headerhashes == 1:
            nth_block = Block.get_block(self._state, parent_headerhash)
            count_headerhashes += 1
        else:
            nth_block = Block.get_block(self._state, parent_metadata.last_N_headerhashes[1])

        nth_block_timestamp = nth_block.timestamp
        if count_headerhashes < dev_config.N_measurement:
            nth_block_timestamp -= dev_config.block_timing_in_seconds

        return (block_timestamp - nth_block_timestamp) // count_headerhashes

    # TODO: This will be broken by stateful dev config
    @functools.lru_cache(maxsize=config.dev.block_timeseries_size + 50)
    def get_block_datapoint(self, headerhash):
        block = self.get_block(headerhash)
        if block is None:
            return None

        block_metadata = self.get_block_metadata(headerhash)
        if block_metadata is None:
            return None
        prev_block_metadata = self.get_block_metadata(block.prev_headerhash)
        prev_block = self.get_block(block.prev_headerhash)

        data_point = qsc_pb2.BlockDataPoint()
        data_point.number = block.block_number
        data_point.header_hash = headerhash
        if prev_block is not None:
            data_point.header_hash_prev = prev_block.headerhash
        data_point.timestamp = block.timestamp
        data_point.time_last = 0
        data_point.time_movavg = 0
        data_point.difficulty = uint256_to_string(block_metadata.block_difficulty)

        if prev_block is not None:
            data_point.time_last = block.timestamp - prev_block.timestamp
            if prev_block.block_number == 0:
                data_point.time_last = config.dev.block_timing_in_seconds

            if prev_block_metadata is not None:
                movavg = self.get_measurement(config.dev,
                                              block.timestamp,
                                              block.prev_headerhash,
                                              prev_block_metadata)
                data_point.time_movavg = movavg

                try:
                    # FIXME: need to consider average difficulty here
                    data_point.hash_power = int(data_point.difficulty) * (config.dev.block_timing_in_seconds / movavg)
                except ZeroDivisionError:
                    data_point.hash_power = 0

        return data_point

    def get_unused_ots_index2(self, address, start_ots_index=0):
        """
        Convenience wrapper for get_unused_ots_index that reads bitfield pages
        straight from the state DB (no pre-loaded caches).

        Holds the chain lock so the address state and every bitfield page are
        read as one consistent snapshot: block application (which writes OTS
        keys) also holds this lock, so the index cannot be observed stale with
        respect to a block that is being committed concurrently.
        """
        with self.lock:
            return self.get_unused_ots_index(addresses_bitfield=dict(),
                                             addresses_state=dict(),
                                             address=address,
                                             paginated_bitfield=PaginatedBitfield(False, self._state._db),
                                             start_ots_index=start_ots_index)

    def get_unused_ots_index(self,
                             addresses_bitfield: dict,
                             addresses_state: dict,
                             address,
                             paginated_bitfield: PaginatedBitfield,
                             start_ots_index=0):
        """
        Finds the unused ots index above the given start_ots_index.
        """
        if address not in addresses_state:
            addresses_state[address] = self.get_optimized_address_state(address)

        address_state = addresses_state[address]

        ots_key_count = (2 ** address_state.height)
        max_page = ceil(ots_key_count / config.dev.ots_tracking_per_page)
        if address_state.ots_bitfield_used_page == max_page:
            return None

        for curr_ots in range(start_ots_index, ots_key_count):
            page = (curr_ots // config.dev.ots_tracking_per_page) + 1
            key = paginated_bitfield.generate_bitfield_key(address, page)
            if key not in addresses_bitfield:
                addresses_bitfield[key] = paginated_bitfield.get_paginated_data(address, page)

            ots_bitfield = addresses_bitfield[key]
            index = (curr_ots % config.dev.ots_tracking_per_page) >> 3
            if ots_bitfield[index][0] < 255:
                ots_offset = 8 * index + (page - 1) * config.dev.ots_tracking_per_page
                bitfield = bytearray(ots_bitfield[index])
                for relative in range(0, 8):
                    if ((bitfield[0] >> relative) & 1) != 1:
                        if ots_offset + relative >= start_ots_index:
                            return ots_offset + relative

        return None
