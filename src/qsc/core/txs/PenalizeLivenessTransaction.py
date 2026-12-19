# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Charge a validator for the heights it was scheduled to propose and missed.

The evidence is the chain itself: every block records the round it was signed
in, and the round-0 proposer of any height is recomputable from that height's
parent, so a node that has the headers can count the misses without trusting the
reporter. The transaction therefore carries no proof -- it names the offender and
states the amount, and validation recomputes both from the block's own parent.
Anything that does not match is rejected, which keeps the charge a consensus
value rather than the reporter's opinion.

The charge is paid out of the offender's own stake, then a pending unbonding
balance. Delegated principal is on the delegators' own accounts, so it is never
touched: a delegated validator's downtime costs its own bond, not other people's
coins. A validator may be charged at most once per liveness window, so the same
missed height is never paid for twice.
"""
from qsc.core import delegation, pos
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.core.validator_registry import (entry_is_active, find_by_address,
                                         last_penalized_height, mark_penalized)
from qsc.generated import qsc_pb2, qsclegacy_pb2

PENALIZE_LIVENESS_DOMAIN = b'QSC-PENALIZE-LIVENESS-V1'


def _book(state_container):
    """The committed delegation book, or None for a state that has none."""
    book = getattr(state_container, 'delegation_book', None)
    return book if isinstance(book, qsc_pb2.DelegationBook) else None


class PenalizeLivenessTransaction(Transaction):
    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(PenalizeLivenessTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return self._max_size_limit(10314)

    @property
    def validator(self):
        return bytes(self._data.penalize_liveness.validator)

    @property
    def missed(self):
        return int(self._data.penalize_liveness.missed)

    @property
    def burned_staked(self):
        return int(self._data.penalize_liveness.burned_staked)

    @property
    def burned_unbonding(self):
        return int(self._data.penalize_liveness.burned_unbonding)

    @property
    def previous_height(self):
        return int(self._data.penalize_liveness.previous_height)

    @property
    def reporter(self):
        return bytes(self._data.penalize_liveness.reporter)

    @property
    def burned(self):
        return self.burned_staked + self.burned_unbonding

    def get_data_bytes(self):
        data = self._data.penalize_liveness
        signed = (PENALIZE_LIVENESS_DOMAIN + bytes(self.master_addr) +
                  bytes(data.validator) +
                  self.missed.to_bytes(8, 'big') +
                  self.burned_staked.to_bytes(8, 'big') +
                  self.burned_unbonding.to_bytes(8, 'big') +
                  self.previous_height.to_bytes(8, 'big') +
                  self.fee.to_bytes(8, 'big'))
        # Appended only when a reporter is named, so a transaction without one
        # keeps the bytes it had before this field existed.
        if data.reporter:
            signed += bytes(data.reporter)
        return signed

    @staticmethod
    def create(public_key, validator, missed: int, burned_staked: int,
               burned_unbonding: int, previous_height: int, fee: int = 0,
               master_addr: bytes = None, reporter: bytes = b'',
               reduced_delegations=()):
        transaction = PenalizeLivenessTransaction()
        if master_addr:
            transaction._data.master_addr = bytes(master_addr)
        transaction._data.public_key = bytes(public_key)
        data = transaction._data.penalize_liveness
        data.validator = bytes(validator)
        data.missed = int(missed)
        data.burned_staked = int(burned_staked)
        data.burned_unbonding = int(burned_unbonding)
        data.previous_height = int(previous_height)
        data.reporter = bytes(reporter or b'')
        # The cut the charge takes from the delegation book, stated by the
        # reporter and checked against committed state before the charge runs.
        for cut_validator, cut_amount in reduced_delegations or ():
            entry = data.reduced_delegations.add()
            entry.delegator = bytes(validator)
            entry.validator = bytes(cut_validator)
            entry.amount = int(cut_amount)
        transaction._data.fee = int(fee)
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    def set_affected_address(self, addresses_set: set):
        super(PenalizeLivenessTransaction, self).set_affected_address(addresses_set)
        # The offender is not necessarily the reporter, so its state has to be
        # loaded for the charge to be applied and reverted.
        addresses_set.add(self.validator)
        # The reporter is credited a share of the charge on apply.
        if self.reporter:
            addresses_set.add(self.reporter)

    def _validate_custom(self):
        if not self.validate_size():
            return False
        if len(self.validator) != len(bytes(self.addr_from)) or not self.validator:
            logger.warning('[PenalizeLivenessTransaction] malformed validator address')
            return False
        if self.missed <= 0:
            logger.warning('[PenalizeLivenessTransaction] no missed heights claimed')
            return False
        if self.burned <= 0:
            logger.warning('[PenalizeLivenessTransaction] charge is zero')
            return False
        if self.burned_staked < 0 or self.burned_unbonding < 0:
            return False
        if self.fee != 0:
            # The evidence is self-authenticating, so a fee would only let a
            # reporter outbid ordinary traffic for block space.
            logger.warning('[PenalizeLivenessTransaction] non-zero fee')
            return False
        if self.reporter:
            if len(self.reporter) != len(self.validator):
                logger.warning('[PenalizeLivenessTransaction] malformed reporter')
                return False
            if self.reporter == self.validator:
                logger.warning('[PenalizeLivenessTransaction] reporter must not be the offender')
                return False
        return True

    def _validate_extended(self, state_container):
        if state_container.block_number < pos.LIVENESS_PENALTY_ACTIVATION_HEIGHT:
            logger.warning('[PenalizeLivenessTransaction] liveness penalty not activated')
            return False
        entry = find_by_address(state_container.validator_registry, self.validator)
        if entry is None:
            logger.warning('[PenalizeLivenessTransaction] validator is not registered')
            return False
        if not entry_is_active(entry, state_container.block_number):
            logger.warning('[PenalizeLivenessTransaction] validator is not active')
            return False
        lookup = getattr(state_container, 'liveness_lookup', None)
        parent_hash = bytes(getattr(state_container, 'parent_headerhash', b'') or b'')
        if lookup is None or not parent_hash:
            # Without the parent chain the counts cannot be checked, and an
            # unchecked charge is not a consensus value.
            logger.warning('[PenalizeLivenessTransaction] no liveness source for this state')
            return False
        if self.reporter and \
                int(state_container.block_number) < int(pos.LIVENESS_REPORTER_ACTIVATION_HEIGHT):
            logger.warning('[PenalizeLivenessTransaction] reporter reward is not active')
            return False
        window_end = int(state_container.block_number) - 1
        previous = last_penalized_height(state_container.validator_registry,
                                         self.validator)
        if self.previous_height != previous:
            logger.warning('[PenalizeLivenessTransaction] stale cooldown marker')
            return False
        if previous and window_end - previous < pos.LIVENESS_PENALTY_INTERVAL_BLOCKS:
            logger.warning('[PenalizeLivenessTransaction] charged again within the window')
            return False
        try:
            missed = int(lookup(self.validator))
        except Exception as exc:
            logger.warning('[PenalizeLivenessTransaction] cannot count misses: %s', exc)
            return False
        if missed != self.missed:
            logger.warning('[PenalizeLivenessTransaction] claimed %d misses, chain has %d',
                           self.missed, missed)
            return False
        address_state = state_container.addresses_state[self.validator]
        staked = int(address_state.staked_balance)
        unbonding = int(address_state.unbonding_balance)
        burned = pos.liveness_penalty(missed, staked + unbonding,
                                      height=state_container.block_number)
        if burned <= 0:
            logger.warning('[PenalizeLivenessTransaction] validator has nothing to burn')
            return False
        expected_staked = min(staked, burned)
        if self.burned_staked != expected_staked or \
                self.burned_unbonding != burned - expected_staked:
            logger.warning('[PenalizeLivenessTransaction] charge does not match the rule')
            return False
        if int(state_container.block_number) >= int(pos.DELEGATION_TRIM_ACTIVATION_HEIGHT):
            # The burn can take the stake that backs a delegation away, and the
            # weight would stay behind with no coin. The charge states the cut
            # it takes from the book, so the revert can put it back.
            plan = []
            book = _book(state_container)
            if book is not None:
                plan = delegation.trim_plan(book, self.validator,
                                            staked - expected_staked)
            expected_cut = b''.join(bytes(cut_validator) + int(amount).to_bytes(8, 'big')
                                    for cut_validator, amount in plan)
            carried_cut = b''.join(
                bytes(entry.validator) + int(entry.amount).to_bytes(8, 'big')
                for entry in self._data.penalize_liveness.reduced_delegations)
            if carried_cut != expected_cut:
                logger.warning('[PenalizeLivenessTransaction] carried delegation cut '
                               'does not match the book')
                return False
        return True

    def apply(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.validator]
        staked_before = int(address_state.staked_balance)
        if self.burned_staked:
            address_state.update_staked_balance(self.burned_staked, subtract=True)
        if self.burned_unbonding:
            # The unbonding height is left alone: draining the balance already
            # makes the withdrawal a no-op, and keeping the field means the
            # revert has nothing extra to restore.
            address_state.update_unbonding_balance(self.burned_unbonding, subtract=True)
        if int(state_container.block_number) >= int(pos.DELEGATION_TRIM_ACTIVATION_HEIGHT):
            # Cut the book to the stake that is left, so the target's weight
            # never outlives the coin behind it. Deterministic: entries are
            # taken in validator order, and validation checked the same plan.
            book = _book(state_container)
            if book is not None:
                delegation.trim_out(book, self.validator,
                                    int(address_state.staked_balance))
        mark_penalized(state_container.validator_registry, self.validator,
                       int(state_container.block_number) - 1)
        # A charge that burns the bond away is also an eviction from this height:
        # the key can no longer propose, so its entry must not keep an IP or a
        # registry slot for it. The condition reads the drop, not the level, so a
        # validator that unstaked on its own is not caught by the next charge.
        floor = int(pos.min_stake_at(state_container.block_number))
        eviction_floor = floor * (10000 - int(pos.LIVENESS_EVICTION_BUFFER_BPS)) // 10000
        if (int(state_container.block_number) >= int(pos.EVICTION_ACTIVATION_HEIGHT)
                and staked_before >= eviction_floor
                and int(address_state.staked_balance) < eviction_floor):
            entry = find_by_address(state_container.validator_registry, self.validator)
            if entry is not None and int(getattr(entry, 'deregistered_height', 0)) == 0:
                entry.deregistered_height = int(state_container.block_number)
                logger.info('Deregistered validator %s at block #%s: the charge '
                            'burned the bond', self.validator.hex()[:16],
                            state_container.block_number)
        reporter = self.reporter
        reward = (pos.liveness_reporter_reward(self.burned, state_container.block_number)
                  if reporter else 0)
        if reporter and reward:
            state_container.addresses_state[reporter].update_balance(state_container, reward)
        state_container.total_supply_delta = (
            int(getattr(state_container, 'total_supply_delta', 0)) -
            (self.burned - (reward if reporter else 0)))
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.validator]
        entry = find_by_address(state_container.validator_registry, self.validator)
        if (entry is not None and
                int(getattr(entry, 'deregistered_height', 0)) == int(state_container.block_number)):
            # Validation only accepts an active entry, so the exit this charge
            # wrote is the only one that can be cleared here.
            entry.deregistered_height = 0
        if self.burned_unbonding:
            address_state.update_unbonding_balance(self.burned_unbonding)
        if self.burned_staked:
            address_state.update_staked_balance(self.burned_staked)
        if int(state_container.block_number) >= int(pos.DELEGATION_TRIM_ACTIVATION_HEIGHT):
            book = _book(state_container)
            if book is not None:
                for entry in self._data.penalize_liveness.reduced_delegations:
                    if not delegation.add(book, self.validator, bytes(entry.validator),
                                          int(entry.amount)):
                        logger.warning('[PenalizeLivenessTransaction] cannot restore '
                                       'a cut delegation')
                        return False
        mark_penalized(state_container.validator_registry, self.validator,
                       self.previous_height)
        reporter = self.reporter
        reward = (pos.liveness_reporter_reward(self.burned, state_container.block_number)
                  if reporter else 0)
        if reporter and reward:
            state_container.addresses_state[reporter].update_balance(
                state_container, reward, subtract=True)
        state_container.total_supply_delta = (
            int(getattr(state_container, 'total_supply_delta', 0)) +
            (self.burned - (reward if reporter else 0)))
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
