# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Regression tests for the eleventh audit pass (C-01 to C-32)."""
import importlib.util
import os
from types import SimpleNamespace
import grpc
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import config, finality, pos, policy, timelock
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.finality import FinalityManager
from qsc.core.genesis_state import validate_genesis_transactions
from qsc.core.misc.helper import parse_qaddress
from qsc.core.security import validate_api_security
from qsc.core.TransactionPool import is_zero_fee_protocol_transaction
from qsc.core.txs.ClaimTimelockTransaction import ClaimTimelockTransaction
from qsc.core.txs.DeregisterValidatorTransaction import DeregisterValidatorTransaction
from qsc.core.txs.PenalizeLivenessTransaction import PenalizeLivenessTransaction
from qsc.core.txs.RefundTimelockTransaction import RefundTimelockTransaction
from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction
from qsc.core.txs.ReinstateValidatorTransaction import ReinstateValidatorTransaction
from qsc.core.txs.SlashTransaction import SlashTransaction
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.core.txs.WithdrawStakeTransaction import WithdrawStakeTransaction
from qsc.core import validator_registry
from qsc.crypto import slhdsa
from qsc.crypto.misc import address_from_pk
from qsc.generated import qsc_pb2
from tests.misc.helper import set_default_balance_size, set_qrl_dir

SHOR = 10 ** 9


class TestGhostHeadRoot(TestCase):
    def test_canonical_tip_inserted_first_does_not_always_win(self):
        blocks = {b'tip': b'gen', b'gen': b'root', b'side': b'gen', b'root': b''}
        validators = {'v': pos.Validator('v', b'\x01' * 32, 10)}
        votes = {'v': (2, b'side')}
        self.assertEqual(b'side', pos.ghost_head(validators, blocks, votes))


class TestDelegatedWeightFork(TestCase):
    def test_cap_start_point_and_boundary(self):
        at = pos.MIN_STAKE_100K_ACTIVATION_HEIGHT
        self.assertEqual(at, pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT)
        self.assertEqual(6000, pos.delegated_weight(1000, 5000, 0, at - 1))
        self.assertEqual(2000, pos.delegated_weight(1000, 5000, 0, at))
        self.assertEqual(1000, pos.delegated_weight(1000, 0, 400, at - 1))
        self.assertEqual(600, pos.delegated_weight(1000, 0, 400, at))


class TestAttesterCacheHashRule(TestCase):
    def test_cache_key_separates_pre_and_post_keccak(self):
        class FakeChain:
            def __init__(self):
                self._attester_draw_cache = {}

            def eligible_attesters(self, state_hash, height):
                return {'a'}

            def _attester_draw_state_hash(self, anchor, fallback, parent=b''):
                return b'state'

        fake = FakeChain()
        with patch.object(pos, 'epoch_seed_for', return_value=b'seed'), \
                patch.object(pos, 'attester_committee', return_value={'a'}) as draw:
            ChainManager.attester_committee(fake, b's', 3199)
            ChainManager.attester_committee(fake, b's', 3200)
            self.assertEqual(2, draw.call_count)
            self.assertEqual(2, len(fake._attester_draw_cache))


class TestFinalityExitAndParentState(TestCase):
    def test_exited_key_leaves_keyring_at_effective_height(self):
        activation = pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT
        entry = qsc_pb2.ValidatorRegistryEntry(
            address=b'\x01' * 64, public_key=b'\x02' * 64,
            algorithm='ed25519', key_id='v0', deregistered_height=activation + 11)
        registry = qsc_pb2.ValidatorRegistry(entries=[entry])
        chain = SimpleNamespace(get_validator_registry_at=lambda h: registry)
        self.assertIn('v0', FinalityManager._registry_keyring(chain, activation + 9))
        self.assertNotIn('v0', FinalityManager._registry_keyring(chain, activation + 10))

    def test_stake_weights_read_parent_commitment(self):
        manager = FinalityManager.__new__(FinalityManager)
        manager._stake_weights_cache = {}
        manager._keyring_at = lambda h: {'v0': {'algorithm': 'ed25519',
                                                'public_key': (b'\x02' * 64).hex()}}
        calls = {}

        class Chain:
            def get_block(self, h):
                return object()

            def get_delegation_book_at_hash(self, h):
                return qsc_pb2.DelegationBook()

            def get_delegation_book_at(self, h):
                raise AssertionError('canonical book used')

            def get_staked_balance_at_hash(self, h, address):
                calls['hash'] = h
                return pos.MIN_STAKE

            def get_staked_balance_at(self, h, address):
                raise AssertionError('canonical stake used')

        manager._chain_manager = Chain()
        weights = manager._stake_weights(10, parent_hash=b'parent')
        self.assertEqual(b'parent', calls['hash'])
        self.assertEqual(pos.MIN_STAKE, weights['v0'])


class TestTimelockDust(TestCase):
    def test_claim_and_refund_accept_escrow_overpayment(self):
        sender = slhdsa.KeyPair.generate('ml_dsa_44')
        beneficiary = slhdsa.KeyPair.generate('ml_dsa_44')
        record = qsc_pb2.TimelockRecord()
        record.timelock = b'\x09' * 32
        record.sender = sender.address
        record.beneficiary = beneficiary.address
        record.escrow = timelock.escrow_address(record.timelock)
        record.amount = 1000
        record.unlock_height = pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT
        record.refund_height = pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT + 100
        locks = qsc_pb2.TimelockSet()
        timelock.restore(locks, record)
        container = SimpleNamespace(
            block_number=pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT, timelock_set=locks,
            addresses_state={
                sender.address: SimpleNamespace(balance=10 ** 15),
                beneficiary.address: SimpleNamespace(balance=10 ** 15),
                bytes(record.escrow): SimpleNamespace(balance=1005),
            },
            current_dev_config=config.dev)
        claim = ClaimTimelockTransaction.create(beneficiary.pk, record.timelock, record)
        claim._data.nonce = 1
        claim.sign(beneficiary)
        self.assertTrue(claim._validate_extended(container))
        refund = RefundTimelockTransaction.create(sender.pk, record.timelock, record)
        refund._data.nonce = 1
        refund.sign(sender)
        refund_container = SimpleNamespace(**vars(container))
        refund_container.block_number = pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT + 100
        self.assertTrue(refund._validate_extended(refund_container))

    def test_underfunded_escrow_is_still_rejected(self):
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
        container = SimpleNamespace(block_number=150, timelock_set=locks,
                                    addresses_state={
                                        beneficiary.address: SimpleNamespace(balance=10 ** 15),
                                        bytes(record.escrow): SimpleNamespace(balance=999),
                                    },
                                    current_dev_config=config.dev)
        claim = ClaimTimelockTransaction.create(beneficiary.pk, record.timelock, record)
        claim._data.nonce = 1
        claim.sign(beneficiary)
        self.assertFalse(claim._validate_extended(container))


class TestDelegationRewardSplit(TestCase):
    def test_small_delegation_does_not_take_most_of_own_stake_reward(self):
        validator = pos.Validator('v', b'\x01' * 32, stake=101_000 * SHOR,
                                  own_stake=100_000 * SHOR)
        delegator = b'\x02' * 32
        dist = pos.attester_distribution(
            [validator], 1_000_000 * SHOR, lambda address: 0,
            min_stake=pos.MIN_STAKE_100K,
            delegators_lookup=lambda address: [(delegator, 1_000 * SHOR)],
            commission_bps=pos.DELEGATION_COMMISSION_BPS,
            height=pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT)
        paid = {bytes(address): amount for address, amount, _, _ in dist}
        validator_credit = paid[validator.address]
        delegator_credit = paid[delegator]
        self.assertGreater(validator_credit, delegator_credit * 50)


class TestZeroFeeProtocolSet(TestCase):
    def test_all_five_zero_fee_types_bypass_base_fee(self):
        block = SimpleNamespace(blockheader=SimpleNamespace(base_fee=1))
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        types = (
            SlashTransaction,
            PenalizeLivenessTransaction,
            RegisterValidatorTransaction,
            DeregisterValidatorTransaction,
            ReinstateValidatorTransaction,
        )
        for cls in types:
            tx = object.__new__(cls)
            self.assertTrue(is_zero_fee_protocol_transaction(tx), cls.__name__)
            self.assertTrue(ChainManager.transaction_meets_base_fee(block, tx), cls.__name__)
        self.assertIsNotNone(key)


class TestGovernanceWeight(TestCase):
    def test_exited_slashed_and_delegated_out_are_excluded(self):
        rule = qsc_pb2.ApprovalRule(kind='stake_weighted', threshold_num=2,
                                    threshold_den=3, min_stake=pos.MIN_STAKE_100K)
        entries = []
        stakes = {}
        outs = {}
        for index in range(4):
            address = bytes([index + 1]) * 64
            entry = qsc_pb2.ValidatorRegistryEntry(
                address=address, public_key=bytes([index + 20]) * 64,
                algorithm='ed25519', key_id='v%d' % index)
            entries.append(entry)
            stakes[address] = pos.MIN_STAKE_100K
        entries[0].deregistered_height = 4800
        entries[1].slashed = True
        outs[bytes(entries[2].address)] = pos.MIN_STAKE_100K
        registry = qsc_pb2.ValidatorRegistry(entries=entries)
        container = SimpleNamespace(
            block_number=pos.POLICY_APPROVAL_ACTIVATION_HEIGHT,
            stake_lookup=lambda address: stakes.get(bytes(address), 0),
            delegated_lookup=lambda address: 0,
            delegated_out_lookup=lambda address: outs.get(bytes(address), 0),
            addresses_state={})
        approved, total, counted, ignored = policy.approval_weight(
            container, registry, rule, b'digest', [])
        self.assertEqual(0, approved)
        self.assertEqual(pos.MIN_STAKE_100K, total)
        self.assertEqual(0, len(counted))


class TestIpClaimUntilExit(TestCase):
    def test_scheduled_exit_keeps_ip_until_effective_height(self):
        entry = qsc_pb2.ValidatorRegistryEntry(
            address=b'\x01' * 64, public_key=b'\x02' * 64,
            algorithm='ed25519', key_id='v0', ip=b'abcd',
            deregistered_height=500)
        registry = qsc_pb2.ValidatorRegistry(entries=[entry])
        self.assertIsNotNone(validator_registry.find_by_ip(registry, b'abcd', height=499))
        self.assertIsNone(validator_registry.find_by_ip(registry, b'abcd', height=500))
        registry.entries[0].slashed = True
        self.assertIsNotNone(validator_registry.find_by_ip(registry, b'abcd', height=1000))


class TestWithdrawAndSlashRevert(TestCase):
    class _Account:
        def __init__(self, balance=0, unbonding=0, height=0, staked=0):
            self.balance = balance
            self.unbonding_balance = unbonding
            self.unbonding_height = height
            self.staked_balance = staked
            self.nonce = 0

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

    def test_full_withdrawal_clears_stale_height_and_revert_restores_it(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        account = self._Account(balance=0, unbonding=1000, height=777)
        container = SimpleNamespace(
            addresses_state={key.address: account},
            paginated_tx_hash=Mock(),
            block_number=pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT,
            current_dev_config=config.dev)
        tx = WithdrawStakeTransaction.create(key.pk, 900, 100)
        tx._data.nonce = 1
        tx.sign(key)
        self.assertTrue(tx.apply(Mock(), container))
        self.assertEqual(0, account.unbonding_height)
        self.assertTrue(tx.revert(Mock(), container))
        self.assertEqual(777, account.unbonding_height)

    def test_slash_revert_restores_prior_slashed_height(self):
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        registry = validator_registry.registry_from_records([
            {'key_id': 'v0', 'algorithm': 'ml_dsa_44', 'public_key': key.pk.hex()}])
        registry.entries[0].slashed_height = 777
        account = self._Account(staked=10)
        container = SimpleNamespace(
            validator_registry=registry,
            addresses_state={key.address: account},
            delegation_book=qsc_pb2.DelegationBook(),
            paginated_tx_hash=Mock(), total_supply_delta=0,
            block_number=pos.REINSTATEMENT_ACTIVATION_HEIGHT + 10)
        tx = SlashTransaction.create(key.pk, 'ml_dsa_44', 100,
                                     b'\x11' * 32, b's1', b'\x22' * 32, b's2',
                                     10, 0, 0)
        self.assertTrue(tx.apply(Mock(), container))
        self.assertTrue(registry.entries[0].slashed)
        self.assertEqual(container.block_number, registry.entries[0].slashed_height)
        self.assertTrue(tx.revert(Mock(), container))
        self.assertFalse(registry.entries[0].slashed)
        self.assertEqual(777, registry.entries[0].slashed_height)


class TestOrderedBlockValidation(TestCase):
    def setUp(self):
        GenesisBlock.instance = None
        self.qsc_dir = set_qrl_dir('no_data')
        self.qsc_dir.__enter__()
        self.balance = set_default_balance_size(100000 * SHOR)
        self.balance.__enter__()
        self.state = State()
        self.chain = ChainManager(self.state)
        self.genesis = GenesisBlock()
        self.assertTrue(self.chain.load(self.genesis))

    def tearDown(self):
        self.balance.__exit__(None, None, None)
        self.qsc_dir.__exit__(None, None, None)
        GenesisBlock.instance = None

    def _block(self, transactions):
        block = Block.create(config.dev, 1, self.genesis.headerhash,
                             self.genesis.timestamp, list(transactions),
                             self.genesis.transactions[0].coinbase.addr_to,
                             None, None, base_fee=0)
        root = self.chain.compute_block_state_root(block)
        block.set_state_root(config.dev, root if root is not None else b'\x00' * 32)
        return block

    def test_two_sequential_nonces_and_recipient_spend_validate(self):
        sender = slhdsa.KeyPair.generate('ml_dsa_44')
        middle = slhdsa.KeyPair.generate('ml_dsa_44')
        target = slhdsa.KeyPair.generate('ml_dsa_44')
        first = TransferTransaction.create(addrs_to=[middle.address], amounts=[5000],
                                           message_data=None, fee=0,
                                           public_key=sender.pk)
        first._data.nonce = 1
        first.sign(sender)
        second = TransferTransaction.create(addrs_to=[target.address], amounts=[1000],
                                            message_data=None, fee=0,
                                            public_key=sender.pk)
        second._data.nonce = 2
        second.sign(sender)
        spend = TransferTransaction.create(addrs_to=[target.address], amounts=[700],
                                           message_data=None, fee=0,
                                           public_key=middle.pk)
        spend._data.nonce = 1
        spend.sign(middle)
        block = self._block([first, second, spend])
        with patch.object(self.chain, 'validate_block_proposer', return_value=True), \
                patch.object(self.chain, 'validate_coinbase_rewards', return_value=True):
            self.assertTrue(block.validate(self.chain, {}))

    def test_add_block_rejects_invalid_coinbase_economics(self):
        block = self._block([])
        with patch.object(Block, 'validate_admission', return_value=True), \
                patch.object(self.chain, 'validate_coinbase_rewards', return_value=False):
            self.assertFalse(self.chain.add_block(block))


class TestRegistryCacheKey(TestCase):
    def test_active_height_is_part_of_cache_key(self):
        chain = SimpleNamespace(
            get_validator_registry_at=lambda h: qsc_pb2.ValidatorRegistry(),
            get_delegation_book_at=lambda h: qsc_pb2.DelegationBook(),
            _validator_cache={})
        with patch('qsc.core.validator_registry.to_validators', return_value=[]) as convert:
            pos.validators_from_registry(chain, 10, active_height=10)
            pos.validators_from_registry(chain, 10, active_height=11)
            self.assertEqual(2, convert.call_count)


class TestSlhTransferBinding(TestCase):
    def _module(self):
        path = os.path.join(os.path.dirname(__file__), '..', '..', 'tools', 'slh_transfer.py')
        spec = importlib.util.spec_from_file_location('slh_transfer_audit11', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_server_hash_is_not_trusted_over_transaction_fields(self):
        module = self._module()
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        recipient = slhdsa.KeyPair.generate('ml_dsa_44')
        amount = 12345
        fee = 7
        tx = TransferTransaction.create(addrs_to=[recipient.address], amounts=[amount],
                                       message_data=None, fee=fee, public_key=key.pk)
        tx._data.nonce = 4
        tx._data.transaction_hash = tx.generate_txhash()
        with patch('qsc.core.chainid.signing_chain_id', return_value=b'cid'):
            digest = module._local_transfer_digest(
                tx, recipient.address.hex(), amount, fee, key.pk.hex())
            self.assertEqual(tx.get_signable_hash(b'cid'), digest)
            with self.assertRaises(SystemExit):
                module._local_transfer_digest(
                    tx, recipient.address.hex(), amount + 1, fee, key.pk.hex())


class TestGenesisValidation(TestCase):
    def test_packaged_genesis_passes_and_tampered_merkle_fails(self):
        GenesisBlock.instance = None
        genesis = GenesisBlock()
        self.assertTrue(validate_genesis_transactions(genesis))
        forged = Block.deserialize(genesis.serialize())
        forged.blockheader._data.merkle_root = b'\x99' * 32
        self.assertFalse(validate_genesis_transactions(forged))
        GenesisBlock.instance = None


class TestPublicApiRateAndReject(TestCase):
    def test_heavy_endpoints_use_the_block_rate_limiter(self):
        from qsc.services.PublicAPIService import PublicAPIService
        node = Mock()
        node.get_transaction.return_value = None
        node.get_unconfirmed_transaction.return_value = None
        node.get_block_from_hash.return_value = None
        service = PublicAPIService(node)
        context = Mock()
        context.peer.return_value = '127.0.0.1:1'
        previous = config.user.public_api_block_rate_limit
        config.user.public_api_block_rate_limit = 1
        self.addCleanup(setattr, config.user, 'public_api_block_rate_limit', previous)
        service.GetObject(qsc_pb2.GetObjectReq(query=b'x'), context)
        service.GetObject(qsc_pb2.GetObjectReq(query=b'x'), context)
        context.set_code.assert_called_with(grpc.StatusCode.RESOURCE_EXHAUSTED)

    def test_push_reports_pool_rejection(self):
        from qsc.services.PublicAPIService import PublicAPIService
        node = Mock()
        node.submit_send_tx.return_value = False
        service = PublicAPIService(node)
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = TransferTransaction.create(addrs_to=[key.address], amounts=[1],
                                       message_data=None, fee=0, public_key=key.pk)
        tx._data.nonce = 1
        tx.sign(key)
        context = Mock()
        context.peer.return_value = '127.0.0.1:1'
        resp = service.PushTransaction(
            qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata), context)
        self.assertEqual(qsc_pb2.PushTransactionResp.ERROR, resp.error_code)


class TestSecurityEmptyHosts(TestCase):
    def test_empty_wallet_host_and_remote_proxy_are_refused(self):
        cfg = SimpleNamespace(admin_api_enabled=False, mining_api_enabled=False,
                              debug_api_enabled=False, public_api_enabled=False,
                              wallet_api_host='', wallet_api_tls_cert='',
                              wallet_api_tls_key='', wallet_api_auth_token='',
                              grpc_proxy_host='0.0.0.0')
        violations = validate_api_security(cfg)
        self.assertTrue(any('wallet API' in item for item in violations))
        self.assertTrue(any('proxy' in item for item in violations))



class TestFastSyncCertificateBody(TestCase):
    def test_certificate_digest_mismatch_is_rejected(self):
        from qsc.core.checkpoints import CheckpointError, validate_block_body
        GenesisBlock.instance = None
        try:
            genesis = GenesisBlock()
            block = Block.create(config.dev, 2, genesis.headerhash, genesis.timestamp,
                                 [], genesis.transactions[0].coinbase.addr_to,
                                 None, None, base_fee=0)
            block.blockheader._data.certificate_digest = b'\x11' * 32
            block.pbdata.pos_certificate = b'garbage'
            with self.assertRaises(CheckpointError):
                validate_block_body(block)
        finally:
            GenesisBlock.instance = None
