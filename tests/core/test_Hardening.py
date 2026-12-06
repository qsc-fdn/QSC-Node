# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Tests for the hardening batch: C-3 seed, H-1 bond, H-2 evidence, M-1, M-3, L-3."""
from unittest import TestCase
from unittest.mock import Mock

from qsc.core import chainid, config, finality, pos
from qsc.core.BlockHeader import BlockHeader
from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction
from qsc.core.txs.SlashTransaction import (EVIDENCE_HEADERS, SlashTransaction,
                                           MAX_EVIDENCE_HEADER_BYTES)
from qsc.core.validator_registry import (MAX_VALIDATORS, add_entry, find_by_address,
                                         mark_slashed, to_validators)
from qsc.crypto import slhdsa
from qsc.crypto.misc import address_from_pk
from qsc.generated import qsc_pb2

ACTIVATION = pos.HARDENING_ACTIVATION_HEIGHT


class _FakeBlock(object):
    def __init__(self, number, headerhash, prev, timestamp=1_700_000_000):
        self.block_number = number
        self.headerhash = headerhash
        self.prev_headerhash = prev
        self.timestamp = timestamp

    def headerhash_bytes(self):
        return bytes(self.headerhash)


class _FakeChain(object):
    """In-memory chain good enough for proposer selection and median time."""

    def __init__(self, length, start=0):
        self.blocks = []
        prev = bytes(32)
        for number in range(start, start + length):
            headerhash = number.to_bytes(32, 'big')
            self.blocks.append(_FakeBlock(number, headerhash, prev,
                                          timestamp=1_700_000_000 + number * 60))
            prev = headerhash
        self.by_hash = {bytes(block.headerhash): block for block in self.blocks}

    def get_block(self, headerhash):
        return self.by_hash.get(bytes(headerhash))

    def get_block_by_number(self, number):
        for block in self.blocks:
            if block.block_number == int(number):
                return block
        return None


def _validator(key_id, stake):
    return pos.Validator(key_id=key_id, address=key_id.encode().ljust(32, b'\x00'),
                         stake=stake)


class TestCommittedEpochSeed(TestCase):
    def test_seed_ignores_the_parent_hash(self):
        """C-3: a proposer can no longer grind candidate parents for the slot."""
        validators = [_validator('a', 10 ** 13), _validator('b', 10 ** 13),
                      _validator('c', 10 ** 13)]
        seed = pos.sha256(b'anchor')
        winners = set()
        for attempt in range(32):
            winners.add(pos.select_proposer(validators, 7000,
                                            attempt.to_bytes(32, 'big'),
                                            epoch_seed=seed).key_id)
        self.assertEqual(1, len(winners))

    def test_legacy_selection_still_reads_the_parent(self):
        validators = [_validator('a', 10 ** 13), _validator('b', 10 ** 13),
                      _validator('c', 10 ** 13)]
        winners = {pos.select_proposer(validators, 7000, attempt.to_bytes(32, 'big')).key_id
                   for attempt in range(64)}
        self.assertGreater(len(winners), 1)

    def test_epoch_seed_is_inert_before_activation(self):
        chain = _FakeChain(ACTIVATION + 20)
        self.assertEqual(b'', pos.epoch_seed_for(chain, ACTIVATION - 1,
                                                chain.blocks[-1].headerhash))
        after = pos.epoch_seed_for(chain, ACTIVATION + 1, chain.blocks[-1].headerhash)
        self.assertEqual(32, len(after))

    def test_epoch_seed_uses_a_buried_ancestor(self):
        """The anchor is fixed by the height, not by the parent being proposed."""
        chain = _FakeChain(ACTIVATION + 10)
        height = ACTIVATION + 5
        anchor = ((height - pos.EPOCH_SEED_DELAY) // pos.EPOCH_LENGTH) * pos.EPOCH_LENGTH
        parent_a = chain.blocks[height - 1]
        parent_b = chain.blocks[height - 3]
        self.assertEqual(pos.epoch_seed_for(chain, height, parent_a.headerhash),
                         pos.epoch_seed_for(chain, height, parent_b.headerhash))
        self.assertLess(anchor, height - pos.EPOCH_SEED_DELAY + pos.EPOCH_LENGTH)


class TestRoundIsSigned(TestCase):
    """The round rides in extra_nonce, which the header hash does not cover."""

    def _signed_header(self, key, round_number):
        header = BlockHeader.create(config.dev, 7001, bytes(32), 1_700_000_000,
                                    bytes(32), 0, None, None)
        header.set_nonces(config.dev, 0, round_number)
        signature = pos.sign_header(key, header.headerhash,
                                    chainid.signing_chain_id(7001), round_number)
        return header, signature

    def test_round_is_bound_by_the_signature(self):
        key = {'algorithm': 'ml_dsa_44', 'public_key': b'', 'secret_key': b''}
        pair = slhdsa.KeyPair.generate('ml_dsa_44')
        key = {'algorithm': 'ml_dsa_44', 'public_key': pair.pk, 'secret_key': pair.sk}
        header, signature = self._signed_header(key, 3)
        self.assertTrue(pos.verify_header(pair.pk, 'ml_dsa_44', header.headerhash,
                                          signature, chainid.signing_chain_id(7001), 3))
        # Relabelling the block as another round no longer verifies.
        self.assertFalse(pos.verify_header(pair.pk, 'ml_dsa_44', header.headerhash,
                                           signature, chainid.signing_chain_id(7001), 0))
        self.assertFalse(pos.verify_header(pair.pk, 'ml_dsa_44', header.headerhash,
                                           signature, chainid.signing_chain_id(7001), 4))

    def test_round_zero_keeps_the_historical_payload(self):
        pair = slhdsa.KeyPair.generate('ml_dsa_44')
        key = {'algorithm': 'ml_dsa_44', 'public_key': pair.pk, 'secret_key': pair.sk}
        header, signature = self._signed_header(key, 0)
        self.assertEqual(pos.PROPOSER_SIGNING_DOMAIN + chainid.signing_chain_id(7001) +
                         header.headerhash,
                         pos.proposer_message(chainid.signing_chain_id(7001),
                                              header.headerhash, 0))
        self.assertTrue(pos.verify_header(pair.pk, 'ml_dsa_44', header.headerhash,
                                          signature, chainid.signing_chain_id(7001), 0))


class TestRegistrationBondAndCapacity(TestCase):
    def _tx(self):
        pair = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = RegisterValidatorTransaction.create(pair.pk, 'ml_dsa_44', 'v0', 0)
        tx._data.nonce = 0
        tx.sign(pair)
        return tx

    def _container(self, tx, balance, registry=None, height=ACTIVATION):
        address_state = Mock()
        address_state.balance = balance
        state_container = Mock()
        state_container.block_number = height
        state_container.current_dev_config = config.dev
        state_container.validator_registry = registry or qsc_pb2.ValidatorRegistry()
        state_container.addresses_state = {tx.addr_from: address_state}
        state_container.paginated_tx_hash = Mock()
        return state_container, address_state

    def test_registration_requires_the_bond_after_activation(self):
        tx = self._tx()
        container, _ = self._container(tx, int(pos.REGISTRATION_BOND) - 1)
        self.assertFalse(tx._validate_extended(container))
        container, _ = self._container(tx, int(pos.REGISTRATION_BOND))
        self.assertTrue(tx._validate_extended(container))

    def test_bond_is_inert_before_activation(self):
        tx = self._tx()
        container, _ = self._container(tx, 0, height=ACTIVATION - 1)
        self.assertTrue(tx._validate_extended(container))

    def test_apply_locks_the_bond_and_revert_releases_it(self):
        tx = self._tx()
        container, address_state = self._container(tx, 2 * int(pos.REGISTRATION_BOND))
        self.assertTrue(tx.apply(Mock(), container))
        address_state.update_balance.assert_called_once()
        address_state.update_staked_balance.assert_called_once_with(int(pos.REGISTRATION_BOND))
        self.assertTrue(tx.revert(Mock(), container))
        self.assertEqual(0, len(container.validator_registry.entries))

    def test_full_registry_is_rejected_not_silently_ignored(self):
        """L-3: a full registry used to consume the nonce and do nothing."""
        tx = self._tx()
        registry = qsc_pb2.ValidatorRegistry()
        for index in range(MAX_VALIDATORS):
            add_entry(registry, index.to_bytes(32, 'big'), b'\x02' * 8,
                      'ml_dsa_44', 'v%d' % index)
        container, _ = self._container(tx, int(pos.REGISTRATION_BOND), registry)
        self.assertFalse(tx._validate_extended(container))


class TestSlashedKeyTombstone(TestCase):
    def _registry(self):
        pair = slhdsa.KeyPair.generate('ml_dsa_44')
        registry = qsc_pb2.ValidatorRegistry()
        add_entry(registry, address_from_pk(pair.pk), pair.pk, 'ml_dsa_44', 'v0')
        return registry, pair

    def test_mark_slashed_removes_the_proposer(self):
        registry, pair = self._registry()
        chain = Mock()
        chain.get_staked_balance_at.side_effect = lambda height, address: 10 ** 13
        self.assertEqual(1, len(to_validators(registry, chain, 5, min_stake=pos.MIN_STAKE)))
        self.assertTrue(mark_slashed(registry, address_from_pk(pair.pk)))
        self.assertEqual([], to_validators(registry, chain, 5, min_stake=pos.MIN_STAKE))
        # Tombstoned, not removed: the key cannot register again.
        self.assertFalse(add_entry(registry, address_from_pk(pair.pk), pair.pk,
                                   'ml_dsa_44', 'v0'))
        self.assertTrue(find_by_address(registry, address_from_pk(pair.pk)).slashed)

    def test_slash_marks_the_registry_entry(self):
        registry, pair = self._registry()
        chain_registry = registry
        tx = self._transaction(pair)
        address_state = Mock()
        address_state.staked_balance = 10 ** 13
        address_state.unbonding_balance = 0
        address_state.unbonding_height = 0
        container = Mock()
        container.validator_registry = chain_registry
        container.delegation_book = qsc_pb2.DelegationBook()
        container.addresses_state = {tx.addr_from: address_state}
        container.paginated_tx_hash = Mock()
        container.total_supply_delta = 0
        self.assertTrue(tx.apply(Mock(), container))
        self.assertTrue(chain_registry.entries[0].slashed)

    def _transaction(self, pair):
        height = ACTIVATION + 5
        first = self._signed(pair, height, b'\x11' * 32)
        second = self._signed(pair, height, b'\x22' * 32)
        return SlashTransaction.create_header_evidence(
            pair.pk, 'ml_dsa_44', first, second, 10 ** 13, 0, 0, 0)

    def _signed(self, pair, height, prev_hash):
        header = BlockHeader.create(config.dev, height, prev_hash, 1_700_000_000,
                                    bytes(32), 0, None, None)
        header.set_nonces(config.dev, 0, 0)
        signature = pos.sign_header(
            {'algorithm': 'ml_dsa_44', 'public_key': pair.pk, 'secret_key': pair.sk},
            header.headerhash, chainid.signing_chain_id(height))
        header.pbdata.proposer_public_key = pair.pk
        header.pbdata.proposer_algorithm = 'ml_dsa_44'
        header.pbdata.proposer_signature = signature
        return header.pbdata.SerializeToString(deterministic=True)


class TestHeaderEquivocationEvidence(TestCase):
    def _pair(self):
        pair = slhdsa.KeyPair.generate('ml_dsa_44')
        return pair

    def _signed(self, pair, height, prev_hash, round_number=0):
        header = BlockHeader.create(config.dev, height, prev_hash, 1_700_000_000,
                                    bytes(32), 0, None, None)
        header.set_nonces(config.dev, 0, round_number)
        signature = pos.sign_header(
            {'algorithm': 'ml_dsa_44', 'public_key': pair.pk, 'secret_key': pair.sk},
            header.headerhash, chainid.signing_chain_id(height), round_number)
        header.pbdata.proposer_public_key = pair.pk
        header.pbdata.proposer_algorithm = 'ml_dsa_44'
        header.pbdata.proposer_signature = signature
        return header.pbdata.SerializeToString(deterministic=True)

    def test_two_headers_at_one_height_are_evidence(self):
        """H-2: block equivocation was not slashable at all."""
        pair = self._pair()
        height = ACTIVATION + 7
        tx = SlashTransaction.create_header_evidence(
            pair.pk, 'ml_dsa_44',
            self._signed(pair, height, b'\x01' * 32),
            self._signed(pair, height, b'\x02' * 32), 10 ** 13, 0)
        self.assertEqual(EVIDENCE_HEADERS, tx.evidence_kind)
        self.assertEqual(height, tx.height)
        self.assertTrue(tx._validate_custom())
        self.assertTrue(tx.verify_evidence())

    def test_two_headers_from_different_keys_are_not_evidence(self):
        one, other = self._pair(), self._pair()
        height = ACTIVATION + 9
        tx = SlashTransaction.create_header_evidence(
            one.pk, 'ml_dsa_44',
            self._signed(one, height, b'\x01' * 32),
            self._signed(other, height, b'\x02' * 32), 10 ** 13, 0)
        self.assertFalse(tx.verify_evidence())

    def test_identical_headers_are_not_evidence(self):
        pair = self._pair()
        height = ACTIVATION + 11
        raw = self._signed(pair, height, b'\x03' * 32)
        with self.assertRaises(ValueError):
            SlashTransaction.create_header_evidence(pair.pk, 'ml_dsa_44', raw, raw,
                                                    10 ** 13, 0)

    def test_oversized_header_payload_is_rejected(self):
        pair = self._pair()
        height = ACTIVATION + 13
        tx = SlashTransaction.create_header_evidence(
            pair.pk, 'ml_dsa_44',
            self._signed(pair, height, b'\x04' * 32),
            self._signed(pair, height, b'\x05' * 32), 10 ** 13, 0)
        tx._data.slash.header_a = b'\x00' * (MAX_EVIDENCE_HEADER_BYTES + 1)
        self.assertFalse(tx._validate_custom())


class TestMedianTimePast(TestCase):
    def test_median_of_recent_headers(self):
        chain = _FakeChain(40)
        parent = chain.blocks[-1]
        median_time = pos.median_time_past(chain, parent)
        self.assertEqual(parent.timestamp - 5 * 60, median_time)

    def test_short_history_has_no_median(self):
        chain = _FakeChain(4)
        self.assertIsNone(pos.median_time_past(chain, chain.blocks[-1]))


class _CertificateChain(object):
    """State reads a certificate check needs, without a real chain."""

    def __init__(self, entries):
        self.registry = qsc_pb2.ValidatorRegistry()
        self.stakes = {}
        for key_id, public_key, stake in entries:
            entry = self.registry.entries.add()
            entry.address = address_from_pk(public_key)
            entry.public_key = public_key
            entry.algorithm = 'ml_dsa_44'
            entry.key_id = key_id
            self.stakes[address_from_pk(public_key)] = stake

    def get_validator_registry_at_hash(self, headerhash):
        return self.registry

    def get_staked_balance_at_hash(self, headerhash, address):
        return self.stakes.get(bytes(address), 0)


def _validator_key():
    """A key address derivation accepts (ed25519 keys are too short)."""
    pair = slhdsa.KeyPair.generate('ml_dsa_44')
    return pair.sk, pair.pk


class TestFinalityCertificate(TestCase):
    """C-2: finality is committed in the chain, not a local opinion."""

    HEIGHT = pos.CERTIFICATE_ACTIVATION_HEIGHT + 1

    def _setup(self, signers=4, total=4):
        from qsc.core.ChainManager import ChainManager
        from qsc.core import finality
        keys = [_validator_key() for _ in range(total)]
        entries = [('v%d' % index, keys[index][1], 10 ** 13) for index in range(total)]
        chain = _CertificateChain(entries)
        manager = ChainManager.__new__(ChainManager)
        manager.get_validator_registry_at_hash = chain.get_validator_registry_at_hash
        manager.get_staked_balance_at_hash = chain.get_staked_balance_at_hash
        # The doubles bypass __init__, so the checkpoint cache is set by hand.
        manager._checkpoints_raw = object()
        manager._checkpoints_cache = {}
        parent = Mock()
        parent.block_number = self.HEIGHT - 1
        parent.headerhash = b'\x11' * 32
        parent.prev_headerhash = b'\x22' * 32
        keyring = {'v%d' % index: {'algorithm': 'ml_dsa_44',
                                   'public_key': keys[index][1].hex()}
                   for index in range(total)}
        votes = [finality.make_vote('v%d' % index, 'ml_dsa_44', keys[index][0],
                                    parent.block_number, parent.headerhash)
                 for index in range(signers)]
        return manager, parent, keyring, votes, finality

    def test_certificate_round_trip(self):
        manager, parent, keyring, votes, finality = self._setup()
        cert = finality.build_certificate(parent.block_number, parent.headerhash,
                                          votes, keyring)
        decoded = finality.decode_certificate(finality.encode_certificate(cert))
        self.assertEqual(cert['height'], decoded['height'])
        self.assertEqual(cert['headerhash'], decoded['headerhash'])
        self.assertEqual([entry['key_id'] for entry in cert['signers']],
                         [entry['key_id'] for entry in decoded['signers']])
        self.assertIsNone(finality.decode_certificate(
            finality.encode_certificate(cert) + b'\x00'))
        self.assertIsNone(finality.decode_certificate(b'garbage'))

    def test_quorum_certificate_is_accepted(self):
        manager, parent, keyring, votes, finality = self._setup()
        cert = finality.build_certificate(parent.block_number, parent.headerhash,
                                          votes, keyring)
        self.assertTrue(manager.validate_pos_certificate(
            parent, finality.encode_certificate(cert), self.HEIGHT))

    def test_short_certificate_is_rejected(self):
        manager, parent, keyring, votes, finality = self._setup(signers=2, total=4)
        cert = finality.build_certificate(parent.block_number, parent.headerhash,
                                          votes, keyring)
        self.assertFalse(manager.validate_pos_certificate(
            parent, finality.encode_certificate(cert), self.HEIGHT))

    def test_missing_certificate_is_rejected(self):
        manager, parent, keyring, votes, finality = self._setup()
        self.assertFalse(manager.validate_pos_certificate(parent, b'', self.HEIGHT))

    def test_certificate_for_another_hash_is_rejected(self):
        manager, parent, keyring, votes, finality = self._setup()
        foreign_hash = b'\x33' * 32
        # Votes signed for another hash do not form a certificate at all...
        self.assertRaises(finality.FinalityError, finality.build_certificate,
                          parent.block_number, foreign_hash, votes, keyring)
        # ...and a well-formed certificate re-pointed at another hash is
        # rejected by the signature check.
        switched = finality.build_certificate(
            parent.block_number, parent.headerhash, votes, keyring)
        switched['headerhash'] = foreign_hash
        self.assertFalse(manager.validate_pos_certificate(
            parent, finality.encode_certificate(switched), self.HEIGHT))

    def test_not_required_before_activation(self):
        manager, parent, keyring, votes, finality = self._setup()
        self.assertTrue(manager.validate_pos_certificate(
            parent, b'', pos.CERTIFICATE_ACTIVATION_HEIGHT - 1))

    def test_header_hash_commits_to_the_certificate(self):
        header = BlockHeader.create(config.dev, self.HEIGHT, bytes(32),
                                    1_700_000_000, bytes(32), 0, None, None)
        before = header.headerhash
        header.pbdata.pos_certificate = b'certificate-bytes'
        header.set_nonces(config.dev, 0, 0)
        self.assertNotEqual(before, header.headerhash)
        header.pbdata.pos_certificate = b''
        header.set_nonces(config.dev, 0, 0)
        self.assertEqual(before, header.headerhash)

    def test_empty_certificate_keeps_the_historical_hash(self):
        header = BlockHeader.create(config.dev, 3000, bytes(32),
                                    1_700_000_000, bytes(32), 0, None, None)
        import hashlib
        payload = (BlockHeader.HEADERHASH_DOMAIN +
                   header.block_number.to_bytes(8, 'big') +
                   header.timestamp.to_bytes(8, 'big') +
                   header.prev_headerhash +
                   header.block_reward.to_bytes(8, 'big') +
                   header.fee_reward.to_bytes(8, 'big') +
                   header.tx_merkle_root + bytes(header.state_root) +
                   header.base_fee.to_bytes(8, 'big'))
        self.assertEqual(hashlib.sha256(payload).digest(), header.headerhash)


class TestTrustedP2PIdentities(TestCase):
    """M-2: the PQ channel has a trust anchor, not just a key."""

    DEFAULTS = {'p2p_pq_trusted_identities': [], 'p2p_pq_require_trusted': False}

    def test_config_rejects_malformed_fingerprints(self):
        from qsc.core.config import ConfigError, validate_config_values
        with self.assertRaises(ConfigError):
            validate_config_values({'p2p_pq_trusted_identities': ['not-a-fingerprint']},
                                   dict(self.DEFAULTS))

    def test_requiring_trust_needs_a_trust_anchor(self):
        from qsc.core.config import ConfigError, validate_config_values
        with self.assertRaises(ConfigError):
            validate_config_values({'p2p_pq_require_trusted': True,
                                    'p2p_pq_trusted_identities': []},
                                   dict(self.DEFAULTS))

    def test_valid_trust_anchor_is_accepted(self):
        from qsc.core.config import validate_config_values
        fingerprint = 'a' * 64
        result = validate_config_values({'p2p_pq_trusted_identities': [fingerprint],
                                         'p2p_pq_require_trusted': True},
                                        dict(self.DEFAULTS))
        self.assertEqual([fingerprint], result['p2p_pq_trusted_identities'])


class TestFreeTransactionBudget(TestCase):
    def test_budget_is_inert_before_activation(self):
        from qsc.core.ChainManager import ChainManager
        self.assertGreater(ChainManager.free_tx_budget(ACTIVATION - 1),
                           pos.MAX_FREE_TXS_PER_BLOCK)
        self.assertEqual(pos.MAX_FREE_TXS_PER_BLOCK,
                         ChainManager.free_tx_budget(ACTIVATION))
