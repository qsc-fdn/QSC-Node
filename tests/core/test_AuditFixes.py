# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Regression tests for the December 2026 security audit findings."""
import hashlib
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import config, finality, pos, validator_registry
from qsc.core.Block import Block
from qsc.core.ChainManager import ChainManager
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.State import State
from qsc.core.StateMigration import migration_steps
from qsc.core.misc.logger import RedactionFilter
from qsc.core.txs.PenalizeLivenessTransaction import PenalizeLivenessTransaction
from qsc.core.security import validate_api_security
from qsc.generated import qsc_pb2
from tests.misc.helper import get_alice_key, set_qsc_dir


def _cfg(**kwargs):
    base = dict(admin_api_enabled=False, admin_api_host='127.0.0.1',
                admin_api_tls_cert='', admin_api_tls_key='',
                admin_api_auth_token='', admin_api_port=1,
                debug_api_enabled=False, debug_api_host='127.0.0.1',
                debug_api_tls_cert='', debug_api_tls_key='',
                debug_api_auth_token='', debug_api_port=1,
                mining_api_enabled=False, mining_api_host='127.0.0.1',
                public_api_enabled=False, public_api_host='127.0.0.1',
                public_api_tls_cert='', public_api_tls_key='',
                wallet_api_host='127.0.0.1', wallet_api_tls_cert='',
                wallet_api_tls_key='', wallet_api_auth_token='')
    base.update(kwargs)
    return SimpleNamespace(**base)


class TestApiSecurity(TestCase):
    """H-01: a local gRPC surface fails closed off loopback."""

    def test_loopback_admin_needs_nothing(self):
        self.assertEqual([], validate_api_security(_cfg(admin_api_enabled=True)))

    def test_non_loopback_admin_without_tls_is_refused(self):
        violations = validate_api_security(_cfg(admin_api_enabled=True,
                                                admin_api_host='0.0.0.0'))
        self.assertTrue(any('admin API' in item for item in violations))

    def test_non_loopback_admin_with_tls_and_token_is_allowed(self):
        self.assertEqual([], validate_api_security(_cfg(
            admin_api_enabled=True, admin_api_host='0.0.0.0',
            admin_api_tls_cert='/tmp/cert.pem', admin_api_tls_key='/tmp/key.pem',
            admin_api_auth_token='secret')))

    def test_non_loopback_admin_with_tls_without_token_is_refused(self):
        violations = validate_api_security(_cfg(
            admin_api_enabled=True, admin_api_host='0.0.0.0',
            admin_api_tls_cert='/tmp/cert.pem', admin_api_tls_key='/tmp/key.pem'))
        self.assertTrue(any('token' in item for item in violations))

    def test_non_loopback_wallet_without_tls_is_refused(self):
        violations = validate_api_security(_cfg(wallet_api_host='10.0.0.5'))
        self.assertTrue(any('wallet API' in item for item in violations))

    def test_lab_override_allows_insecure(self):
        self.assertEqual([], validate_api_security(
            _cfg(admin_api_enabled=True, admin_api_host='0.0.0.0'),
            allow_insecure=True))


class TestSignatureBudget(TestCase):
    """H-03: a block cannot force unbounded signature verification."""

    def test_budget_activation_is_the_audit_fork(self):
        self.assertEqual(pos.AUDIT_FIX_ACTIVATION_HEIGHT,
                         pos.SIGNATURE_BUDGET_ACTIVATION_HEIGHT)
        self.assertEqual(8192, pos.MAX_BLOCK_SIGNATURE_CHECKS)

    def test_coinbase_is_not_counted(self):
        coinbase = qsc_pb2.Transaction()
        coinbase.coinbase.addr_to = b'\x01' * 32
        block = SimpleNamespace(transactions=[coinbase])
        self.assertEqual(0, Block.signature_checks(block))

    def test_each_envelope_is_one_check(self):
        coinbase = qsc_pb2.Transaction()
        coinbase.coinbase.addr_to = b'\x01' * 32
        transfer = qsc_pb2.Transaction()
        transfer.transfer.addrs_to.append(b'\x02' * 32)
        block = SimpleNamespace(transactions=[coinbase, transfer, transfer])
        self.assertEqual(2, Block.signature_checks(block))


class TestSlashReporterReward(TestCase):
    """M-02: publishing good evidence pays a capped share of the burn."""

    def test_no_reward_before_activation(self):
        self.assertEqual(0, pos.slash_reporter_reward(10 ** 12,
                                                      pos.SLASH_REPORTER_ACTIVATION_HEIGHT - 1))

    def test_reward_is_a_share_capped_below_the_burn(self):
        burned = pos.MIN_STAKE
        reward = pos.slash_reporter_reward(burned, pos.SLASH_REPORTER_ACTIVATION_HEIGHT)
        self.assertGreater(reward, 0)
        self.assertLessEqual(reward, pos.SLASH_REPORTER_REWARD_CAP)
        self.assertLess(reward, burned)

    def test_the_cap_binds_on_a_large_burn(self):
        self.assertEqual(pos.SLASH_REPORTER_REWARD_CAP,
                         pos.slash_reporter_reward(10 ** 15,
                                                   pos.SLASH_REPORTER_ACTIVATION_HEIGHT))

    def test_apply_pays_the_reporter_from_the_burn(self):
        from qsc.core.txs.SlashTransaction import SlashTransaction
        from qsc.crypto import slhdsa

        key = slhdsa.KeyPair.generate('ml_dsa_44')
        reporter = b'\x03' * 32
        burned = pos.MIN_STAKE
        height = pos.SLASH_REPORTER_ACTIVATION_HEIGHT
        tx = SlashTransaction.create(key.pk, 'ml_dsa_44', 1,
                                     b'\x01' * 32, b'sig-a',
                                     b'\x02' * 32, b'sig-b',
                                     burned, 0, 0, reporter=reporter)
        offender_state = SimpleNamespace(
            staked_balance=burned, unbonding_balance=0,
            update_staked_balance=Mock(), update_unbonding_balance=Mock(),
            set_unbonding_height=Mock())
        reporter_state = Mock()
        container = Mock()
        container.addresses_state = {tx.addr_from: offender_state, reporter: reporter_state}
        container.block_number = height
        container.delegation_book = {}
        container.total_supply_delta = 0
        with patch('qsc.core.txs.SlashTransaction.mark_slashed'), \
                patch('qsc.core.txs.SlashTransaction.delegation.drop_delegator'), \
                patch('qsc.core.txs.SlashTransaction.delegation.drop_validator'):
            self.assertTrue(tx.apply(Mock(), container))

        reward = pos.slash_reporter_reward(burned, height)
        reporter_state.update_balance.assert_called_once_with(container, reward)
        self.assertEqual(-(burned - reward), container.total_supply_delta)


class TestMigrationV4(TestCase):
    """L-03: state version 4 has an explicit step."""

    def test_version_four_is_registered(self):
        targets = [step.target_version for step in migration_steps()]
        self.assertIn(4, targets)


class TestLogRedaction(TestCase):
    """L-07: redaction masks peer addresses and hashes."""

    def test_ip_and_hash_are_masked(self):
        record = Mock()
        record.getMessage.return_value = ('peer 203.0.113.9 sent ' + 'a' * 64)
        self.assertTrue(RedactionFilter().filter(record))
        self.assertIn('<redacted-ip>', record.msg)
        self.assertIn('<redacted-hash>', record.msg)
        self.assertNotIn('203.0.113.9', record.msg)


class TestAdmissionByDefault(TestCase):
    """M-01: add_block checks the header even when the caller did not."""

    def test_unsigned_block_is_refused_by_default(self):
        GenesisBlock.instance = None
        try:
            with set_qsc_dir('no_data'):
                chain_manager = ChainManager(State())
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))
                alice = get_alice_key(4)
                block = Block.create(config.dev, 1, genesis.headerhash,
                                     genesis.timestamp, [], alice.address, None, None)
                block.set_state_root(config.dev,
                                     chain_manager.compute_block_state_root(block))
                self.assertFalse(chain_manager.add_block(block))
                self.assertEqual(0, chain_manager.height)
        finally:
            GenesisBlock.instance = None


class TestDelegatedWeightOnce(TestCase):
    """R-01: one coin counts in one place, not in two."""

    def test_old_rule_adds_the_incoming_stake_to_the_own_stake(self):
        below = pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT - 1
        self.assertEqual(1500, pos.delegated_weight(1000, 500, 400, below))

    def test_new_rule_removes_the_principal_delegated_out(self):
        height = pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT
        self.assertEqual(1100, pos.delegated_weight(1000, 500, 400, height))

    def test_a_delegator_that_owns_nothing_has_no_weight(self):
        height = pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT
        self.assertEqual(0, pos.delegated_weight(100, 0, 500, height))

    def _registry(self):
        registry = qsc_pb2.ValidatorRegistry()
        entry = registry.entries.add()
        entry.address = b'\x01' * 32
        entry.key_id = 'k1'
        entry.public_key = b'\x02' * 32
        entry.algorithm = 'ml_dsa_44'
        return registry

    def test_a_bonded_delegator_cannot_count_the_same_coin_twice(self):
        kwargs = dict(min_stake=pos.MIN_STAKE,
                      staked_lookup=lambda h, a: pos.MIN_STAKE,
                      delegated_lookup=lambda a: pos.MIN_STAKE // 2,
                      delegated_out_lookup=lambda a: pos.MIN_STAKE)
        old = validator_registry.to_validators(
            self._registry(), Mock(),
            pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT - 1, **kwargs)
        new = validator_registry.to_validators(
            self._registry(), Mock(),
            pos.DELEGATED_WEIGHT_ACTIVATION_HEIGHT, **kwargs)
        self.assertEqual(pos.MIN_STAKE + pos.MIN_STAKE // 2, old[0].stake)
        self.assertEqual([], new)


class TestCommittedForkChoice(TestCase):
    """R-02: fork choice reads committed certificates, not local votes."""

    def test_votes_come_from_the_certificate_in_the_block(self):
        parent = b'\x01' * 32
        header = b'\x02' * 32
        cert = finality.encode_certificate({
            'height': 4, 'headerhash': parent,
            'signers': [{'key_id': 'k1', 'signature': b's'}]})
        block = SimpleNamespace(block_number=5, prev_headerhash=parent,
                                finality_certificate=lambda: (cert, None))
        manager = ChainManager.__new__(ChainManager)
        manager.get_block = lambda h: block if bytes(h) == header else None
        self.assertEqual({'k1': (4, parent)},
                         manager._committed_votes({header: parent}))

    def test_a_local_vote_does_not_decide_the_head(self):
        root, left, right = b'root', b'left', b'right'
        blocks = {root: b'', left: root, right: root}
        validators = {'k1': pos.Validator('k1', b'\x01' * 32, 1000)}
        local = pos.PoSState()
        local.latest_votes['k1'] = (0, right)
        self.assertEqual(right, local.head(validators, blocks))
        self.assertEqual(left, pos.ghost_head(validators, blocks, {'k1': (0, left)}))


class _FakeChain:
    def __init__(self, blocks, canonical=None):
        self.blocks = {bytes(key): value for key, value in blocks.items()}
        self.canonical = dict(canonical or {})

    def get_block(self, headerhash):
        return self.blocks.get(bytes(headerhash))

    def get_block_by_number(self, number):
        return self.canonical.get(int(number))


def _branch_chain(first=0, last=291):
    blocks, canonical = {}, {}
    previous = b''
    for number in range(last + 1):
        headerhash = hashlib.sha256(b'branch-%d' % number).digest()
        block = SimpleNamespace(headerhash=headerhash,
                                prev_headerhash=previous,
                                block_number=number)
        if number >= first:
            blocks[headerhash] = block
            canonical[number] = block
        previous = headerhash
    return blocks, canonical, block


class TestEpochSeedWalk(TestCase):
    """R-03: the seed walk covers the full gap and stays on the branch."""

    def _tip(self, last=1731, first=0):
        blocks, canonical, tip = _branch_chain(first=first, last=last)
        canonical[1440] = SimpleNamespace(headerhash=b'\x09' * 32,
                                          prev_headerhash=b'', block_number=1440)
        return _FakeChain(blocks, canonical), blocks, tip

    def test_the_walk_reaches_an_anchor_more_than_an_epoch_back(self):
        chain, blocks, tip = self._tip()
        seed = pos.epoch_seed_for(chain, 1732, tip.headerhash)
        from qsc.crypto.misc import sha256
        anchor = blocks[hashlib.sha256(b'branch-1440').digest()]
        expected = sha256(pos.EPOCH_SEED_DOMAIN + (1440).to_bytes(8, 'big') +
                          anchor.headerhash)
        self.assertEqual(expected, seed)

    def test_no_canonical_fallback_when_the_branch_cannot_reach_the_anchor(self):
        chain, _, tip = self._tip(first=1443)
        self.assertEqual(b'', pos.epoch_seed_for(chain, 1732, tip.headerhash))

    def test_below_the_fork_the_old_canonical_fallback_stays(self):
        blocks, canonical, tip = _branch_chain(last=291)
        canonical[0] = SimpleNamespace(headerhash=b'\x09' * 32,
                                       prev_headerhash=b'', block_number=0)
        chain = _FakeChain(blocks, canonical)
        from qsc.crypto.misc import sha256
        expected = sha256(pos.EPOCH_SEED_DOMAIN + (0).to_bytes(8, 'big') +
                          canonical[0].headerhash)
        self.assertEqual(expected, pos.epoch_seed_for(chain, 292, tip.headerhash))

    def test_the_attester_anchor_is_read_along_the_branch(self):
        chain, _, tip = self._tip()
        manager = ChainManager.__new__(ChainManager)
        manager.get_block = chain.get_block
        manager.get_block_by_number = chain.get_block_by_number
        anchor = manager._attester_draw_state_hash(1440, b'fallback', tip.headerhash)
        branch_anchor = hashlib.sha256(b'branch-1440').digest()
        self.assertEqual(branch_anchor, anchor)


class TestAttesterTierCost(TestCase):
    """R-04: a free slot costs stake and never stakes itself."""

    def test_the_attester_stake_is_smaller_than_the_bond(self):
        self.assertGreater(pos.ATTESTER_MIN_STAKE, 0)
        self.assertLess(pos.ATTESTER_MIN_STAKE, pos.MIN_STAKE)

    def test_an_attester_reward_does_not_auto_stake_after_activation(self):
        address = b'\x04' * 32
        share = 20 * 10 ** 9
        pending = 990 * 10 ** 9
        old = pos.attester_only_distribution(
            [address], share, pending_lookup=lambda a: pending,
            min_stake=pos.MIN_STAKE, height=pos.ATTESTER_REWARD_ACTIVATION_HEIGHT - 1)
        new = pos.attester_only_distribution(
            [address], share, pending_lookup=lambda a: pending,
            min_stake=pos.MIN_STAKE, height=pos.ATTESTER_REWARD_ACTIVATION_HEIGHT)
        self.assertEqual((address, share, 0, pending + share), old[0])
        self.assertEqual((address, share, share, 0), new[0])

    def test_a_key_below_the_attester_stake_is_not_drawn(self):
        registry = qsc_pb2.ValidatorRegistry()
        entry = registry.entries.add()
        entry.address = b'\x01' * 32
        entry.key_id = 'k1'
        entry.public_key = b'\x02' * 32
        entry.algorithm = 'ml_dsa_44'
        manager = ChainManager.__new__(ChainManager)
        manager.get_validator_registry_at_hash = lambda h: registry
        manager.get_staked_balance_at_hash = lambda h, a: pos.ATTESTER_MIN_STAKE - 1
        below = manager.eligible_attesters(
            b'\x00' * 32, pos.ATTESTER_REWARD_ACTIVATION_HEIGHT - 1)
        at = manager.eligible_attesters(
            b'\x00' * 32, pos.ATTESTER_REWARD_ACTIVATION_HEIGHT)
        self.assertEqual({'k1'}, below)
        self.assertEqual(set(), at)

    def test_the_free_join_fork_lets_an_empty_key_join_and_be_drawn(self):
        self.assertTrue(pos.attester_stake_required(
            pos.ATTESTER_REWARD_ACTIVATION_HEIGHT))
        self.assertTrue(pos.attester_stake_required(
            pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT - 1))
        self.assertFalse(pos.attester_stake_required(
            pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT))
        self.assertGreater(pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT,
                           pos.ATTESTER_REWARD_ACTIVATION_HEIGHT)
        registry = qsc_pb2.ValidatorRegistry()
        entry = registry.entries.add()
        entry.address = b'\x01' * 32
        entry.key_id = 'k1'
        entry.public_key = b'\x02' * 32
        entry.algorithm = 'ml_dsa_44'
        manager = ChainManager.__new__(ChainManager)
        manager.get_validator_registry_at_hash = lambda h: registry
        manager.get_staked_balance_at_hash = lambda h, a: 0
        before = manager.eligible_attesters(
            b'\x00' * 32, pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT - 1)
        after = manager.eligible_attesters(
            b'\x00' * 32, pos.ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT)
        self.assertEqual(set(), before)
        self.assertEqual({'k1'}, after)


class TestSignatureBudgetCountsSignatures(TestCase):
    """R-06: a slash verifies two signatures, so it costs two checks."""

    def test_a_slash_counts_two_checks(self):
        coinbase = qsc_pb2.Transaction()
        coinbase.coinbase.addr_to = b'\x01' * 32
        slash = qsc_pb2.Transaction()
        slash.slash.height = 1
        transfer = qsc_pb2.Transaction()
        transfer.transfer.addrs_to.append(b'\x02' * 32)
        block = SimpleNamespace(transactions=[coinbase, slash, transfer])
        self.assertEqual(3, Block.signature_checks(block))


class TestLivenessReporterReward(TestCase):
    """R-05: reporting a missed slot pays a capped share of the charge."""

    def test_no_reward_before_activation(self):
        self.assertEqual(0, pos.liveness_reporter_reward(
            pos.MIN_STAKE, pos.LIVENESS_REPORTER_ACTIVATION_HEIGHT - 1))

    def test_the_reward_is_a_share_of_the_charge_with_a_cap(self):
        height = pos.LIVENESS_REPORTER_ACTIVATION_HEIGHT
        reward = pos.liveness_reporter_reward(pos.MIN_STAKE, height)
        self.assertGreater(reward, 0)
        self.assertLess(reward, pos.MIN_STAKE)
        self.assertEqual(pos.LIVENESS_REPORTER_REWARD_CAP,
                         pos.liveness_reporter_reward(10 ** 15, height))

    def test_a_reporter_that_is_the_offender_is_refused(self):
        from qsc.crypto import slhdsa
        from qsc.crypto.misc import address_from_pk
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        address = address_from_pk(key.pk)
        with self.assertRaises(ValueError):
            PenalizeLivenessTransaction.create(
                key.pk, address, 1, 0, pos.MIN_STAKE // 10, 0, reporter=address)

    def test_apply_pays_the_reporter_from_the_charge(self):
        from qsc.crypto import slhdsa
        from qsc.crypto.misc import address_from_pk
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        reporter = address_from_pk(key.pk)
        offender = b'\x05' * len(reporter)
        charge = pos.MIN_STAKE
        height = pos.LIVENESS_REPORTER_ACTIVATION_HEIGHT
        tx = PenalizeLivenessTransaction.create(
            key.pk, offender, 1, 0, charge, 0, reporter=reporter)
        offender_state = Mock()
        offender_state.staked_balance = 0
        offender_state.unbonding_balance = charge
        reporter_state = Mock()
        container = Mock()
        container.addresses_state = {reporter: reporter_state, offender: offender_state}
        container.block_number = height
        container.total_supply_delta = 0
        with patch('qsc.core.txs.PenalizeLivenessTransaction.mark_penalized'):
            self.assertTrue(tx.apply(Mock(), container))
        reward = pos.liveness_reporter_reward(charge, height)
        reporter_state.update_balance.assert_called_once_with(container, reward)
        self.assertEqual(-(charge - reward), container.total_supply_delta)


class _StakeAccount:
    """Address state with a real staked balance, for a charge's apply/revert."""

    def __init__(self, staked=0, balance=0, unbonding=0):
        self.staked_balance = int(staked)
        self.unbonding_balance = int(unbonding)
        self.balance = int(balance)
        self.unbonding_height = 0

    def update_staked_balance(self, amount, subtract=False):
        self.staked_balance += -int(amount) if subtract else int(amount)

    def update_unbonding_balance(self, amount, subtract=False):
        self.unbonding_balance += -int(amount) if subtract else int(amount)

    def update_balance(self, container, amount, subtract=False):
        self.balance += -int(amount) if subtract else int(amount)

    def increase_nonce(self):
        pass

    def decrease_nonce(self):
        pass


class TestLivenessChargeCutsTheBook(TestCase):
    """B-01: a charge never leaves weight behind coin it burned."""

    def _setup(self, block_number=None):
        from qsc.core import delegation
        from qsc.core.validator_registry import registry_from_records
        from qsc.crypto import slhdsa

        per_miss = int(pos.LIVENESS_PENALTY_PER_MISS)
        reporter = slhdsa.KeyPair.generate('ml_dsa_44')
        offender = slhdsa.KeyPair.generate('ml_dsa_44')
        backed = slhdsa.KeyPair.generate('ml_dsa_44')
        registry = registry_from_records([
            {'key_id': 'v0', 'algorithm': 'ml_dsa_44', 'public_key': offender.pk.hex()},
            {'key_id': 'v1', 'algorithm': 'ml_dsa_44', 'public_key': backed.pk.hex()}])
        book = qsc_pb2.DelegationBook()
        # Two entries of one miss each; the charge burns one miss, so the cut
        # takes one whole entry.
        delegation.add(book, offender.address, backed.address, per_miss)
        delegation.add(book, offender.address, b'\x07' * 32, per_miss)
        account = _StakeAccount(staked=2 * per_miss)
        container = Mock()
        container.block_number = (int(pos.DELEGATION_TRIM_ACTIVATION_HEIGHT)
                                  if block_number is None else int(block_number))
        container.validator_registry = registry
        container.delegation_book = book
        container.parent_headerhash = b'\x11' * 32
        container.liveness_lookup = lambda _address: 1
        container.paginated_tx_hash = Mock()
        container.total_supply_delta = 0
        container.addresses_state = {offender.address: account,
                                     reporter.address: _StakeAccount()}
        return reporter, offender, backed, book, container, account, per_miss

    def test_the_cut_takes_entries_in_validator_order(self):
        from qsc.core import delegation

        book = qsc_pb2.DelegationBook()
        delegation.add(book, b'\x01' * 32, b'\x03' * 32, 5)
        delegation.add(book, b'\x01' * 32, b'\x02' * 32, 5)
        self.assertEqual([(b'\x02' * 32, 3)],
                         delegation.trim_plan(book, b'\x01' * 32, 7))
        self.assertEqual([], delegation.trim_plan(book, b'\x01' * 32, 10))

    def test_a_charge_states_the_cut_it_takes(self):
        reporter, offender, backed, book, container, _account, per_miss = self._setup()
        first = sorted([backed.address, b'\x07' * 32])[0]
        tx = PenalizeLivenessTransaction.create(
            reporter.pk, offender.address, 1, per_miss, 0, 0)
        self.assertFalse(tx._validate_extended(container))

        tx = PenalizeLivenessTransaction.create(
            reporter.pk, offender.address, 1, per_miss, 0, 0,
            reduced_delegations=[(first, per_miss)])
        self.assertTrue(tx._validate_extended(container))

        tx = PenalizeLivenessTransaction.create(
            reporter.pk, offender.address, 1, per_miss, 0, 0,
            reduced_delegations=[(first, per_miss - 1)])
        self.assertFalse(tx._validate_extended(container))

    def test_before_the_fork_no_cut_is_taken_or_required(self):
        reporter, offender, _backed, book, container, _account, per_miss = self._setup(
            block_number=pos.DELEGATION_TRIM_ACTIVATION_HEIGHT - 1)
        tx = PenalizeLivenessTransaction.create(
            reporter.pk, offender.address, 1, per_miss, 0, 0)
        self.assertTrue(tx._validate_extended(container))

    def test_apply_cuts_the_book_and_revert_restores_it(self):
        from qsc.core import delegation

        reporter, offender, backed, book, container, account, per_miss = self._setup()
        first = sorted([backed.address, b'\x07' * 32])[0]
        tx = PenalizeLivenessTransaction.create(
            reporter.pk, offender.address, 1, per_miss, 0, 0,
            reduced_delegations=[(first, per_miss)])
        with patch('qsc.core.txs.PenalizeLivenessTransaction.mark_penalized'):
            self.assertTrue(tx.apply(Mock(), container))
        self.assertEqual(per_miss, delegation.delegated_out(book, offender.address))
        self.assertEqual(per_miss, account.staked_balance)

        with patch('qsc.core.txs.PenalizeLivenessTransaction.mark_penalized'):
            self.assertTrue(tx.revert(Mock(), container))
        self.assertEqual(2 * per_miss, delegation.delegated_out(book, offender.address))
        self.assertEqual(2 * per_miss, account.staked_balance)


class TestDelegationBookCannotBeFilled(TestCase):
    """B-02: a delegation costs real coin, and a slashed key frees its slots."""

    def _validator(self):
        from qsc.core.validator_registry import registry_from_records
        from qsc.crypto import slhdsa

        key = slhdsa.KeyPair.generate('ml_dsa_44')
        registry = registry_from_records([{'key_id': 'v0', 'algorithm': 'ml_dsa_44',
                                           'public_key': key.pk.hex()}])
        return key, registry

    def test_a_dust_delegation_is_refused_from_the_fork(self):
        from qsc.crypto import slhdsa
        from qsc.core.txs.DelegateTransaction import DelegateTransaction

        validator, registry = self._validator()
        delegator = slhdsa.KeyPair.generate('ml_dsa_44')
        account = Mock(balance=10 ** 15)
        container = Mock(block_number=pos.MIN_DELEGATION_ACTIVATION_HEIGHT - 1)
        container.validator_registry = registry
        container.delegation_book = qsc_pb2.DelegationBook()

        dust = DelegateTransaction.create(delegator.pk, validator.address, 1, 0)
        container.addresses_state = {dust.addr_from: account}
        self.assertTrue(dust._validate_extended(container))

        container.block_number = pos.MIN_DELEGATION_ACTIVATION_HEIGHT
        self.assertFalse(dust._validate_extended(container))

        enough = DelegateTransaction.create(delegator.pk, validator.address,
                                            pos.MIN_DELEGATION, 0)
        container.addresses_state = {enough.addr_from: account}
        self.assertTrue(enough._validate_extended(container))

    def test_a_slash_frees_the_slots_aimed_at_the_key(self):
        from qsc.core import delegation
        from qsc.core.txs.SlashTransaction import SlashTransaction

        key, registry = self._validator()
        delegator = b'\x09' * len(key.address)
        book = qsc_pb2.DelegationBook()
        delegation.add(book, delegator, key.address, 500)
        staked = 10 ** 13
        tx = SlashTransaction.create(key.pk, 'ml_dsa_44', 1000, b'\x11' * 32, b'sig1',
                                     b'\x22' * 32, b'sig2', staked, 0, 0, 0)
        account = Mock(staked_balance=staked, unbonding_balance=0, unbonding_height=0)
        container = Mock(validator_registry=registry, delegation_book=book,
                         addresses_state={tx.addr_from: account},
                         paginated_tx_hash=Mock(), total_supply_delta=0,
                         current_dev_config=Mock(stake_activation_height=0),
                         block_number=pos.DELEGATION_TRIM_ACTIVATION_HEIGHT)

        # The backing entry must be stated, or the revert cannot restore it.
        self.assertFalse(tx._validate_extended(container))
        carried = tx._data.slash.dropped_delegations.add()
        carried.delegator = delegator
        carried.validator = key.address
        carried.amount = 500
        self.assertTrue(tx._validate_extended(container))

        self.assertTrue(tx.apply(Mock(), container))
        self.assertEqual(0, delegation.delegated_in(book, key.address))
        self.assertTrue(tx.revert(Mock(), container))
        self.assertEqual(500, delegation.delegated_in(book, key.address))

    def test_before_the_fork_a_slash_keeps_the_backing_entries(self):
        from qsc.core import delegation
        from qsc.core.txs.SlashTransaction import SlashTransaction

        key, registry = self._validator()
        delegator = b'\x09' * len(key.address)
        book = qsc_pb2.DelegationBook()
        delegation.add(book, delegator, key.address, 500)
        staked = 10 ** 13
        tx = SlashTransaction.create(key.pk, 'ml_dsa_44', 1000, b'\x11' * 32, b'sig1',
                                     b'\x22' * 32, b'sig2', staked, 0, 0, 0)
        account = Mock(staked_balance=staked, unbonding_balance=0, unbonding_height=0)
        container = Mock(validator_registry=registry, delegation_book=book,
                         addresses_state={tx.addr_from: account},
                         paginated_tx_hash=Mock(), total_supply_delta=0,
                         current_dev_config=Mock(stake_activation_height=0),
                         block_number=pos.DELEGATION_TRIM_ACTIVATION_HEIGHT - 1)
        self.assertTrue(tx._validate_extended(container))
        self.assertTrue(tx.apply(Mock(), container))
        self.assertEqual(500, delegation.delegated_in(book, key.address))


class _ManagerHarness(object):
    """Enough of a ChainManager to call the committed-state readers."""

    _committed_account = ChainManager._committed_account

    def __init__(self, tree, roots):
        import threading
        self.lock = threading.RLock()
        self._state_tree = tree
        self._blocks = {name: SimpleNamespace(blockheader=SimpleNamespace(state_root=root))
                        for name, root in roots.items()}

    def get_block(self, headerhash):
        return self._blocks.get(bytes(headerhash))


class TestOneProofPerAccount(TestCase):
    """P-01: the stake read and the pending read share one proof."""

    def test_stake_and_pending_come_from_one_proof(self):
        from qsc.core import state_commitment as sc
        from qsc.core.OptimizedAddressState import OptimizedAddressState
        from qsc.core.state_tree import ContentAddressedStateTree, address_key

        with set_qsc_dir('no_data'):
            state = State()
            address = b'\x33' * 64
            account = OptimizedAddressState.get_default(address)
            account.pbdata.staked_balance = 5 * pos.MIN_STAKE
            account.pbdata.pending_reward = 1234
            state._db.put_raw(address, account.pbdata.SerializeToString())

            tree = ContentAddressedStateTree(state._db)
            tree.update(address_key(address), sc.account_value_db(state._db, address, account))
            root = tree.root

            manager = _ManagerHarness(tree, {b'part': root})
            calls = []
            original = tree.prove_at

            def counted(state_root, key):
                calls.append(bytes(key))
                return original(state_root, key)

            tree.prove_at = counted
            self.assertEqual(5 * pos.MIN_STAKE,
                             ChainManager.get_staked_balance_at_hash(manager, b'part', address))
            self.assertEqual(1234,
                             ChainManager.get_pending_reward_at_hash(manager, b'part', address))
            # The second read is a cache hit: one proof for the pair, however
            # many times a block asks.
            self.assertEqual(1, len(calls))
            ChainManager.get_staked_balance_at_hash(manager, b'part', address)
            self.assertEqual(1, len(calls))

    def test_a_commit_keeps_the_node_cache_inside_its_bound(self):
        from qsc.core.state_tree import ContentAddressedStateTree

        with set_qsc_dir('no_data'):
            state = State()
            tree = ContentAddressedStateTree(state._db, root=None)
            tree.CACHE_LIMIT = 32
            tree.begin()
            for index in range(40):
                tree.update(bytes([index]) * 32, b'value')
            self.assertLessEqual(len(tree._nodes), 32)
            self.assertLessEqual(len(tree._leaves), 32)


class TestJustificationWork(TestCase):
    """P-02: a vote scores its own set, and old sets are dropped."""

    def _validators(self):
        return {'a': pos.Validator('a', b'\x01' * 32, 100),
                'b': pos.Validator('b', b'\x02' * 32, 300),
                'c': pos.Validator('c', b'\x03' * 32, 200)}

    def _vote(self, state, validator, height):
        state.add_attestation(validator, height, bytes([height]) * 32,
                              b'sig', b'pk', 'ml_dsa_44', b'chain', skip_verify=True)

    def test_a_late_vote_still_justifies(self):
        validators = self._validators()
        state = pos.PoSState()
        self._vote(state, validators['a'], 5)
        state.attempt_justify(validators)
        self.assertNotIn(5, state.justified_heights)

        self._vote(state, validators['b'], 5)
        state.attempt_justify(validators)
        self.assertIn(5, state.justified_heights)

    def test_a_smaller_total_rechecks_older_sets(self):
        validators = self._validators()
        state = pos.PoSState()
        self._vote(state, validators['b'], 7)
        state.attempt_justify(validators)
        self.assertNotIn(7, state.justified_heights)
        # The total fell, so the same set now clears two thirds without a new
        # vote. A pass that only looked at changed sets would miss it.
        state.attempt_justify({'b': validators['b']})
        self.assertIn(7, state.justified_heights)

    def test_sets_below_finality_are_dropped_and_the_map_is_bounded(self):
        validators = self._validators()
        state = pos.PoSState()
        for height in range(3, 9):
            for validator in validators.values():
                self._vote(state, validator, height)
        state.attempt_justify(validators)
        self.assertEqual(8, state.justified[0])
        self.assertEqual(7, state.finalized[0])
        self.assertTrue(all(height >= 7 for height, _ in state.attestations))

        state.MAX_ATTESTATIONS = 1
        for validator in validators.values():
            self._vote(state, validator, 20)
        for validator in validators.values():
            self._vote(state, validator, 21)
        state.attempt_justify(validators)
        self.assertLessEqual(len(state.attestations), 1)


class TestRecordTableIsBuiltOnce(TestCase):
    """P-03: a record no longer rebuilds its counter table on load."""

    def test_the_counter_table_works_and_is_shared(self):
        from qsc.core import OptimizedAddressState as module

        address = b'\x44' * 64
        first = module.OptimizedAddressState.get_default(address)
        second = module.OptimizedAddressState.get_default(address)
        self.assertEqual(0, first.get_counter_by_name(b'p_tx_hash'))
        first.update_counter_by_name(b'p_tokens', 2)
        self.assertEqual(2, first.get_counter_by_name(b'p_tokens'))
        self.assertEqual(0, second.get_counter_by_name(b'p_tokens'))
        # The table is module level, not a namedtuple class compiled per record.
        self.assertFalse(hasattr(module, 'namedtuple'))


class TestOverlayIndex(TestCase):
    """P-04: one index per block, and the same value as the full scan."""

    def test_the_index_gives_the_same_value_as_the_full_scan(self):
        from qsc.core import state_commitment as sc
        from qsc.core.Indexer import Indexer
        from qsc.core.OptimizedAddressState import OptimizedAddressState
        from qsc.core.PaginatedBitfield import PaginatedBitfield
        from qsc.core.PaginatedData import PaginatedData

        with set_qsc_dir('no_data'):
            state = State()
            first = b'\x55' * 64
            second = b'\x66' * 64
            accounts = {}
            for address in (first, second):
                account = OptimizedAddressState.get_default(address)
                accounts[address] = account

            def paginated_data(name):
                return PaginatedData(name, True, state._db)

            paginated = paginated_data(b'p_tx_hash')
            other = paginated_data(b'p_tokens')
            paginated.key_value[paginated.generate_key(first, 0)] = [b'first-tx']
            other.key_value[other.generate_key(second, 0)] = [b'second-tx']
            tokens = Indexer(b'token', state._db)
            tokens.data[(first, b'token-a')] = qsc_pb2.TokenBalance(balance=1)
            tokens.data[(second, b'token-b')] = qsc_pb2.TokenBalance(balance=2)

            container = SimpleNamespace(
                paginated_tx_hash=paginated,
                paginated_tokens_hash=other,
                paginated_slaves_hash=paginated_data(b'p_slaves'),
                paginated_lattice_pk=paginated_data(b'p_lattice_pk'),
                paginated_multisig_address=paginated_data(b'p_multisig_address'),
                paginated_multi_sig_spend=paginated_data(b'p_multi_sig_spend'),
                paginated_inbox_message=paginated_data(b'p_inbox_message'),
                paginated_bitfield=PaginatedBitfield(True, state._db),
                tokens=tokens,
                slaves=Indexer(b'slave', state._db),
                lattice_pk=Indexer(b'lattice_pk', state._db),
            )
            index = sc.build_overlay_index(container)
            for address, account in accounts.items():
                scanned = sc.account_value_overlay(state._db, address, account, container)
                indexed = sc.account_value_overlay(state._db, address, account, container,
                                                   overlay_index=index)
                self.assertEqual(scanned, indexed)
            first_value = sc.account_value_overlay(state._db, first, accounts[first],
                                                   container, overlay_index=index)
            second_value = sc.account_value_overlay(state._db, second, accounts[second],
                                                    container, overlay_index=index)
            self.assertIn(b'token-a', first_value)
            self.assertNotIn(b'token-b', first_value)
            self.assertIn(b'token-b', second_value)
            self.assertNotIn(b'token-a', second_value)


class TestBlockRemovalSinglePass(TestCase):
    """P-05: a block empties its own transactions in one pass."""

    def test_only_the_block_transactions_leave_the_pool(self):
        from qsc.core.TransactionPool import TransactionPool

        pool = TransactionPool(None)
        keep = Mock(txhash=b'keep', fee=10, size=10, PM=1, addr_from=b'\x01' * 32, nonce=1)
        gone = [Mock(txhash=b'gone-%d' % index, fee=10, size=10,
                     addr_from=b'\x02' * 32, nonce=index) for index in range(5)]
        for tx in [keep] + gone:
            self.assertTrue(pool.add_tx_to_pool(tx, 1, 0))

        block = Mock(transactions=[Mock(), *gone])
        with patch('qsc.core.TransactionPool.Transaction.from_pbdata', new=lambda item: item), \
                patch('qsc.core.TransactionPool.TransactionPool.get_tx_index_from_pool',
                      side_effect=AssertionError('removal must not search per transaction')):
            pool.remove_tx_in_block_from_pool(block)

        self.assertEqual([b'keep'], [entry[1].transaction.txhash
                                     for entry in pool.transactions])
        self.assertEqual(10, pool._transaction_pool_size_in_bytes)
        self.assertNotIn(b'gone-0', pool.transaction_pool_hash)


class TestOptionalReads(TestCase):
    """P-06: an absent key is normal flow, not an exception."""

    def test_a_missing_key_returns_none(self):
        with set_qsc_dir('no_data'):
            state = State()
            self.assertIsNone(state._db.get_optional(b'no-such-key'))
            state._db.put_raw(b'present', b'value')
            self.assertEqual(b'value', state._db.get_optional(b'present'))

    def test_a_tree_read_of_an_absent_node_does_not_raise(self):
        from qsc.core.state_tree import ContentAddressedStateTree, address_key

        with set_qsc_dir('no_data'):
            state = State()
            tree = ContentAddressedStateTree(state._db)
            proof = tree.prove(address_key(b'\x77' * 64))
            self.assertIsNone(proof['value'])


class TestPolicyInCandidateRoot(TestCase):
    """K-01: a candidate block's state root includes the policy leaf."""

    def test_policy_update_changes_the_candidate_root(self):
        from qsc.core.state_commitment import build_persistent_tree_with_overlay

        GenesisBlock.instance = None
        try:
            with set_qsc_dir('no_data'):
                state = State()
                manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(manager.load(genesis))
                alice = get_alice_key(4)
                block = Block.create(config.dev, 1, genesis.headerhash, genesis.timestamp,
                                     [], alice.address, None, None)
                container = manager.new_state_container(
                    set(), 1, False, None, parent_headerhash=genesis.headerhash)
                container.policy_record = qsc_pb2.PolicyRecord(revision=1)
                root = manager.compute_state_root_from_container(block, container)
                expected = build_persistent_tree_with_overlay(
                    state, container, state._db, None, height=1).root
                self.assertEqual(expected, root)
                empty = manager.new_state_container(
                    set(), 1, False, None, parent_headerhash=genesis.headerhash)
                self.assertNotEqual(root, manager.compute_state_root_from_container(block, empty))
        finally:
            GenesisBlock.instance = None


class TestShadowTreeSafety(TestCase):
    """K-02 and K-03: shadow writes are isolated and adoption checks the tip."""

    def test_failed_mirror_leaves_the_caller_batch_clean(self):
        from qsc.core.state_tree import ContentAddressedStateTree

        GenesisBlock.instance = None
        try:
            with set_qsc_dir('no_data'):
                state = State()
                manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(manager.load(genesis))
                tree = ContentAddressedStateTree(state._db, height=1)

                def boom(key, value=None):
                    state._db.put_raw(b'SHADOW_ORPHAN', b'x', tree._batch)
                    raise RuntimeError('mirror failed')

                tree.update = boom
                manager._shadow_tree = tree
                manager._shadow_tree_height = 0
                manager._shadow_tree_target = 1
                manager._shadow_base_hash = bytes(genesis.headerhash)
                caller_batch = state.batch
                manager._mirror_block_updates_to_shadow(
                    1, [('registry', None, b'x')], caller_batch,
                    block_hash=b'\x22' * 32, parent_hash=bytes(genesis.headerhash))
                state.write_batch(caller_batch)
                self.assertIsNone(state._db.get_optional(b'SHADOW_ORPHAN'))
                self.assertIsNone(manager._shadow_tree)
        finally:
            GenesisBlock.instance = None

    def test_adopt_rejects_a_tree_from_another_branch(self):
        from qsc.core.state_tree import ContentAddressedStateTree

        GenesisBlock.instance = None
        try:
            with set_qsc_dir('no_data'):
                state = State()
                manager = ChainManager(state)
                genesis = GenesisBlock()
                self.assertTrue(manager.load(genesis))
                tree = ContentAddressedStateTree(state._db, height=1)
                manager._shadow_tree = tree
                manager._shadow_tree_height = 0
                manager._shadow_tree_target = 1
                manager._shadow_base_hash = b'\x11' * 32
                self.assertFalse(manager._adopt_shadow_tree(1))
                self.assertIsNone(manager._shadow_tree)
        finally:
            GenesisBlock.instance = None
