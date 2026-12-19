# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Policy record: codec, ordering, apply and update validation (§3, §4, §10)."""

import unittest
from types import SimpleNamespace

from qsc.core import chainid, finality, policy, pos
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.txs.PolicyUpdateTransaction import PolicyUpdateTransaction
from qsc.crypto import slhdsa
from qsc.crypto.misc import address_from_pk
from qsc.generated import qsc_pb2

NS_SCHEMES = policy.NS_SIGNATURE_SCHEMES
BLOCK = 1_000
EFFECTIVE = BLOCK + policy.POLICY_MIN_DELAY
SCHEME = 'slh_dsa_sha2_256s'


class FakePaginatedTxHash:
    def insert(self, address_state, txhash):
        return True

    def remove(self, address_state, txhash):
        return True


class FakeState:
    """Minimal stand-in for the undo journal in ``State``."""

    def __init__(self):
        self.journal = {}

    def put_policy_undo(self, tx_hash, raw, batch=None):
        if raw:
            self.journal[bytes(tx_hash)] = bytes(raw)
        else:
            self.journal.pop(bytes(tx_hash), None)

    def get_policy_undo(self, tx_hash):
        return self.journal.get(bytes(tx_hash))

    def delete_policy_undo(self, tx_hash, batch=None):
        self.journal.pop(bytes(tx_hash), None)


def make_key():
    return slhdsa.KeyPair.generate(SCHEME)


def make_container(keys, stakes, block_number=BLOCK, record=None, min_stake=0,
                   rule_threshold=(2, 3), proposers=()):
    stakes_by_address = {}
    addresses_state = {}
    entries = []
    for index, (key, stake) in enumerate(zip(keys, stakes)):
        address = address_from_pk(key.pk)
        stakes_by_address[address] = stake
        addresses_state[address] = OptimizedAddressState(
            qsc_pb2.OptimizedAddressState(address=address, staked_balance=stake))
        entries.append(qsc_pb2.ValidatorRegistryEntry(
            address=address, public_key=key.pk, algorithm=SCHEME,
            key_id='validator-%d' % index))
    record = record if record is not None else qsc_pb2.PolicyRecord()
    if not record.HasField('approval'):
        rule = qsc_pb2.ApprovalRule(
            kind='stake_weighted', threshold_num=rule_threshold[0],
            threshold_den=rule_threshold[1], min_stake=min_stake)
        for proposer in proposers:
            rule.proposers.append(bytes(proposer))
        record.approval.CopyFrom(rule)
    return SimpleNamespace(
        block_number=block_number,
        current_dev_config=SimpleNamespace(hard_fork_heights=[10 ** 9] * 3,
                                           banned_address=[],
                                           stake_activation_height=0),
        addresses_state=addresses_state,
        validator_registry=qsc_pb2.ValidatorRegistry(entries=entries),
        policy_record=record,
        stake_lookup=lambda address: stakes_by_address.get(bytes(address), 0),
        paginated_tx_hash=FakePaginatedTxHash(),
        paginated_bitfield=None,
    )


def approval_digest(changes, effective=EFFECTIVE, expiry=0, namespace=NS_SCHEMES):
    return policy.approval_digest(chainid.derived_chain_id(), namespace, changes,
                                  effective, expiry)


def make_transaction(payer, approvers, changes=(('ml_dsa_44', b'disabled'),),
                     effective=EFFECTIVE, expiry=0, namespace=NS_SCHEMES, nonce=1):
    digest = approval_digest(changes, effective, expiry, namespace)
    approvals = [(key.pk, SCHEME, slhdsa.sign(key.sk, digest, key.scheme))
                 for key in approvers]
    transaction = PolicyUpdateTransaction.create(
        payer.pk, changes, effective, expiry, approvals,
        description='test update', namespace=namespace)
    transaction.pbdata.nonce = nonce
    transaction.sign(payer)
    return transaction


def fund_account(container, key):
    """Give ``key`` a spendable account in the container (nonce 0, no stake)."""
    address = address_from_pk(key.pk)
    container.addresses_state[address] = OptimizedAddressState(
        qsc_pb2.OptimizedAddressState(address=address))
    return address


def entry(height, value=b'disabled', key='ml_dsa_44', tx_hash=b'\x01' * 32):
    return qsc_pb2.PolicyEntry(namespace=NS_SCHEMES, key=key, value=value,
                               effective_height=height, tx_hash=tx_hash)


class CodecTests(unittest.TestCase):
    def test_record_round_trips_with_version_prefix(self):
        record = qsc_pb2.PolicyRecord(revision=3, active=[entry(10)])
        value = policy.policy_value(record)
        self.assertTrue(value.startswith(policy.POLICY_VALUE_VERSION))
        self.assertEqual(policy.policy_from_value(value), record)

    def test_absent_record_decodes_to_empty(self):
        self.assertEqual(policy.policy_from_value(b'').revision, 0)

    def test_digest_matches_the_shared_vector(self):
        # This effective height is after the Keccak-512 fork, so the shared
        # vector uses the 64-byte digest and QSC_governance must use it too.
        digest = policy.approval_digest(
            b'chain-qsc-test', NS_SCHEMES, [('ml_dsa_44', b'disabled')], 1_010_000, 0)
        self.assertEqual(
            digest.hex(),
            'c25e62f09e991a162d1635dea0375c14ece5565b7f5b50556fcd4c745f024e4670f216919342fe5b0dde4bd6cd2fe25f395dc311d19cfa321876851df62507cc')
        self.assertEqual(64, len(digest))

    def test_digest_excludes_description_and_is_order_independent(self):
        first = policy.approval_digest(b'c', NS_SCHEMES,
                                       [('ml_dsa_44', b'x'), ('ml_dsa_65', b'y')], 5)
        second = policy.approval_digest(b'c', NS_SCHEMES,
                                        [('ml_dsa_65', b'y'), ('ml_dsa_44', b'x')], 5)
        self.assertEqual(first, second)


class NamespaceRegistryTests(unittest.TestCase):
    """A new governed knob is one registry entry, not three code paths."""

    def tearDown(self):
        policy.NAMESPACES.pop('test.knob', None)

    def test_an_unknown_namespace_is_rejected_everywhere(self):
        with self.assertRaises(policy.PolicyError):
            policy.read_value('consensus.invented', 'k', b'v')
        with self.assertRaises(policy.PolicyError):
            policy.validate_update('consensus.invented',
                                   [SimpleNamespace(key='k', value=b'v')],
                                   BLOCK + policy.POLICY_MIN_DELAY, 0, '', BLOCK)

    def test_a_registered_namespace_validates_and_applies(self):
        applied = []

        def read(key, value):
            if bytes(value) != b'ok':
                raise policy.PolicyError('bad value')

        def apply(record, changes):
            applied.extend(change.key for change in changes)

        policy.NAMESPACES['test.knob'] = policy.Namespace(read=read, apply=apply)
        policy.read_value('test.knob', 'k', b'ok')
        with self.assertRaises(policy.PolicyError):
            policy.read_value('test.knob', 'k', b'no')
        record = policy.apply_update(policy.empty_record(), 'test.knob',
                                     [SimpleNamespace(key='k', value=b'ok')],
                                     10, 0, b'\x01' * 32, 0)
        self.assertEqual(applied, ['k'])
        self.assertEqual([entry.key for entry in record.scheduled], ['k'])


class OrderingTests(unittest.TestCase):
    def test_value_changes_exactly_at_effective_height(self):
        record = qsc_pb2.PolicyRecord(active=[entry(100)])
        self.assertIsNone(policy.value_at(record, NS_SCHEMES, 'ml_dsa_44', 99))
        self.assertEqual(policy.value_at(record, NS_SCHEMES, 'ml_dsa_44', 100), b'disabled')

    def test_greatest_height_wins_and_ties_use_smallest_tx_hash(self):
        record = qsc_pb2.PolicyRecord(
            active=[entry(100, b'disabled', tx_hash=b'\x02' * 32),
                    entry(100, b'enabled', tx_hash=b'\x01' * 32),
                    entry(200, b'disabled', tx_hash=b'\x03' * 32)])
        self.assertEqual(policy.value_at(record, NS_SCHEMES, 'ml_dsa_44', 150), b'enabled')
        self.assertEqual(policy.value_at(record, NS_SCHEMES, 'ml_dsa_44', 200), b'disabled')

    def test_is_scheme_disabled_only_after_the_height(self):
        record = qsc_pb2.PolicyRecord(active=[entry(50)])
        self.assertFalse(policy.is_scheme_disabled(record, 'ml_dsa_44', 49))
        self.assertTrue(policy.is_scheme_disabled(record, 'ml_dsa_44', 50))

    def test_default_rule_is_two_thirds(self):
        rule = policy.record_rule(qsc_pb2.PolicyRecord(), min_stake=7)
        self.assertEqual((rule.threshold_num, rule.threshold_den, rule.min_stake), (2, 3, 7))


class ApplyTests(unittest.TestCase):
    def test_schedules_then_promotes_at_the_height(self):
        record = policy.empty_record()
        scheduled = policy.apply_update(
            record, NS_SCHEMES, [SimpleNamespace(key='ml_dsa_44', value=b'disabled')],
            EFFECTIVE, 0, b'\x01' * 32, BLOCK)
        self.assertEqual(scheduled.revision, 1)
        self.assertEqual(len(scheduled.scheduled), 1)
        self.assertEqual(len(scheduled.active), 0)

        promoted = policy.apply_update(
            scheduled, NS_SCHEMES, [SimpleNamespace(key='ml_dsa_65', value=b'disabled')],
            EFFECTIVE + 10, 0, b'\x02' * 32, EFFECTIVE + 1)
        self.assertEqual([e.key for e in promoted.active], ['ml_dsa_44'])
        self.assertEqual(promoted.revision, 2)

    def test_later_schedule_supersedes_earlier_one(self):
        record = qsc_pb2.PolicyRecord(active=[entry(100)])
        promoted = policy.apply_update(
            record, NS_SCHEMES, [SimpleNamespace(key='ml_dsa_44', value=b'enabled')],
            200, 0, b'\x02' * 32, 200)
        self.assertEqual(policy.value_at(promoted, NS_SCHEMES, 'ml_dsa_44', 250), b'enabled')
        self.assertEqual(len(promoted.active), 1)

    def test_expired_scheduled_entry_is_pruned(self):
        record = policy.apply_update(
            policy.empty_record(), NS_SCHEMES,
            [SimpleNamespace(key='ml_dsa_44', value=b'disabled')],
            EFFECTIVE, EFFECTIVE + 5, b'\x01' * 32, BLOCK)
        self.assertEqual(len(record.scheduled), 1)
        pruned = policy.apply_update(
            record, NS_SCHEMES, [SimpleNamespace(key='ml_dsa_65', value=b'enabled')],
            EFFECTIVE + 10, 0, b'\x02' * 32, EFFECTIVE + 6)
        self.assertEqual([e.key for e in pruned.scheduled], ['ml_dsa_65'])


class UpdateValidationTests(unittest.TestCase):
    """What a block accepts and rejects (§4.5, §10.2)."""

    def setUp(self):
        self.keys = [make_key() for _ in range(3)]
        self.container = make_container(self.keys, [100, 100, 100])
        # The payer must be a funded account in the container (nonce 0).
        self.payer = self.keys[0]

    def test_authorised_update_is_accepted(self):
        tx = make_transaction(self.payer, self.keys)
        self.assertTrue(tx.validate_all(self.container))

    def test_exactly_two_thirds_is_not_enough(self):
        tx = make_transaction(self.payer, self.keys[:2])
        self.assertFalse(tx.validate_all(self.container))

    def test_under_weighted_update_is_rejected(self):
        tx = make_transaction(self.payer, self.keys[:1])
        self.assertFalse(tx.validate_all(self.container))

    def test_unknown_namespace_is_rejected(self):
        tx = PolicyUpdateTransaction.create(
            self.payer.pk, [('thing', b'x')], EFFECTIVE,
            namespace='consensus.fees')
        tx.pbdata.nonce = 1
        self.assertFalse(tx.validate_all(self.container))

    def test_unknown_scheme_key_is_rejected(self):
        tx = PolicyUpdateTransaction.create(
            self.payer.pk, [('rainbow', b'disabled')], EFFECTIVE)
        tx.pbdata.nonce = 1
        self.assertFalse(tx.validate_all(self.container))

    def test_duplicate_key_is_rejected(self):
        tx = PolicyUpdateTransaction.create(
            self.payer.pk, [('ml_dsa_44', b'disabled'), ('ml_dsa_44', b'enabled')],
            EFFECTIVE)
        tx.pbdata.nonce = 1
        self.assertFalse(tx.validate_all(self.container))

    def test_too_soon_is_rejected(self):
        soon = BLOCK + policy.POLICY_MIN_DELAY - 1
        tx = make_transaction(self.payer, self.keys, effective=soon)
        self.assertFalse(tx.validate_all(self.container))

    def test_duplicate_approval_counts_once(self):
        digest = approval_digest([('ml_dsa_44', b'disabled')])
        signature = slhdsa.sign(self.keys[0].sk, digest, self.keys[0].scheme)
        tx = PolicyUpdateTransaction.create(
            self.payer.pk, [('ml_dsa_44', b'disabled')], EFFECTIVE,
            approvals=[(self.keys[0].pk, SCHEME, signature)] * 2
                      + [(self.keys[1].pk, SCHEME,
                          slhdsa.sign(self.keys[1].sk, digest, self.keys[1].scheme))])
        tx.pbdata.nonce = 1
        self.assertFalse(tx.validate_all(self.container))

    def test_unregistered_approver_is_ignored(self):
        outsider = make_key()
        tx = make_transaction(self.payer, self.keys + [outsider])
        self.assertTrue(tx.validate_all(self.container))

    def test_same_height_twice_in_one_block_is_rejected(self):
        first = make_transaction(self.payer, self.keys)
        second = make_transaction(self.payer, self.keys, nonce=2)
        self.assertTrue(first.validate_all(self.container))
        self.assertFalse(second.validate_all(self.container))

    def test_failed_validation_does_not_mutate_the_container(self):
        tx = make_transaction(self.payer, self.keys[:1])
        self.assertFalse(tx.validate_all(self.container))
        self.assertFalse(hasattr(self.container, 'policy_pending'))
        self.assertFalse(hasattr(self.container, 'policy_effective_height'))

    def test_successful_validation_records_pending_and_height(self):
        tx = make_transaction(self.payer, self.keys)
        self.assertTrue(tx.validate_all(self.container))
        self.assertEqual({(NS_SCHEMES, 'ml_dsa_44', EFFECTIVE)},
                         self.container.policy_pending)
        self.assertEqual(EFFECTIVE, self.container.policy_effective_height)

    def test_height_already_in_the_record_is_rejected(self):
        record = qsc_pb2.PolicyRecord(scheduled=[entry(EFFECTIVE)])
        container = make_container(self.keys, [100, 100, 100], record=record)
        tx = make_transaction(self.payer, self.keys)
        self.assertFalse(tx.validate_all(container))

    def test_bad_approval_signature_is_rejected(self):
        digest = approval_digest([('ml_dsa_44', b'disabled')])
        approvals = [(key.pk, SCHEME, slhdsa.sign(key.sk, digest, key.scheme))
                     for key in self.keys]
        approvals[0] = (approvals[0][0], SCHEME, b'\x00' * 29792)
        tx = PolicyUpdateTransaction.create(
            self.payer.pk, [('ml_dsa_44', b'disabled')], EFFECTIVE, approvals=approvals)
        tx.pbdata.nonce = 1
        self.assertFalse(tx.validate_all(self.container))


class ProposerAllowlistTests(unittest.TestCase):
    """Only an allowlisted account may propose; validators still approve."""

    def setUp(self):
        self.keys = [make_key() for _ in range(3)]
        self.foundation = make_key()
        self.foundation_address = address_from_pk(self.foundation.pk)

    def test_listed_proposer_is_accepted(self):
        container = make_container(self.keys, [100, 100, 100],
                                   proposers=[self.foundation_address])
        fund_account(container, self.foundation)
        tx = make_transaction(self.foundation, self.keys)
        self.assertTrue(tx.validate_all(container))

    def test_unlisted_payer_is_refused(self):
        container = make_container(self.keys, [100, 100, 100],
                                   proposers=[self.foundation_address])
        tx = make_transaction(self.keys[0], self.keys)
        self.assertFalse(tx.validate_all(container))

    def test_empty_allowlist_accepts_any_payer(self):
        container = make_container(self.keys, [100, 100, 100])
        tx = make_transaction(self.keys[0], self.keys)
        self.assertTrue(tx.validate_all(container))

    def test_rule_change_carries_the_new_allowlist(self):
        container = make_container(self.keys, [100, 100, 100],
                                   proposers=[self.foundation_address])
        fund_account(container, self.foundation)
        rule = qsc_pb2.ApprovalRule(kind='stake_weighted', threshold_num=2,
                                    threshold_den=3, min_stake=0,
                                    proposers=[address_from_pk(self.keys[1].pk)])
        tx = make_transaction(self.foundation, self.keys,
                              changes=[('rule', rule.SerializeToString(deterministic=True))],
                              namespace=policy.NS_APPROVAL)
        activation = pos.POLICY_APPROVAL_ACTIVATION_HEIGHT
        container.block_number = activation
        self.assertTrue(tx.apply(FakeState(), container))
        # The proposal was judged by the old rule and the new rule must not
        # take effect before its effective height.
        before = policy.record_rule(container.policy_record, 0, height=activation)
        self.assertTrue(policy.is_proposer_authorised(before, self.foundation_address))
        self.assertFalse(policy.is_proposer_authorised(
            before, address_from_pk(self.keys[1].pk)))
        # From the effective height on, the new allowlist applies.
        new_rule = policy.record_rule(container.policy_record, 0, height=EFFECTIVE)
        self.assertTrue(policy.is_proposer_authorised(
            new_rule, address_from_pk(self.keys[1].pk)))
        self.assertFalse(policy.is_proposer_authorised(new_rule, self.foundation_address))


class SchemeEnforcementTests(unittest.TestCase):
    def test_disabled_scheme_is_refused_at_and_after_the_height(self):
        record = qsc_pb2.PolicyRecord(active=[entry(500, key='ml_dsa_44')])
        container = make_container([make_key()], [100], block_number=499, record=record)
        key = slhdsa.KeyPair.generate('ml_dsa_44')
        tx = PolicyUpdateTransaction.create(key.pk, [('ml_dsa_44', b'enabled')], 20_000)
        self.assertTrue(tx._scheme_allowed(container))
        container.block_number = 500
        self.assertFalse(tx._scheme_allowed(container))

    def test_other_schemes_are_unaffected(self):
        record = qsc_pb2.PolicyRecord(active=[entry(500, key='ml_dsa_44')])
        container = make_container([make_key()], [100], block_number=600, record=record)
        tx = PolicyUpdateTransaction.create(self.keys_pk(), [('ml_dsa_44', b'enabled')], 20_100)
        self.assertTrue(tx._scheme_allowed(container))

    def keys_pk(self):
        return slhdsa.KeyPair.generate('slh_dsa_sha2_256s').pk


class ConsensusRoleTests(unittest.TestCase):
    """A retired scheme is retired for the consensus roles, not only for txs."""

    HEIGHT = 500

    def setUp(self):
        self.key = slhdsa.KeyPair.generate('ml_dsa_44')
        self.signer = {'algorithm': 'ml_dsa_44', 'public_key': self.key.pk,
                       'secret_key': self.key.sk}
        self.header = b'\x11' * 32
        self.chain_id = chainid.derived_chain_id()
        self.record = qsc_pb2.PolicyRecord(active=[entry(self.HEIGHT, key='ml_dsa_44')])

    def test_proposer_header_is_refused_at_the_effective_height(self):
        signature = pos.sign_header(self.signer, self.header, self.chain_id)
        self.assertTrue(pos.verify_header(self.key.pk, 'ml_dsa_44', self.header,
                                          signature, self.chain_id,
                                          policy_record=self.record,
                                          height=self.HEIGHT - 1))
        self.assertFalse(pos.verify_header(self.key.pk, 'ml_dsa_44', self.header,
                                           signature, self.chain_id,
                                           policy_record=self.record,
                                           height=self.HEIGHT))

    def test_attestation_is_refused_at_the_effective_height(self):
        signature = pos.sign_attestation(self.signer, self.HEIGHT, self.header,
                                         self.chain_id)
        self.assertTrue(pos.verify_attestation(self.key.pk, 'ml_dsa_44', self.HEIGHT,
                                               self.header, signature, self.chain_id,
                                               policy_record=qsc_pb2.PolicyRecord()))
        self.assertFalse(pos.verify_attestation(self.key.pk, 'ml_dsa_44', self.HEIGHT,
                                                self.header, signature, self.chain_id,
                                                policy_record=self.record))

    def test_vote_signature_is_refused_at_the_effective_height(self):
        vote = finality.make_vote('v0', 'ml_dsa_44', self.key.sk, self.HEIGHT, self.header)
        self.assertTrue(finality.verify_vote_signature(
            self.key.pk, 'ml_dsa_44', self.HEIGHT, self.header, vote.signature))
        self.assertFalse(finality.verify_vote_signature(
            self.key.pk, 'ml_dsa_44', self.HEIGHT, self.header, vote.signature,
            policy_record=self.record))

    def test_certificate_signed_under_a_retired_scheme_is_refused(self):
        vote = finality.make_vote('v0', 'ml_dsa_44', self.key.sk, self.HEIGHT, self.header)
        keyring = {'v0': {'algorithm': 'ml_dsa_44', 'public_key': self.key.pk.hex()}}
        cert = {'height': self.HEIGHT, 'headerhash': self.header,
                'signers': [{'key_id': 'v0', 'signature': vote.signature}]}
        self.assertTrue(finality.verify_certificate(cert, keyring, threshold=1))
        self.assertFalse(finality.verify_certificate(cert, keyring, threshold=1,
                                                     policy_record=self.record))

    def test_ed25519_is_a_retirable_scheme(self):
        # Unlike the four PQ schemes it only ever signs consensus roles, and it
        # must be retirable before a blockchain is running on it.
        policy.read_value(policy.NS_SIGNATURE_SCHEMES, 'ed25519', b'disabled')
        record = qsc_pb2.PolicyRecord(active=[entry(10, key='ed25519')])
        self.assertTrue(policy.is_scheme_disabled(record, 'ed25519', 10))

    def test_a_retired_algorithm_cannot_be_registered(self):
        from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction

        key = slhdsa.KeyPair.generate('ml_dsa_44')
        container = make_container([], [], block_number=self.HEIGHT - 1,
                                   record=self.record)
        address = fund_account(container, key)
        container.addresses_state[address]._data.balance = int(pos.REGISTRATION_BOND)
        tx = RegisterValidatorTransaction.create(key.pk, 'ml_dsa_44', 'retired-scheme')
        self.assertTrue(tx._validate_extended(container))
        container.block_number = self.HEIGHT
        self.assertFalse(tx._validate_extended(container))

    def test_no_record_means_no_gate(self):
        signature = pos.sign_header(self.signer, self.header, self.chain_id)
        self.assertTrue(pos.verify_header(self.key.pk, 'ml_dsa_44', self.header,
                                          signature, self.chain_id,
                                          policy_record=None, height=self.HEIGHT))


class AdoptionTests(unittest.TestCase):
    """A scheme shipped ahead of its activation is verifiable but unusable."""

    def setUp(self):
        self.key = slhdsa.KeyPair.generate('ml_dsa_44')

    def tearDown(self):
        slhdsa.SCHEME_ACTIVATION_HEIGHTS.pop('ml_dsa_44', None)

    def test_an_inactive_scheme_cannot_spend(self):
        container = make_container([make_key()], [100], block_number=99)
        tx = PolicyUpdateTransaction.create(self.key.pk, [('ml_dsa_44', b'enabled')], 20_000)
        slhdsa.SCHEME_ACTIVATION_HEIGHTS['ml_dsa_44'] = 100
        self.assertFalse(tx._scheme_allowed(container))
        container.block_number = 100
        self.assertTrue(tx._scheme_allowed(container))

    def test_an_inactive_scheme_cannot_sign_for_consensus(self):
        signer = {'algorithm': 'ml_dsa_44', 'public_key': self.key.pk,
                  'secret_key': self.key.sk}
        header = b'\x22' * 32
        chain_id = chainid.derived_chain_id()
        signature = pos.sign_header(signer, header, chain_id)
        slhdsa.SCHEME_ACTIVATION_HEIGHTS['ml_dsa_44'] = 100
        self.assertFalse(pos.verify_header(self.key.pk, 'ml_dsa_44', header,
                                           signature, chain_id, height=99))
        self.assertTrue(pos.verify_header(self.key.pk, 'ml_dsa_44', header,
                                          signature, chain_id, height=100))
        # A caller with no height keeps the old behaviour: support is not a gate.
        self.assertTrue(pos.verify_header(self.key.pk, 'ml_dsa_44', header,
                                          signature, chain_id))

    def test_the_policy_keys_cover_every_supported_algorithm(self):
        # Drift guard: an algorithm this binary verifies but cannot retire is the
        # ed25519 bug, and a second list is how it happened.
        self.assertEqual(set(policy.SIGNATURE_SCHEME_KEYS),
                         set(slhdsa.SUPPORTED_ALGORITHMS))


class ReenableTests(unittest.TestCase):
    """Re-enabling a retired scheme waits four times as long as retiring it."""

    def change(self, value):
        return SimpleNamespace(key='ml_dsa_44', value=value)

    def retired(self):
        return qsc_pb2.PolicyRecord(active=[entry(BLOCK, key='ml_dsa_44')])

    def test_re_enabling_needs_the_longer_delay(self):
        with self.assertRaises(policy.PolicyError):
            policy.validate_update(NS_SCHEMES, [self.change(b'enabled')],
                                   BLOCK + policy.POLICY_MIN_DELAY, 0, '', BLOCK,
                                   record=self.retired())
        policy.validate_update(NS_SCHEMES, [self.change(b'enabled')],
                               BLOCK + policy.POLICY_REENABLE_MIN_DELAY, 0, '', BLOCK,
                               record=self.retired())

    def test_retiring_again_keeps_the_ordinary_delay(self):
        policy.validate_update(NS_SCHEMES, [self.change(b'disabled')],
                               BLOCK + policy.POLICY_MIN_DELAY, 0, '', BLOCK,
                               record=self.retired())

    def test_enabling_a_scheme_that_was_never_retired_keeps_the_ordinary_delay(self):
        policy.validate_update(NS_SCHEMES, [self.change(b'enabled')],
                               BLOCK + policy.POLICY_MIN_DELAY, 0, '', BLOCK,
                               record=qsc_pb2.PolicyRecord())

    def test_the_update_transaction_refuses_the_short_window(self):
        keys = [make_key() for _ in range(3)]
        container = make_container(keys, [100, 100, 100], record=self.retired())
        fund_account(container, keys[0])
        tx = make_transaction(keys[0], keys, changes=[('ml_dsa_44', b'enabled')],
                              effective=BLOCK + policy.POLICY_MIN_DELAY)
        self.assertFalse(tx._validate_extended(container))


class ApplyRevertTests(unittest.TestCase):
    def test_apply_writes_the_record_and_revert_restores_the_exact_bytes(self):
        keys = [make_key() for _ in range(3)]
        container = make_container(keys, [100, 100, 100])
        before = policy.policy_value(container.policy_record)
        payer = keys[0]
        tx = make_transaction(payer, keys)
        state = FakeState()

        self.assertTrue(tx.apply(state, container))
        self.assertEqual(container.policy_record.revision, 1)
        self.assertNotEqual(policy.policy_value(container.policy_record), before)
        # The journal holds exactly the bytes the update replaced.
        self.assertEqual(state.journal[bytes(tx.txhash)], before)

        # Revert happens on a container rebuilt from the post-block state, so the
        # payer already carries the nonce the update consumed.
        after = make_container(keys, [100, 100, 100], record=container.policy_record)
        after.addresses_state[address_from_pk(payer.pk)].increase_nonce()
        self.assertTrue(tx.revert(state, after))
        self.assertEqual(policy.policy_value(after.policy_record), before)
        self.assertNotIn(bytes(tx.txhash), state.journal)
        self.assertEqual(after.policy_record.revision, 0)

    def test_applied_record_is_in_force_from_its_height(self):
        keys = [make_key() for _ in range(3)]
        container = make_container(keys, [100, 100, 100])
        tx = make_transaction(keys[0], keys)
        tx.apply(FakeState(), container)
        self.assertFalse(policy.is_scheme_disabled(container.policy_record, 'ml_dsa_44', EFFECTIVE - 1))
        self.assertTrue(policy.is_scheme_disabled(container.policy_record, 'ml_dsa_44', EFFECTIVE))


class RootTests(unittest.TestCase):
    def test_policy_leaf_changes_the_root(self):
        from qsc.core.state_commitment import root_for_container
        from qsc.core.state_tree import SparseMerkleTree, address_key

        keys = [make_key()]
        container = make_container(keys, [100])
        container.validator_registry.Clear()
        container.addresses_state = {}  # no accounts: the root is the policy leaf alone
        empty_root = root_for_container(None, container)

        container.policy_record = qsc_pb2.PolicyRecord(revision=1, active=[entry(10)])
        with_policy = root_for_container(None, container)
        self.assertNotEqual(empty_root, with_policy)

        expected = SparseMerkleTree()
        expected.update(address_key(policy.POLICY_ADDRESS),
                        policy.policy_value(container.policy_record))
        self.assertEqual(with_policy, expected.root)

    def test_clearing_the_record_restores_the_previous_root(self):
        from qsc.core.state_commitment import root_for_container

        container = make_container([make_key()], [100])
        container.validator_registry.Clear()
        container.addresses_state = {}
        empty_root = root_for_container(None, container)
        container.policy_record = qsc_pb2.PolicyRecord(revision=1, active=[entry(10)])
        root_for_container(None, container)
        container.policy_record = qsc_pb2.PolicyRecord()
        self.assertEqual(root_for_container(None, container), empty_root)
