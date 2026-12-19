# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""The ``policy_update`` transaction (docs/governance.rst §4).

One transaction type changes consensus policy. The node validates it against the
rule *already in the record*, with approval weights read from the parent state
root, so a rogue block cannot authorise itself. Applying it writes the record;
reverting restores the exact previous bytes (the update journals them).
"""
from qsc.core import chainid, pos
from qsc.core import policy
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.generated import qsclegacy_pb2


class PolicyUpdateTransaction(Transaction):
    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    @property
    def max_size_limit(self):
        # Up to 16 changes plus detached approvals; the block size limit is the
        # real bound, this only keeps a single transaction from being unbounded.
        return self._max_size_limit(200_000)

    # -- payload accessors -------------------------------------------------

    @property
    def namespace(self) -> str:
        return self._data.policy_update.namespace

    @property
    def changes(self):
        return list(self._data.policy_update.changes)

    @property
    def effective_height(self) -> int:
        return int(self._data.policy_update.effective_height)

    @property
    def expiry_height(self) -> int:
        return int(self._data.policy_update.expiry_height)

    @property
    def description(self) -> str:
        return self._data.policy_update.description

    @property
    def approvals(self):
        return list(self._data.policy_update.approvals)

    def change_keys(self):
        return [str(change.key) for change in self.changes]

    # -- binding to the transaction signature ------------------------------

    def get_data_bytes(self):
        parts = [policy.TX_DOMAIN, bytes(self.PK),
                 self.fee.to_bytes(8, 'big'), self.nonce.to_bytes(8, 'big'),
                 self.namespace.encode('ascii'), b'\x00',
                 int(self.effective_height).to_bytes(8, 'big'),
                 int(self.expiry_height).to_bytes(8, 'big')]
        for change in sorted(self.changes, key=lambda c: c.key):
            parts.append(str(change.key).encode('ascii'))
            parts.append(b'\x00')
            parts.append(bytes(change.value))
        for approval in sorted(self.approvals,
                               key=lambda a: (bytes(a.public_key), a.algorithm, bytes(a.signature))):
            parts.append(bytes(approval.public_key))
            parts.append(str(approval.algorithm).encode('ascii'))
            parts.append(bytes(approval.signature))
        return b''.join(parts)

    # -- construction ------------------------------------------------------

    @staticmethod
    def create(public_key: bytes, changes, effective_height: int, expiry_height: int = 0,
               approvals=(), description: str = '',
               namespace: str = policy.NS_SIGNATURE_SCHEMES,
               fee: int = 0, master_addr: bytes = None):
        """Assemble an unsigned policy update (applied by tests and tooling)."""
        transaction = PolicyUpdateTransaction()
        transaction._data.public_key = bytes(public_key)
        if master_addr:
            transaction._data.master_addr = bytes(master_addr)
        payload = transaction._data.policy_update
        payload.namespace = namespace
        for key, value in changes:
            entry = payload.changes.add()
            entry.key = key
            entry.value = bytes(value)
        payload.effective_height = int(effective_height)
        payload.expiry_height = int(expiry_height)
        payload.description = description
        for approval in approvals:
            item = payload.approvals.add()
            item.public_key = bytes(approval[0])
            item.algorithm = str(approval[1])
            item.signature = bytes(approval[2])
        transaction._data.fee = int(fee)
        return transaction

    # -- validation --------------------------------------------------------

    def _validate_custom(self) -> bool:
        if not self.validate_size():
            logger.warning('[PolicyUpdateTransaction] size limit exceeded')
            return False
        if not self.PK:
            logger.warning('[PolicyUpdateTransaction] empty public key')
            return False
        try:
            # Shape only; the schedule and the record are checked against state.
            policy.validate_update(self.namespace, self.changes, self.effective_height,
                                   self.expiry_height, self.description,
                                   block_number=0, min_delay=0)
        except policy.PolicyError as error:
            logger.warning('[PolicyUpdateTransaction] %s', error)
            return False
        if self.fee < 0:
            logger.warning('[PolicyUpdateTransaction] negative fee')
            return False
        return True

    def _validate_extended(self, state_container) -> bool:
        record = getattr(state_container, 'policy_record', None)
        try:
            # The record is passed so a re-enable is judged by the longer delay
            # the retirement promised, not by the ordinary scheduling window.
            policy.validate_update(self.namespace, self.changes, self.effective_height,
                                   self.expiry_height, self.description,
                                   state_container.block_number, record=record)
            policy.validate_against_record(record, self.namespace, self.change_keys(),
                                           self.effective_height)
        except policy.PolicyError as error:
            logger.warning('[PolicyUpdateTransaction] %s', error)
            return False

        # Two updates naming the same (namespace, key, height) are mutually
        # exclusive; determinism must not depend on which one a proposer picked.
        # Read the pending set now, but update the container only after every
        # check has passed, so a rejected transaction leaves it untouched.
        pending = getattr(state_container, 'policy_pending', None)
        tokens = [(self.namespace, key, self.effective_height) for key in self.change_keys()]
        if pending is not None and any(token in pending for token in tokens):
            logger.warning('[PolicyUpdateTransaction] duplicate (namespace, key, height) '
                           'in the same block')
            return False

        if int(state_container.block_number) >= int(pos.POLICY_APPROVAL_ACTIVATION_HEIGHT):
            rule = policy.record_rule(
                record, int(pos.min_stake_at(state_container.block_number)),
                height=int(state_container.block_number))
        else:
            rule = policy.record_rule(
                record, int(pos.min_stake_at(self.effective_height)))

        # Only an allowlisted account may propose; the weight still comes from
        # validators. An empty allowlist is the bootstrap rule (any payer).
        if not policy.is_proposer_authorised(rule, bytes(self.addr_from)):
            logger.warning('[PolicyUpdateTransaction] %s is not an authorised proposer',
                           self.addr_from.hex()[:16])
            return False

        digest = policy.approval_digest(chainid.derived_chain_id(), self.namespace,
                                        self.changes, self.effective_height,
                                        self.expiry_height)
        approved, total, counted, ignored = policy.approval_weight(
            state_container, state_container.validator_registry, rule, digest, self.approvals)
        for reason in ignored:
            logger.info('[PolicyUpdateTransaction] approval ignored: %s', reason)
        if total <= 0:
            logger.warning('[PolicyUpdateTransaction] no eligible validators')
            return False
        if approved * rule.threshold_den <= total * rule.threshold_num:
            logger.warning('[PolicyUpdateTransaction] approval weight %s/%s does not exceed '
                           '%s/%s', approved, total, rule.threshold_num, rule.threshold_den)
            return False
        if pending is None:
            pending = set()
            state_container.policy_pending = pending
        pending.update(tokens)
        state_container.policy_effective_height = int(self.effective_height)
        return True

    # -- apply / revert ----------------------------------------------------

    def apply(self, state, state_container) -> bool:
        previous = state_container.policy_record
        has_previous = previous is not None and (
            previous.revision or len(previous.active) or len(previous.scheduled)
            or previous.HasField('approval'))
        # Journal exactly the bytes we are about to replace, so a reorg restores
        # the prior policy byte-for-byte (design §4.6).
        state.put_policy_undo(self.txhash,
                              policy.policy_value(previous) if has_previous else None)

        state_container.policy_record = policy.apply_update(
            previous, self.namespace, self.changes, self.effective_height,
            self.expiry_height, self.txhash, state_container.block_number)

        address_state = state_container.addresses_state[self.addr_from]
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        previous = state.get_policy_undo(self.txhash)
        state_container.policy_record = policy.policy_from_value(previous) if previous \
            else policy.empty_record()
        state.delete_policy_undo(self.txhash)

        address_state = state_container.addresses_state[self.addr_from]
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
