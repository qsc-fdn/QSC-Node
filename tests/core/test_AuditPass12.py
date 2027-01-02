# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.
"""Regression tests for the twelfth audit pass (D-01 to D-12)."""
import importlib.util
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import config, pos, policy, timelock
from qsc.core.Block import Block
from qsc.core.BlockHeader import BlockHeader
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.p2p.p2pfactory import P2PFactory
from qsc.core.txs.ClaimTimelockTransaction import ClaimTimelockTransaction
from qsc.core.txs.CoinBase import CoinBase
from qsc.core.txs.CreateTimelockTransaction import CreateTimelockTransaction
from qsc.core.txs.PolicyUpdateTransaction import PolicyUpdateTransaction
from qsc.core.txs.RefundTimelockTransaction import RefundTimelockTransaction
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.core.txs.UnstakeTransaction import UnstakeTransaction
from qsc.core.txs.WithdrawStakeTransaction import WithdrawStakeTransaction
from qsc.crypto import slhdsa
from qsc.generated import qsc_pb2
from tests.misc.helper import set_default_balance_size, set_qsc_dir

SHOR = 10 ** 9
BLOCK = pos.POLICY_APPROVAL_ACTIVATION_HEIGHT


class TestCoinbaseActiveHeight(TestCase):
    def test_expected_coinbase_passes_child_active_height(self):
        parent = SimpleNamespace(block_number=pos.MIN_STAKE_100K_ACTIVATION_HEIGHT - 1,
                                 headerhash=b'\x11' * 32)
        chain = SimpleNamespace(
            get_delegation_book_at_hash=lambda h: qsc_pb2.DelegationBook(),
            get_pending_reward_at_hash=lambda h, a: 0,
            attester_addresses=lambda block, cert: [])
        with patch.object(pos, 'validators_from_registry', return_value=[]) as lookup, \
                patch.object(pos, 'attester_only_split', return_value=(0, 0)):
            ChainManager.expected_coinbase_rewards(chain, parent, 1_000_000)
        self.assertEqual(pos.MIN_STAKE_100K_ACTIVATION_HEIGHT,
                         lookup.call_args.kwargs['active_height'])


class TestPolicyActivation(TestCase):
    def _change(self, proposer):
        rule = qsc_pb2.ApprovalRule(kind='stake_weighted', threshold_num=2,
                                    threshold_den=3, min_stake=0,
                                    proposers=[proposer])
        return [SimpleNamespace(key='rule',
                                value=rule.SerializeToString(deterministic=True))]

    def test_apply_update_keeps_old_cache_below_activation(self):
        proposer = b'\x22' * 64
        changes = self._change(proposer)
        old = policy.apply_update(policy.empty_record(), policy.NS_APPROVAL,
                                  changes, 20_000, 0, b'\x01' * 32, BLOCK - 1)
        new = policy.apply_update(policy.empty_record(), policy.NS_APPROVAL,
                                  changes, 20_000, 0, b'\x01' * 32, BLOCK)
        self.assertTrue(old.HasField('approval'))
        self.assertEqual(proposer, bytes(old.approval.proposers[0]))
        self.assertFalse(new.HasField('approval'))
        self.assertEqual(1, len(new.scheduled))

    def test_record_rule_ignores_stale_cached_future_rule(self):
        old_proposer = b'\x01' * 64
        new_proposer = b'\x02' * 64
        rule = qsc_pb2.ApprovalRule(kind='stake_weighted', threshold_num=2,
                                    threshold_den=3, min_stake=0,
                                    proposers=[old_proposer])
        entry = qsc_pb2.PolicyEntry(
            namespace=policy.NS_APPROVAL, key=policy.APPROVAL_RULE_KEY,
            value=self._change(new_proposer)[0].value,
            effective_height=7_000, tx_hash=b'\x03' * 32)
        # The pre-fix apply cached the future rule immediately.
        future_rule = qsc_pb2.ApprovalRule()
        future_rule.ParseFromString(entry.value)
        record = qsc_pb2.PolicyRecord(approval=future_rule, scheduled=[entry])
        before = policy.record_rule(record, min_stake=0, height=6_000)
        self.assertEqual(0, len(before.proposers))
        after = policy.record_rule(record, min_stake=0, height=7_000)
        self.assertTrue(policy.is_proposer_authorised(after, new_proposer))

    def test_approval_weight_old_rule_below_activation(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        entry = qsc_pb2.ValidatorRegistryEntry(
            address=key.address, public_key=key.pk,
            algorithm='ml_dsa_44', key_id='v0', slashed=True)
        registry = qsc_pb2.ValidatorRegistry(entries=[entry])
        rule = qsc_pb2.ApprovalRule(kind='stake_weighted', threshold_num=2,
                                    threshold_den=3, min_stake=0)
        container = SimpleNamespace(block_number=BLOCK - 1,
                                    stake_lookup=lambda a: 1000,
                                    delegated_lookup=lambda a: 0,
                                    delegated_out_lookup=lambda a: 0,
                                    addresses_state={})
        approved, total, _, _ = policy.approval_weight(
            container, registry, rule, b'digest', [])
        self.assertEqual(1000, total)
        container.block_number = BLOCK
        approved, total, _, _ = policy.approval_weight(
            container, registry, rule, b'digest', [])
        self.assertEqual(0, total)


class TestFastSyncPeerBackoff(TestCase):
    def test_other_peer_can_retry_same_checkpoint(self):
        factory = object.__new__(P2PFactory)
        factory._fast_sync_in_progress = False
        factory._syncing_enabled = False
        factory._fast_sync_failed_peers = set()
        factory._chain_manager = Mock()
        factory._chain_manager.height = 0
        factory._chain_manager.get_block_by_number.return_value = None
        peer_a = SimpleNamespace(peer=SimpleNamespace(ip='1.1.1.1'),
                                 send_get_headerhash_list=Mock())
        peer_b = SimpleNamespace(peer=SimpleNamespace(ip='2.2.2.2'),
                                 send_get_headerhash_list=Mock())
        record = {'total_coin_supply': 0}
        with patch.object(config.user, 'fast_sync_enabled', True), \
                patch.object(config.user, 'fast_sync_threshold_blocks', 0), \
                patch('qsc.core.fast_sync.checkpoint_for_height',
                      return_value=(100, record)), \
                patch('qsc.core.fast_sync.fast_sync_server',
                      side_effect=lambda ip: ip + ':19009'), \
                patch('qsc.core.p2p.p2pfactory.reactor.callInThread'):
            factory._fast_sync_failed(peer_a, 100)
            self.assertFalse(factory._maybe_start_fast_sync(peer_a, 1000))
            self.assertTrue(factory._maybe_start_fast_sync(peer_b, 1000))

    def test_peer_seen_during_attempt_starts_after_failure(self):
        factory = object.__new__(P2PFactory)
        factory._fast_sync_in_progress = True
        factory._syncing_enabled = False
        factory._fast_sync_failed_peers = set()
        factory._chain_manager = Mock()
        factory._chain_manager.height = 0
        factory._chain_manager.get_block_by_number.return_value = None
        peer_a = SimpleNamespace(peer=SimpleNamespace(ip='1.1.1.1'),
                                 send_get_headerhash_list=Mock())
        peer_b = SimpleNamespace(peer=SimpleNamespace(ip='2.2.2.2'),
                                 send_get_headerhash_list=Mock())
        record = {'total_coin_supply': 0}
        with patch.object(config.user, 'fast_sync_enabled', True), \
                patch.object(config.user, 'fast_sync_threshold_blocks', 0), \
                patch('qsc.core.fast_sync.checkpoint_for_height',
                      return_value=(100, record)), \
                patch('qsc.core.fast_sync.fast_sync_server',
                      side_effect=lambda ip: ip + ':19009'), \
                patch('qsc.core.p2p.p2pfactory.reactor.callInThread') as spawn:
            # Peer A is downloading; peer B only queues as a candidate.
            self.assertTrue(factory._maybe_start_fast_sync(peer_b, 1000))
            spawn.assert_not_called()
            # A fails: the queued peer starts instead of full sync from 0.
            factory._fast_sync_failed(peer_a, 100)
            self.assertTrue(factory._fast_sync_in_progress)
            spawn.assert_called_once()
            self.assertFalse(factory._fast_sync_candidates)
            # B fails too: no candidates left, fall back to the peer.
            factory._fast_sync_failed(peer_b, 100)
            self.assertFalse(factory._fast_sync_in_progress)
            peer_b.send_get_headerhash_list.assert_called_once_with(0)


class TestSlhTransferBindingExtra(TestCase):
    def _module(self):
        path = os.path.join(os.path.dirname(__file__), '..', '..', 'tools',
                            'slh_transfer.py')
        spec = importlib.util.spec_from_file_location('slh_transfer_audit12', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def _tx(self, key, recipient, fee=7):
        tx = TransferTransaction.create(addrs_to=[recipient.address],
                                        amounts=[12345], message_data=None,
                                        fee=fee, public_key=key.pk)
        tx._data.nonce = 4
        tx._data.transaction_hash = tx.generate_txhash()
        return tx

    def test_fee_increase_and_envelope_fields_are_rejected(self):
        module = self._module()
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        recipient = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = self._tx(key, recipient)
        with patch('qsc.core.chainid.signing_chain_id', return_value=b'cid'):
            module._local_transfer_digest(
                tx, recipient.address.hex(), 12345, 7, key.pk.hex())
            with self.assertRaises(SystemExit):
                module._local_transfer_digest(
                    tx, recipient.address.hex(), 12345, 6, key.pk.hex())
            tx._data.master_addr = b'\x99' * 64
            with self.assertRaises(SystemExit):
                module._local_transfer_digest(
                    tx, recipient.address.hex(), 12345, 7, key.pk.hex())

    def test_bad_version_scheme_and_nonce_are_rejected(self):
        module = self._module()
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        recipient = slhdsa.KeyPair.generate('ml_dsa_44')
        with patch('qsc.core.chainid.signing_chain_id', return_value=b'cid'):
            for change in ({'version': 9}, {'signature_scheme': 5}, {'nonce': 0}):
                tx = self._tx(key, recipient)
                for field, value in change.items():
                    setattr(tx._data, field, value)
                with self.assertRaises(SystemExit):
                    module._local_transfer_digest(
                        tx, recipient.address.hex(), 12345, 7, key.pk.hex())


class TestRollbackRestore(TestCase):
    def test_failed_competing_branch_restores_removed_chain(self):
        GenesisBlock.instance = None
        try:
            with set_qsc_dir('no_data'):
                chain = ChainManager(State())
                genesis = GenesisBlock()
                self.assertTrue(chain.load(genesis))
                miner = slhdsa.KeyPair.generate('ml_dsa_44')

                def mine(number, parent):
                    block = Block.create(config.dev, number, parent.headerhash,
                                         parent.timestamp, [], miner.address,
                                         None, None, base_fee=0)
                    root = chain.compute_block_state_root(block)
                    block.set_state_root(config.dev, root)
                    return block

                first = mine(1, genesis)
                self.assertTrue(chain.add_block(first, check_admission=False))
                ours = mine(2, first)
                self.assertTrue(chain.add_block(ours, check_admission=False))
                self.assertEqual(2, chain.height)

                factory = object.__new__(P2PFactory)
                factory._chain_manager = chain
                factory._qsc_node = None
                factory.block_processor = Mock()
                factory._pending_fork_rollback = first.headerhash
                factory._block_download = None
                factory._target_node_header_hash = None
                factory._target_channel = None
                factory._syncing_enabled = True

                bad = mine(2, first)
                bad.set_state_root(config.dev, b'\x99' * 32)
                source = SimpleNamespace(peer='peer', loseConnection=Mock())
                with patch.object(Block, 'validate', return_value=True), \
                        patch.object(Block, 'validate_admission', return_value=True), \
                        patch.object(Block, 'validate_economics', return_value=True):
                    # add_block rejects the bad state root after the rollback.
                    factory._apply_ready_blocks(source, [bad])
                self.assertEqual(2, chain.height)
                self.assertEqual(ours.headerhash, chain.last_block.headerhash)
        finally:
            GenesisBlock.instance = None


    def test_failed_ready_batch_restores_chain_without_finality_side_effects(self):
        GenesisBlock.instance = None
        try:
            with set_qsc_dir('no_data'):
                chain = ChainManager(State())
                genesis = GenesisBlock()
                self.assertTrue(chain.load(genesis))
                miner = slhdsa.KeyPair.generate('ml_dsa_44')

                def mine(number, parent, timestamp=None):
                    block = Block.create(config.dev, number, parent.headerhash,
                                         parent.timestamp if timestamp is None else timestamp,
                                         [], miner.address, None, None, base_fee=0)
                    root = chain.compute_block_state_root(block)
                    block.set_state_root(config.dev, root)
                    return block

                first = mine(1, genesis)
                self.assertTrue(chain.add_block(first, check_admission=False))
                rival_two = mine(2, first, first.timestamp + 1)
                self.assertTrue(chain.add_block(rival_two, check_admission=False))
                rival_three = mine(3, rival_two, rival_two.timestamp + 1)
                rival_three.set_state_root(config.dev, b'\x99' * 32)

                removed, ok = chain.rollback_to_block(first.headerhash)
                self.assertTrue(ok)
                self.assertEqual([rival_two.headerhash], removed)
                ours = mine(2, first)
                self.assertTrue(chain.add_block(ours, check_admission=False))
                self.assertEqual(2, chain.height)

                factory = object.__new__(P2PFactory)
                factory._chain_manager = chain
                finality = Mock()
                factory._qsc_node = SimpleNamespace(finality_manager=finality)
                factory.block_processor = Mock()
                factory._pending_fork_rollback = first.headerhash
                factory._block_download = None
                factory._target_node_header_hash = None
                factory._target_channel = None
                factory._syncing_enabled = True

                source = SimpleNamespace(peer='peer', loseConnection=Mock())
                with patch.object(Block, 'validate', return_value=True), \
                        patch.object(Block, 'validate_admission', return_value=True), \
                        patch.object(Block, 'validate_economics', return_value=True):
                    self.assertFalse(factory._apply_ready_blocks(
                        source, [rival_two, rival_three]))
                self.assertEqual(2, chain.height)
                self.assertEqual(ours.headerhash, chain.last_block.headerhash)
                finality.note_block.assert_not_called()
                finality.vote_tip.assert_not_called()
        finally:
            GenesisBlock.instance = None

    def test_failed_rollback_skips_old_chain_restore(self):
        factory = object.__new__(P2PFactory)
        factory._chain_manager = Mock()
        factory._chain_manager.rollback_to_block.return_value = ([], False)
        factory._restore_after_failed_rollback(b'\x11' * 32, [b'\x22' * 32])
        factory._chain_manager.restore_removed_chain.assert_not_called()


class _Account(object):
    def __init__(self, balance=0, unbonding=0, height=0, staked=0, nonce=0):
        self.balance = balance
        self.unbonding_balance = unbonding
        self.unbonding_height = height
        self.staked_balance = staked
        self.nonce = nonce

    def update_unbonding_balance(self, value, subtract=False):
        self.unbonding_balance += -value if subtract else value

    def update_balance(self, container, value, subtract=False):
        self.balance += -value if subtract else value

    def update_staked_balance(self, value, subtract=False):
        self.staked_balance += -value if subtract else value

    def set_unbonding_height(self, height):
        self.unbonding_height = int(height)

    def increase_nonce(self):
        self.nonce += 1

    def decrease_nonce(self):
        self.nonce -= 1


class TestFreshContainerReverts(TestCase):
    def _parent_chain(self, height):
        parent = SimpleNamespace(unbonding_height=height)
        chain = SimpleNamespace(committed_account_at_parent=Mock(return_value=parent))
        return chain

    def test_withdraw_revert_reads_parent_state_root(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        container = SimpleNamespace(
            addresses_state={key.address: _Account(balance=900, unbonding=0, height=0)},
            paginated_tx_hash=Mock(), parent_headerhash=b'\x11' * 32,
            chain_manager=self._parent_chain(777))
        tx = WithdrawStakeTransaction.create(key.pk, 900, 100)
        tx._data.nonce = 1
        tx.sign(key)
        self.assertTrue(tx.revert(Mock(), container))
        self.assertEqual(777, container.addresses_state[key.address].unbonding_height)

    def test_unstake_and_undelegate_restore_stale_parent_height(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        unstake = UnstakeTransaction.create(key.pk, 100, 0)
        unstake._data.nonce = 1
        unstake.sign(key)
        account = _Account(balance=0, unbonding=0, height=0, staked=0)
        container = SimpleNamespace(
            addresses_state={key.address: account}, paginated_tx_hash=Mock(),
            parent_headerhash=b'\x11' * 32, chain_manager=self._parent_chain(555))
        self.assertTrue(unstake.revert(Mock(), container))
        self.assertEqual(555, account.unbonding_height)

        from qsc.core.txs.UndelegateTransaction import UndelegateTransaction
        delegate = UndelegateTransaction.create(key.pk, b'\x02' * 64, 100, 0)
        delegate._data.nonce = 1
        delegate.sign(key)
        account = _Account(balance=0, unbonding=0, height=0, staked=0)
        container = SimpleNamespace(
            addresses_state={key.address: account},
            delegation_book=qsc_pb2.DelegationBook(),
            paginated_tx_hash=Mock(), parent_headerhash=b'\x11' * 32,
            chain_manager=self._parent_chain(555))
        with patch('qsc.core.delegation.add', return_value=True):
            self.assertTrue(delegate.revert(Mock(), container))
        self.assertEqual(555, account.unbonding_height)

    def test_real_revert_state_changes_full_withdrawal(self):
        GenesisBlock.instance = None
        try:
            with set_qsc_dir('no_data'):
                balance = set_default_balance_size(100000 * SHOR)
                balance.__enter__()
                try:
                    state = State()
                    chain = ChainManager(state)
                    genesis = GenesisBlock()
                    self.assertTrue(chain.load(genesis))
                    key = slhdsa.KeyPair.generate('ml_dsa_44')
                    miner = slhdsa.KeyPair.generate('ml_dsa_44')
                    config.dev.stake_unbonding_blocks = 1
                    try:
                        def add(number, parent, txs):
                            block = Block.create(config.dev, number,
                                                 parent.headerhash, parent.timestamp,
                                                 txs, miner.address, None, None,
                                                 base_fee=0)
                            block.set_state_root(
                                config.dev, chain.compute_block_state_root(block))
                            self.assertTrue(chain.add_block(block, check_admission=False))
                            return block

                        amount = 20_000 * SHOR
                        stake = __import__(
                            'qsc.core.txs.StakeTransaction',
                            fromlist=['StakeTransaction']).StakeTransaction.create(
                                key.pk, amount, 0)
                        stake._data.nonce = 1
                        stake.sign(key)
                        one = add(1, genesis, [stake])
                        unstake = UnstakeTransaction.create(key.pk, amount, 0)
                        unstake._data.nonce = 2
                        unstake.sign(key)
                        two = add(2, one, [unstake])
                        withdraw = WithdrawStakeTransaction.create(key.pk, amount, 0)
                        withdraw._data.nonce = 3
                        withdraw.sign(key)
                        three = add(3, two, [withdraw])

                        removed, ok = chain.rollback_to_block(two.headerhash)
                        self.assertTrue(ok, removed)
                        self.assertEqual([three.headerhash], removed)
                        self.assertEqual(2, chain.height)
                        raw = chain._state._db.get_raw(key.address)
                        account = qsc_pb2.OptimizedAddressState()
                        account.ParseFromString(bytes(raw))
                        self.assertEqual(amount, account.unbonding_balance)
                        self.assertEqual(3, account.unbonding_height)
                    finally:
                        config.dev.stake_unbonding_blocks = 14 * 24 * 60
                finally:
                    balance.__exit__(None, None, None)
        finally:
            GenesisBlock.instance = None


class TestTimelockSweep(TestCase):
    def test_claim_sweeps_whole_escrow_and_revert_restores_it(self):
        sender = slhdsa.KeyPair.generate('ml_dsa_44')
        beneficiary = slhdsa.KeyPair.generate('ml_dsa_44')
        record = qsc_pb2.TimelockRecord()
        record.timelock = b'\x09' * 32
        record.sender = sender.address
        record.beneficiary = beneficiary.address
        record.escrow = timelock.escrow_address(record.timelock)
        record.amount = 1000
        record.unlock_height = 100
        record.refund_height = 200
        locks = qsc_pb2.TimelockSet()
        timelock.restore(locks, record)
        escrow = _Account(balance=1005)
        target = _Account(balance=10 ** 15)
        container = SimpleNamespace(
            block_number=pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT, timelock_set=locks,
            addresses_state={beneficiary.address: target,
                             bytes(record.escrow): escrow},
            paginated_tx_hash=Mock(), current_dev_config=config.dev)
        claim = ClaimTimelockTransaction.create(beneficiary.pk, record.timelock, record)
        claim._data.nonce = 1
        claim.sign(beneficiary)
        self.assertTrue(claim.apply(Mock(), container))
        self.assertEqual(0, escrow.balance)
        self.assertEqual(10 ** 15 + 1005, target.balance)
        self.assertNotIn(bytes(record.timelock),
                         [bytes(item.timelock) for item in locks.records])

        # A fresh revert container has the escrow at zero and reads the parent
        # state through the state root to restore the swept amount.
        fresh_escrow = _Account(balance=0)
        fresh_target = _Account(balance=10 ** 15 + 1005)
        parent_account = SimpleNamespace(balance=1005)
        chain = SimpleNamespace(committed_account_at_parent=Mock(return_value=parent_account))
        fresh = SimpleNamespace(
            block_number=pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT,
            timelock_set=qsc_pb2.TimelockSet(),
            addresses_state={beneficiary.address: fresh_target,
                             bytes(record.escrow): fresh_escrow},
            paginated_tx_hash=Mock(), current_dev_config=config.dev,
            parent_headerhash=b'\x11' * 32, chain_manager=chain)
        self.assertTrue(claim.revert(Mock(), fresh))
        self.assertEqual(1005, fresh_escrow.balance)
        self.assertEqual(10 ** 15, fresh_target.balance)
        self.assertEqual(1, len(fresh.timelock_set.records))

    def _assert_same_block_credit_rolls_back(self, kind):
        patcher = patch.object(pos, 'AUDIT_FOLLOWUP_ACTIVATION_HEIGHT', 0)
        patcher.start()
        self.addCleanup(patcher.stop)
        GenesisBlock.instance = None
        try:
            with set_qsc_dir('no_data'):
                with set_default_balance_size(100000 * SHOR):
                    state = State()
                    chain = ChainManager(state)
                    genesis = GenesisBlock()
                    self.assertTrue(chain.load(genesis))
                    sender = slhdsa.KeyPair.generate('ml_dsa_44')
                    beneficiary = slhdsa.KeyPair.generate('ml_dsa_44')
                    miner = slhdsa.KeyPair.generate('ml_dsa_44')

                    def add(number, parent, txs):
                        block = Block.create(config.dev, number,
                                             parent.headerhash, parent.timestamp,
                                             txs, miner.address, None, None,
                                             base_fee=0)
                        root = chain.compute_block_state_root(block)
                        self.assertIsNotNone(root)
                        block.set_state_root(config.dev, root)
                        self.assertTrue(chain.add_block(block, check_admission=False))
                        return block

                    refund_height = 100 if kind == 'claim' else 3
                    create = CreateTimelockTransaction.create(
                        sender.pk, beneficiary.address, 1000 * SHOR, 2, refund_height)
                    create._data.nonce = 1
                    create.sign(sender)
                    fund = TransferTransaction.create(
                        addrs_to=[beneficiary.address], amounts=[SHOR],
                        message_data=None, fee=0, public_key=sender.pk)
                    fund._data.nonce = 2
                    fund.sign(sender)
                    one = add(1, genesis, [create, fund])
                    record = timelock.find(chain.get_timelock_set(), create.txhash)
                    self.assertIsNotNone(record)
                    if kind == 'claim':
                        parent = one
                        height = 2
                    else:
                        parent = add(2, one, [])
                        height = 3

                    escrow = bytes(record.escrow)
                    parent_escrow = chain.get_optimized_address_state(escrow).balance
                    transfer = TransferTransaction.create(
                        addrs_to=[escrow], amounts=[5 * SHOR],
                        message_data=None, fee=0, public_key=sender.pk)
                    transfer._data.nonce = 3
                    transfer.sign(sender)
                    if kind == 'claim':
                        settle = ClaimTimelockTransaction.create(
                            beneficiary.pk, create.txhash, record)
                        settle._data.nonce = 1
                        settle.sign(beneficiary)
                    else:
                        settle = RefundTimelockTransaction.create(
                            sender.pk, create.txhash, record)
                        settle._data.nonce = 4
                        settle.sign(sender)
                    block = add(height, parent, [transfer, settle])
                    self.assertEqual(0, chain.get_optimized_address_state(escrow).balance)
                    self.assertEqual(
                        parent_escrow + 5 * SHOR,
                        timelock.read_settled_amount(state, settle.txhash))

                    removed, ok = chain.rollback_to_block(parent.headerhash)
                    self.assertTrue(ok, removed)
                    self.assertEqual([block.headerhash], removed)
                    self.assertEqual(height - 1, chain.height)
                    self.assertEqual(
                        parent_escrow,
                        chain.get_optimized_address_state(escrow).balance)
                    self.assertIsNone(
                        timelock.read_settled_amount(state, settle.txhash))
        finally:
            GenesisBlock.instance = None

    def test_real_rollback_of_claim_after_same_block_escrow_credit(self):
        self._assert_same_block_credit_rolls_back('claim')

    def test_real_rollback_of_refund_after_same_block_escrow_credit(self):
        self._assert_same_block_credit_rolls_back('refund')


class TestValidationStateIsDryRun(TestCase):
    def test_policy_transaction_validation_does_not_write_live_undo(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        live_state = Mock()
        policy_tx = PolicyUpdateTransaction.create(
            key.pk, [('ml_dsa_44', b'disabled')], 20_000,
            description='dry run')
        policy_tx._data.nonce = 1
        policy_tx.sign(key)
        account = _Account(balance=10 ** 15, nonce=0)
        container = SimpleNamespace(
            block_number=1, addresses_state={key.address: account},
            policy_record=qsc_pb2.PolicyRecord(),
            paginated_tx_hash=Mock(), current_dev_config=config.dev)
        parent = SimpleNamespace(headerhash=b'\x11' * 32, block_number=0,
                                 timestamp=0)
        chain = Mock()
        chain._state = live_state
        chain.get_block.return_value = parent
        chain.last_block = parent
        chain.get_config_by_block_number.return_value = config.dev
        chain.new_state_container.return_value = container
        chain.update_state_container.return_value = True
        chain.transaction_meets_base_fee.return_value = True
        chain.transaction_pays_base_fee.return_value = True
        chain.validate_coinbase_rewards.return_value = True
        chain.get_block_by_number.return_value = parent
        block = Block.create(config.dev, 1, parent.headerhash, 0,
                             [policy_tx], key.address, None, None, base_fee=0)
        with patch.object(Block, 'validate_admission', return_value=True), \
                patch.object(CoinBase, 'validate_all', return_value=True), \
                patch.object(CoinBase, 'apply', return_value=True), \
                patch.object(PolicyUpdateTransaction, 'validate_all', return_value=True), \
                patch.object(BlockHeader, 'validate', return_value=True):
            self.assertTrue(block.validate(chain, {}))
        live_state.put_policy_undo.assert_not_called()
