# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import threading
import time
from typing import Optional

from qsc.core import config
from twisted.internet import reactor
from qsc.core.config import DevConfig
from qsc.core.Block import Block
from qsc.core.TransactionPool import TransactionPool, is_zero_fee_protocol_transaction
from qsc.core.misc import logger, ntp
from qsc.core.txs.Transaction import Transaction
from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction
from qsc.core.txs.SlashTransaction import SlashTransaction
from qsc.core.txs.ReinstateValidatorTransaction import ReinstateValidatorTransaction
from qsc.core import chainid, delegation, pos
from qsc.core.formulas import block_reward, tail_emission_reward
from qsc.crypto.misc import certificate_digest


class Miner:
    # Local polling interval while a certificate is short of quorum or while
    # waiting for attester votes. This changes no consensus rule.
    CERTIFICATE_RETRY_SECONDS = 0.25

    def __init__(self,
                 chain_manager,
                 pre_block_logic,
                 mining_address: bytes):
        self.lock = threading.RLock()

        self._chain_manager = chain_manager
        self._pre_block_logic = pre_block_logic
        self._mining_block = None
        self._mining_address = bytes(mining_address) if mining_address else None

        self._pos_scheduled = False
        self._pos_round = None
        self._pos_timer = None
        self._pos_submit_at = None
        self._pos_retry_timer = None
        self._pos_cert_parent = None
        self._pos_cert_ready_at = None
        # Supplied by the node: builds the quorum certificate for a parent block
        # from the finality votes it has seen. A miner with no provider cannot
        # propose once certificates are required, and says so rather than
        # producing a block every peer would reject.
        self._certificate_provider = None
        self._pos_key = None
        if getattr(config.user, 'pos_proposer_key', ''):
            self._pos_key = pos.load_signing_key(config.user.pos_proposer_key)
        elif getattr(config.user, 'pos_enabled', False):
            # A node without a proposer key can still follow the chain and sign
            # attester votes; it just cannot propose. That is exactly what an
            # attester node is, so this is only an error when the node is meant
            # to mine.
            if getattr(config.user, 'mining_enabled', False):
                logger.error('pos_enabled and mining are on but pos_proposer_key is not '
                             'configured: this node cannot propose. Set pos_proposer_key '
                             '(and register the validator) before mining.')
            else:
                logger.info('No pos_proposer_key: this node follows the chain and signs '
                            'finality votes only (attester node).')

    def set_certificate_provider(self, provider):
        self._certificate_provider = provider

    def _attesters_expected(self, parent_block) -> bool:
        """Whether any registered key could sign the parent as an attester."""
        eligible = getattr(self._chain_manager, 'eligible_attesters', None)
        if eligible is None:
            return False
        try:
            return bool(eligible(bytes(parent_block.prev_headerhash),
                                 int(parent_block.block_number)))
        except Exception:
            return False

    def _certificate_status(self, parent_block):
        """(quorum_met, has_attesters) for the parent's local certificate.

        Uses the chain manager's quiet certificate check, so polling does not
        log a validation warning before the missing votes arrive.
        """
        from qsc.core import finality
        provider = self._certificate_provider
        if provider is None:
            return False, False
        try:
            cert = provider(int(parent_block.block_number),
                            bytes(parent_block.headerhash))
        except Exception:
            return False, False
        if not cert:
            return False, False
        has_attesters = bool(cert.get('attesters'))
        try:
            encoded = finality.encode_certificate(cert)
        except Exception:
            return False, has_attesters
        try:
            validator = getattr(self._chain_manager, 'validate_pos_certificate', None)
            if validator is None:
                return False, has_attesters
            ready = bool(validator(parent_block, encoded,
                                   int(parent_block.block_number) + 1,
                                   log_failure=False))
        except TypeError:
            try:
                ready = bool(self._chain_manager.validate_pos_certificate(
                    parent_block, encoded, int(parent_block.block_number) + 1))
            except Exception:
                ready = False
        except Exception:
            ready = False
        return ready, has_attesters

    def _certificate_for(self, parent_block):
        """Encoded, quorum-checked certificate for ``parent_block``, or None."""
        from qsc.core import finality
        provider = self._certificate_provider
        if provider is None:
            logger.error('No finality certificate provider is configured; this node '
                         'cannot propose blocks at height %s and above',
                         pos.CERTIFICATE_ACTIVATION_HEIGHT)
            return None
        try:
            cert = provider(int(parent_block.block_number),
                            bytes(parent_block.headerhash))
        except Exception as exc:
            logger.warning('Could not assemble a finality certificate for #%s: %s',
                           parent_block.block_number, exc)
            return None
        if not cert:
            logger.info('No finality votes for block #%s yet; not proposing on top of it',
                        parent_block.block_number)
            return None
        try:
            encoded = finality.encode_certificate(cert)
        except Exception as exc:
            logger.warning('Could not encode the finality certificate: %s', exc)
            return None
        # Check it against the rule peers will apply before spending the slot.
        if not self._chain_manager.validate_pos_certificate(
                parent_block, encoded, int(parent_block.block_number) + 1):
            logger.info('Finality certificate for #%s is short of the quorum; not proposing',
                        parent_block.block_number)
            return None
        return encoded

    def _clear_certificate_wait(self):
        self._pos_cert_parent = None
        self._pos_cert_ready_at = None

    def _schedule_certificate_retry(self, mining_address, tx_pool, parent_block,
                                    parent_difficulty, dev_config, round_number):
        """Wake this proposer again without blocking the reactor on votes."""
        if getattr(self, '_pos_retry_timer', None) is not None:
            return
        parent_hash = bytes(parent_block.headerhash)
        child_height = int(parent_block.block_number) + 1

        def retry():
            with self.lock:
                self._pos_retry_timer = None
                if not getattr(config.user, 'mining_enabled', False):
                    return
                processor = getattr(self._pre_block_logic, '__self__', None)
                sync_state = getattr(getattr(processor, 'sync_state', None), 'state', None)
                if sync_state is not None and getattr(sync_state, 'name', None) != 'synced':
                    return
                last_block = getattr(self._chain_manager, 'last_block', None)
                if last_block is None or bytes(last_block.headerhash) != parent_hash:
                    self._clear_certificate_wait()
                    return
                if self._pos_scheduled or not self._pos_mode(child_height):
                    return
                if self._current_round(parent_block, ntp.getTime()) != int(round_number):
                    self._clear_certificate_wait()
                    return
                self.prepare_next_unmined_block_template(
                    mining_address=mining_address,
                    tx_pool=tx_pool,
                    parent_block=parent_block,
                    parent_difficulty=parent_difficulty,
                    dev_config=dev_config)

        delay = float(getattr(self, 'CERTIFICATE_RETRY_SECONDS', 0.25))
        self._pos_retry_timer = reactor.callLater(delay, retry)

    def _select_pos_proposer(self, parent_block, round_number: int = 0):
        return pos.proposer_for(self._chain_manager,
                                parent_block.block_number + 1,
                                parent_block.headerhash,
                                round_number)

    def _interval(self) -> int:
        return max(1, int(getattr(config.user, 'pos_block_interval', 5)))

    def _current_round(self, parent_block, now=None) -> int:
        """Round the next height has reached, from the parent's timestamp only.

        Deterministic in the clock a miner needs anyway (the parent's timestamp
        plus the block interval), so two nodes that are both eligible for the
        same round build the same header. Nothing here is consensus: validity
        accepts any round whose own signer signed it.
        """
        height = parent_block.block_number + 1
        if height < pos.PROPOSAL_ROUND_ACTIVATION_HEIGHT:
            return 0
        interval = self._interval()
        if now is None:
            now = ntp.getTime()
        base = (int(parent_block.timestamp) + interval +
                int(pos.ROUND_BOUNDARY_GRACE_SECONDS))
        overdue = now - base
        if overdue < 0:
            return 0
        if pos.is_state_tree_upgrade_height(height):
            # A new tree format can make the first block slower than usual.
            # Keep the round-0 slot longer so one proposer makes the block
            # instead of several rounds racing and splitting the votes.
            grace = interval * max(1, int(getattr(pos, 'UPGRADE_HEIGHT_ROUND_GRACE_INTERVALS', 1)))
            if overdue < grace:
                return 0
            overdue -= grace
        return min(pos.MAX_PROPOSAL_ROUND, int(overdue // interval) + 1)

    def next_round_boundary(self, parent_block, now=None):
        """Unix time of the next proposal-round boundary for this parent."""
        if now is None:
            now = ntp.getTime()
        interval = self._interval()
        if int(parent_block.block_number) + 1 < pos.PROPOSAL_ROUND_ACTIVATION_HEIGHT:
            return int(now) + interval
        round_number = self._current_round(parent_block, now)
        base = (int(parent_block.timestamp) + interval +
                int(pos.ROUND_BOUNDARY_GRACE_SECONDS))
        if pos.is_state_tree_upgrade_height(int(parent_block.block_number) + 1):
            base += interval * max(1, int(getattr(
                pos, 'UPGRADE_HEIGHT_ROUND_GRACE_INTERVALS', 1)))
        boundary = base + interval * max(0, int(round_number))
        if boundary <= int(now):
            boundary = int(now) + interval
        return boundary

    def seconds_to_next_boundary(self, parent_block, now=None):
        if now is None:
            now = ntp.getTime()
        return max(0.05, float(self.next_round_boundary(parent_block, now) - now))

    def clear_pending_candidate(self):
        """Drop a scheduled candidate after a different block becomes the tip."""
        with self.lock:
            self._cancel_pending_locked()

    def _cancel_pending_locked(self):
        if self._pos_timer is not None:
            try:
                self._pos_timer.cancel()
            except Exception:
                pass
        retry_timer = getattr(self, '_pos_retry_timer', None)
        if retry_timer is not None:
            try:
                retry_timer.cancel()
            except Exception:
                pass
        self._pos_retry_timer = None
        self._clear_certificate_wait()
        self._pos_timer = None
        self._pos_submit_at = None
        self._pos_scheduled = False
        self._pos_round = None
        self._mining_block = None

    def _proposal_slot(self, parent_block, round_number, now):
        """Broadcast slot for the chosen round, and the header timestamp."""
        if int(round_number) > 0:
            return int(now)
        return max(int(parent_block.timestamp) + self._interval(), int(now))

    def _pos_mode(self, block_number=None):
        # ``pos_enabled`` only says whether this node tries to produce blocks;
        # the activation height is a protocol constant so every node agrees on
        # which blocks must carry a proposer signature.
        if not getattr(config.user, 'pos_enabled', False):
            return False
        if block_number is None:
            block_number = self._mining_block.block_number if self._mining_block else 0
        return block_number >= pos.SIGNED_ACTIVATION_HEIGHT

    def _proposal_stale(self, block) -> bool:
        """Whether a locally built PoS proposal has outlived its round."""
        try:
            parent = self._chain_manager.get_block(block.prev_headerhash)
            if parent is None:
                return False
            block_round = pos.proposal_round(block.blockheader)
            if block_round < 0:
                return True
            return self._current_round(parent, ntp.getTime()) > block_round
        except Exception:
            return False

    def _submit_pos_block(self, block):
        with self.lock:
            self._pos_timer = None
            self._pos_submit_at = None
            self._pos_scheduled = False
            self._pos_round = None
            if block is None or self._chain_manager.last_block.headerhash != block.prev_headerhash:
                self._mining_block = None
                return
            # A delayed timer must not publish a block for a round that the
            # height has already left. Two proposals in one height is how the
            # vote split that stopped the chain happened.
            try:
                parent = self._chain_manager.get_block(block.prev_headerhash)
                block_round = pos.proposal_round(block.blockheader)
                if parent is not None and self._current_round(parent, ntp.getTime()) > block_round:
                    self._mining_block = None
                    return
            except Exception:
                pass
            try:
                block._qsc_local_proposal = True
            except Exception:
                pass
            self._pre_block_logic(block)

    def prepare_next_unmined_block_template(self,
                                            mining_address,
                                            tx_pool,
                                            parent_block: Block,
                                            parent_difficulty,
                                            dev_config: DevConfig):
        if self._pos_mode(parent_block.block_number + 1):
            now = ntp.getTime()
            if self._pos_scheduled:
                candidate = self._mining_block
                current_round = self._current_round(parent_block, now)
                if candidate is None or bytes(candidate.prev_headerhash) != bytes(parent_block.headerhash):
                    self._cancel_pending_locked()
                elif self._pos_round is not None and current_round > self._pos_round:
                    # The slot this candidate was built for has passed; a later
                    # round now owns the height, so do not publish a stale block.
                    self._cancel_pending_locked()
                else:
                    # If the reactor was delayed past the block's due time, submit
                    # the already-scheduled block now rather than waiting for the
                    # (also delayed) callLater callback.
                    if self._pos_submit_at is not None and now >= self._pos_submit_at:
                        self._submit_pos_block(candidate)
                    return True
            # Fall forward through the rounds while the height stays empty: the
            # scheduled proposer may be offline, and that must not stop the
            # chain.
            round_number = self._current_round(parent_block, now)
            selected = self._select_pos_proposer(parent_block, round_number)
            local_id = getattr(config.user, 'pos_proposer_id', '')
            # Only the validator the registry selects may propose. A local
            # bootstrap fallback would let two nodes with different configs
            # accept different blocks at the same height.
            if selected is None:
                return False
            is_proposer = bool(local_id and selected.key_id == local_id)
            if is_proposer:
                proposer_address = selected.address
                # The coinbase pays the configured mining/reward address. It may
                # be a separate, under-staked address: its proposer share then
                # accumulates in pending_reward and auto-stakes (Mode 2) until
                # it reaches MIN_STAKE. Proposal itself still requires the
                # staked validator above.
                reward_address = mining_address or self._mining_address or proposer_address
                slot = self._proposal_slot(parent_block, round_number, now)
                child_height = int(parent_block.block_number) + 1
                if child_height >= int(pos.CERTIFICATE_ACTIVATION_HEIGHT):
                    if self._certificate_provider is None:
                        logger.error('No finality certificate provider is configured; '
                                     'this node cannot propose blocks at height %s '
                                     'and above', pos.CERTIFICATE_ACTIVATION_HEIGHT)
                        return False
                    ready, has_attesters = self._certificate_status(parent_block)
                    if not ready:
                        self._schedule_certificate_retry(
                            mining_address, tx_pool, parent_block,
                            parent_difficulty, dev_config, round_number)
                        return False
                    if not has_attesters and self._attesters_expected(parent_block):
                        parent_hash = bytes(parent_block.headerhash)
                        if (getattr(self, '_pos_cert_parent', None) != parent_hash
                                or getattr(self, '_pos_cert_ready_at', None) is None):
                            self._pos_cert_parent = parent_hash
                            self._pos_cert_ready_at = time.monotonic()
                        waited = time.monotonic() - self._pos_cert_ready_at
                        if waited < float(pos.ATTESTER_VOTE_GRACE):
                            self._schedule_certificate_retry(
                                mining_address, tx_pool, parent_block,
                                parent_difficulty, dev_config, round_number)
                            return False
                with self.lock:
                    retry_timer = getattr(self, '_pos_retry_timer', None)
                    if retry_timer is not None:
                        try:
                            retry_timer.cancel()
                        except Exception:
                            pass
                        self._pos_retry_timer = None
                    self._mining_block = self.create_block(last_block=parent_block,
                                                           tx_pool=tx_pool,
                                                           miner_address=reward_address,
                                                           proposal_round=round_number,
                                                           timestamp=slot)
                    if self._mining_block is None:
                        # create_block already logged why (no certificate for the
                        # parent, invalid reward address, ...). If the quorum was
                        # still short (for example after a race), retry within
                        # this round instead of waiting for the next boundary.
                        if child_height >= int(pos.CERTIFICATE_ACTIVATION_HEIGHT):
                            ready, _ = self._certificate_status(parent_block)
                            if not ready:
                                self._schedule_certificate_retry(
                                    mining_address, tx_pool, parent_block,
                                    parent_difficulty, dev_config, round_number)
                        return False
                    if parent_block.block_number + 1 >= pos.SIGNED_ACTIVATION_HEIGHT:
                        if self._pos_key is None:
                            raise ValueError('PoS signed block requires pos_proposer_key')
                        chain_id = chainid.signing_chain_id(
                            self._mining_block.block_number)
                        signature = pos.sign_header(self._pos_key,
                                                    self._mining_block.headerhash, chain_id,
                                                    round_number)
                        self._mining_block.pbdata.header.proposer_public_key = \
                            self._pos_key['public_key']
                        self._mining_block.pbdata.header.proposer_signature = signature
                    self._pos_scheduled = True
                    self._pos_round = int(round_number)
                    self._pos_submit_at = slot
                    self._clear_certificate_wait()
                    delay = max(0.0, float(slot) - ntp.getTime())
                    self._pos_timer = reactor.callLater(delay,
                                                        self._submit_pos_block, self._mining_block)
                return True
            return False
        return False

    def create_block(self,
                     last_block,
                     tx_pool: TransactionPool,
                     miner_address,
                     proposal_round: int = 0,
                     timestamp: int = None) -> Optional[Block]:
        dev_config = self._chain_manager.get_config_by_block_number(block_number=last_block.block_number + 1)
        base_fee = self._chain_manager.next_base_fee(last_block)

        dummy_block = Block.create(dev_config=dev_config,
                                   block_number=last_block.block_number + 1,
                                   prev_headerhash=last_block.headerhash,
                                   prev_timestamp=last_block.timestamp,
                                   transactions=[],
                                   miner_address=miner_address,
                                   seed_height=None,
                                   seed_hash=None,
                                   base_fee=base_fee)
        dummy_block.update_header_hash(dev_config)

        t_pool2 = tx_pool.transactions
        signing_domain = getattr(config.user, 'tx_signing_domain_enabled', True)
        if signing_domain:
            # A sender's transactions must be evaluated in nonce order. The
            # heap is fee-ordered, which can otherwise expose a future nonce
            # before its predecessor and drop both from the block.
            t_pool2 = sorted(t_pool2, key=lambda item: (
                item[1].transaction.addr_from, item[1].transaction.nonce))

        block_size = dummy_block.size
        block_size_limit = self._chain_manager.get_block_size_limit(last_block, dev_config)
        if not block_size_limit:
            # A parent with no stored blocks yet (genesis) has no median size.
            # Fall back to the configured minimum so a pending transaction does
            # not crash block production.
            block_size_limit = dev_config.block_min_size_limit_in_bytes

        transactions = []
        # Zero-fee transactions get a fixed slice of the block, and only the
        # self-authenticating kinds (evidence and key registration) may use it.
        # Without the cap a proposer can fill a block with free traffic.
        free_txs = 0
        free_budget = self._chain_manager.free_tx_budget(last_block.block_number + 1)
        state_container = self._chain_manager.new_state_container(set(),
                                                                  last_block.block_number + 1,
                                                                  True,
                                                                  None)
        for tx_set in t_pool2:
            tx = tx_set[1].transaction

            # Skip Transactions for later, which doesn't fit into block
            if block_size + tx.size + dev_config.tx_extra_overhead > block_size_limit:
                continue
            is_free = tx.fee < base_fee * tx.size
            if is_free:
                if not is_zero_fee_protocol_transaction(tx):
                    continue
                if free_txs >= free_budget:
                    continue

            if not self._chain_manager.update_state_container(tx, state_container):
                logger.error("[create_block] Error updating state_container")
                return None

            # A transaction that names its scheme commits its nonce in the signed
            # bytes (see Transaction.get_signable_bytes), so the nonce must be
            # checked and must never be rewritten afterwards, whatever the legacy
            # domain switch says. That switch only governs unnamed transactions.
            binds_nonce = signing_domain or bool(tx.signature_scheme)
            if not tx.validate_all(state_container, check_nonce=binds_nonce):
                if not state_container.revert_update():
                    return None
                tx_pool.remove_tx_from_pool(tx)
                continue
            if not self._chain_manager.apply_txn(tx, state_container):
                logger.error("[create_block] Failed to apply txn")
                if not state_container.revert_update():
                    return None
                continue

            addr_from_pk_state = state_container.addresses_state[tx.addr_from]
            addr_from_pk = Transaction.get_slave(tx)
            if addr_from_pk:
                addr_from_pk_state = state_container.addresses_state[addr_from_pk]

            if not binds_nonce:
                tx._data.nonce = addr_from_pk_state.nonce
            if is_free:
                free_txs += 1
            block_size += tx.size + dev_config.tx_extra_overhead
            transactions.append(tx)

        # The certificate comes first: the attester slice of the reward is paid
        # to the attesters that signed the parent, so the payout is a function of
        # the certificate this block carries. Peers read the same two inputs.
        certificate = None
        if int(last_block.block_number) + 1 >= pos.CERTIFICATE_ACTIVATION_HEIGHT:
            # The certificate covers the parent and is committed by the child's
            # header hash, so it must be in place before the header is hashed
            # and signed. No quorum, no block: proposing on top of an
            # unfinalised parent is exactly the local-only finality this rule
            # replaces.
            certificate = self._certificate_for(last_block)
            if certificate is None:
                return None

        coinbase_rewards = None
        proposer_payout = None
        proposer_stake = None
        total_coin_supply = getattr(self._chain_manager, 'total_coin_supply', None)
        # The split must be produced whenever PoS rewards apply, even if no
        # attestations have been observed yet: it is a pure function of state and
        # validators reject a coinbase that omits it.
        if config.user.pos_enabled:
            reward_total = int(block_reward(last_block.block_number + 1, dev_config))
            if total_coin_supply is not None:
                reward_total += int(tail_emission_reward(total_coin_supply, dev_config))
            fee_total = sum(tx.fee for tx in transactions)

            # The split is a pure function of the parent's committed state and
            # the certificate above. Validators recompute it with the same
            # function and reject any other distribution, so it is consensus,
            # not proposer discretion.
            coinbase_rewards = self._chain_manager.expected_coinbase_rewards(
                last_block, reward_total, certificate or b'')

            proposer_credit = (reward_total -
                               sum(entry[1] for entry in coinbase_rewards)) + fee_total
            proposer_state = self._chain_manager.get_optimized_address_state(miner_address)
            proposer_staked = int(proposer_state.staked_balance) if proposer_state is not None else 0
            proposer_pending = self._chain_manager.get_pending_reward(miner_address)
            proposer_payout, proposer_stake = pos.reward_allocation(
                proposer_staked, proposer_pending, proposer_credit,
                pos.eligibility_min_stake_at(last_block.block_number + 1))

        block = Block.create(dev_config=dev_config,
                             block_number=last_block.block_number + 1,
                             prev_headerhash=last_block.headerhash,
                             prev_timestamp=last_block.timestamp,
                             transactions=transactions,
                             miner_address=miner_address,
                             seed_height=None,
                             seed_hash=None,
                             base_fee=base_fee,
                             coinbase_rewards=coinbase_rewards,
                             proposer_payout=proposer_payout,
                             proposer_stake=proposer_stake,
                             total_coin_supply=total_coin_supply,
                             timestamp=timestamp)

        if certificate is not None:
            # Certificates only exist from CERTIFICATE_ACTIVATION_HEIGHT, which is
            # also the digest activation height, so the header never carries the
            # bytes: it commits the digest and the certificate rides in the block
            # body, where a node may drop it later. blockheader wraps this same
            # protobuf header, so this is the one write; set_state_root() below
            # then hashes the digest into the header hash.
            block.pbdata.pos_certificate = certificate
            block.pbdata.header.certificate_digest = certificate_digest(
                certificate, height=block.block_number)

        if proposal_round:
            # The round is a header field, so it has to be set once the block is
            # complete and before anything hashes or signs the header. Carrying
            # it in the header (rather than in a nonce nothing committed) is what
            # makes two rounds at one height two different blocks.
            block.update_header_hash(dev_config, int(proposal_round))

        # Re-apply the complete block in canonical order (coinbase first, then
        # transactions). Applying the transfer before the coinbase can reorder
        # paginated transaction hashes for the miner's own address and produce
        # a state root that block application rejects.
        state_root = self._chain_manager.compute_block_state_root(block)
        if not isinstance(state_root, (bytes, bytearray)) or state_root is None:
            logger.error("[create_block] Failed to compute the state root")
            return None
        block.set_state_root(dev_config, state_root)

        return block
