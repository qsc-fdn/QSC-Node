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
from tests.misc.helper import get_alice_xmss, set_qrl_dir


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

    def test_budget_activation_is_the_eviction_fork(self):
        self.assertEqual(pos.EVICTION_ACTIVATION_HEIGHT,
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
                patch('qsc.core.txs.SlashTransaction.delegation.drop_delegator'):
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
            with set_qrl_dir('no_data'):
                chain_manager = ChainManager(State())
                genesis = GenesisBlock()
                self.assertTrue(chain_manager.load(genesis))
                alice = get_alice_xmss(4)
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
