# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core import chainid, delegation, pos
from qsc.core.BlockHeader import BlockHeader
from qsc.core.finality import verify_vote_signature
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.core.validator_registry import find_by_address, is_slashed, mark_slashed
from qsc.crypto import slhdsa
from qsc.crypto.misc import address_from_pk, address_is_well_formed
from qsc.generated import qsc_pb2, qsclegacy_pb2

SLASH_DOMAIN = b'QSC-SLASH-V1'

# Evidence kinds. 0 is the historical one (two conflicting finality votes for a
# height); 1 is two conflicting block headers signed by the same proposer at one
# height. Header equivocation was not slashable at all before kind 1, so a
# validator could fork a height and only pay if some node happened to see both
# headers and somebody paid to publish them.
EVIDENCE_VOTES = 0
EVIDENCE_HEADERS = 1
MAX_EVIDENCE_HEADER_BYTES = 65536


class SlashTransaction(Transaction):
    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(SlashTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return 100000

    @property
    def height(self):
        return self._data.slash.height

    @property
    def evidence_kind(self):
        return int(self._data.slash.evidence_kind)

    @property
    def reporter(self):
        return bytes(self._data.slash.reporter)

    def set_affected_address(self, addresses_set: set):
        """Load the reporter's account too: the reward credits it on apply."""
        super().set_affected_address(addresses_set)
        reporter = self.reporter
        if reporter:
            addresses_set.add(reporter)

    def get_data_bytes(self):
        slash = self._data.slash
        data = (SLASH_DOMAIN + slash.public_key + slash.algorithm.encode() +
                bytes(self.master_addr) +
                slash.height.to_bytes(8, 'big') + slash.hash_a + slash.signature_a +
                slash.hash_b + slash.signature_b +
                slash.staked_amount.to_bytes(8, 'big') +
                slash.unbonding_amount.to_bytes(8, 'big') +
                slash.unbonding_height.to_bytes(8, 'big') +
                self.fee.to_bytes(8, 'big'))
        # Vote evidence keeps its historical hash: only a non-zero kind and the
        # header payloads it introduces are appended, so every existing slash
        # transaction still hashes exactly as it did.
        if int(slash.evidence_kind):
            data += (int(slash.evidence_kind).to_bytes(4, 'big') +
                     slash.header_a + slash.header_b)
        # Existing evidence hashes stay fixed: this is appended only when the
        # offence actually dropped delegations, which never happened before
        # delegation existed.
        if len(slash.dropped_delegations):
            for entry in slash.dropped_delegations:
                data += (bytes(entry.delegator) + bytes(entry.validator) +
                         int(entry.amount).to_bytes(8, 'big'))
        # Appended only when a reporter is named, so every pre-reward evidence
        # transaction keeps its historical hash.
        if slash.reporter:
            data += bytes(slash.reporter)
        return data

    def generate_txhash(self, chain_id=None):
        # Slash evidence is chain-independent: the votes it carries are bound to
        # the chain ID by verify_evidence().
        return self._hash_for_version(self.get_data_bytes())

    @staticmethod
    def create(public_key, algorithm, height, hash_a, signature_a, hash_b, signature_b,
               staked_amount, unbonding_amount, unbonding_height=0, fee=0,
               reporter=b''):
        transaction = SlashTransaction()
        slash = transaction._data.slash
        slash.public_key = bytes(public_key)
        transaction._data.public_key = bytes(public_key)
        slash.algorithm = algorithm
        slash.height = int(height)
        slash.hash_a = bytes(hash_a)
        slash.signature_a = bytes(signature_a)
        transaction._data.signature = bytes(signature_a)
        slash.hash_b = bytes(hash_b)
        slash.signature_b = bytes(signature_b)
        slash.staked_amount = int(staked_amount)
        slash.unbonding_amount = int(unbonding_amount)
        slash.unbonding_height = int(unbonding_height)
        slash.reporter = bytes(reporter)
        transaction._data.fee = int(fee)
        transaction._data.transaction_hash = transaction.generate_txhash()
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    @staticmethod
    def create_header_evidence(public_key, algorithm, header_a: bytes, header_b: bytes,
                               staked_amount, unbonding_amount, unbonding_height=0, fee=0,
                               reporter=b''):
        """Build evidence of one proposer signing two headers at the same height."""
        parsed = []
        for raw in (header_a, header_b):
            header = qsc_pb2.BlockHeader()
            header.ParseFromString(bytes(raw))
            parsed.append(header)
        transaction = SlashTransaction()
        slash = transaction._data.slash
        slash.public_key = bytes(public_key)
        transaction._data.public_key = bytes(public_key)
        slash.algorithm = algorithm
        slash.height = int(parsed[0].block_number)
        slash.evidence_kind = EVIDENCE_HEADERS
        slash.header_a = bytes(header_a)
        slash.header_b = bytes(header_b)
        slash.hash_a = bytes(parsed[0].hash_header)
        slash.hash_b = bytes(parsed[1].hash_header)
        slash.staked_amount = int(staked_amount)
        slash.unbonding_amount = int(unbonding_amount)
        slash.unbonding_height = int(unbonding_height)
        slash.reporter = bytes(reporter)
        transaction._data.fee = int(fee)
        transaction._data.transaction_hash = transaction.generate_txhash()
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    @staticmethod
    def _valid_reporter_address(reporter: bytes, height=None) -> bool:
        """Validate ``slash.reporter`` according to the rule active at ``height``.

        Before ``SLASH_REPORTER_FIX_ACTIVATION_HEIGHT`` (11,500) the historical
        rule required 32 bytes; from 11,500 onward real spendable addresses
        (64-byte stateless or 39-byte multisig) are required. When ``height`` is
        unknown (off-chain ``create()``), accept either form.
        """
        reporter = bytes(reporter)
        if height is not None:
            if int(height) >= int(pos.SLASH_REPORTER_FIX_ACTIVATION_HEIGHT):
                return address_is_well_formed(reporter)
            return len(reporter) == 32
        return len(reporter) == 32 or address_is_well_formed(reporter)

    def _validate_custom(self, height=None):
        slash = self._data.slash
        if not self.validate_size():
            return False
        if slash.algorithm not in slhdsa.SUPPORTED_ALGORITHMS:
            return False
        if not slash.public_key:
            return False
        if slash.reporter and not self._valid_reporter_address(bytes(slash.reporter), height):
            return False
        if self.evidence_kind == EVIDENCE_HEADERS:
            return self._validate_header_evidence_fields()
        # The transaction's signing key and the evidence key must be the same
        # key. Otherwise a slashing transaction could carry a victim's address
        # (via master_addr) while presenting unrelated, self-generated evidence.
        if bytes(self.PK) != bytes(slash.public_key):
            return False
        if self.master_addr and bytes(self.master_addr) != address_from_pk(bytes(slash.public_key)):
            return False
        hash_len = 64 if self.version >= 2 else 32
        if len(slash.hash_a) != hash_len or len(slash.hash_b) != hash_len:
            return False
        if slash.hash_a == slash.hash_b:
            return False
        if not slash.signature_a or not slash.signature_b:
            return False
        if self.fee != 0:
            return False
        return True

    def _validate_header_evidence_fields(self) -> bool:
        slash = self._data.slash
        if not slash.header_a or not slash.header_b:
            return False
        if len(slash.header_a) > MAX_EVIDENCE_HEADER_BYTES or \
                len(slash.header_b) > MAX_EVIDENCE_HEADER_BYTES:
            return False
        hash_len = 64 if self.version >= 2 else 32
        if len(slash.hash_a) != hash_len or len(slash.hash_b) != hash_len:
            return False
        if slash.hash_a == slash.hash_b:
            return False
        if self.fee != 0:
            return False
        return True

    def _verified_header(self, raw: bytes):
        """Parse and authenticate one header, or return ``None``.

        The header must hash to the value the evidence claims, must have been
        signed by the offender's key in the proposer domain, and must carry a
        round the offender was entitled to propose. Nothing else about the header
        needs to be true: two conflicting signatures from one key at one height
        are the offence.
        """
        slash = self._data.slash
        try:
            header = BlockHeader(qsc_pb2.BlockHeader.FromString(bytes(raw)))
        except Exception:
            return None
        expected_header_len = 64 if int(header.block_number) >= int(pos.KECCAK512_ACTIVATION_HEIGHT) else 32
        if len(bytes(header.headerhash)) != expected_header_len:
            return None
        if int(header.block_number) != int(slash.height):
            return None
        if bytes(header.pbdata.proposer_public_key) != bytes(slash.public_key):
            return None
        if header.generate_headerhash(None) != bytes(header.headerhash):
            return None
        round_number = pos.proposal_round(header)
        if round_number < 0:
            return None
        signature = bytes(header.pbdata.proposer_signature)
        if not signature:
            return None
        for chain_id in chainid.verification_chain_ids(int(header.block_number)):
            if pos.verify_header(bytes(slash.public_key), slash.algorithm,
                                 bytes(header.headerhash), signature, chain_id,
                                 round_number):
                return header
        return None

    def verify_evidence(self):
        slash = self._data.slash
        if self.evidence_kind == EVIDENCE_HEADERS:
            first = self._verified_header(slash.header_a)
            second = self._verified_header(slash.header_b)
            if first is None or second is None:
                return False
            return (bytes(first.headerhash) != bytes(second.headerhash) and
                    bytes(first.headerhash) == bytes(slash.hash_a) and
                    bytes(second.headerhash) == bytes(slash.hash_b))
        return (verify_vote_signature(slash.public_key, slash.algorithm,
                                      slash.height, slash.hash_a, slash.signature_a) and
                verify_vote_signature(slash.public_key, slash.algorithm,
                                      slash.height, slash.hash_b, slash.signature_b))

    def validate_or_raise(self, verify_signature=True, height=None):
        from qsc.core.txs.Transaction import TX_VERSION, TX_VERSION_KECCAK512, tx_version_at
        expected_version = (tx_version_at(height) if height is not None else None)
        if expected_version is not None:
            if self.version != expected_version:
                raise ValueError('Unsupported transaction version: %d' % self.version)
        elif self.version not in (TX_VERSION, TX_VERSION_KECCAK512):
            raise ValueError('Unsupported transaction version: %d' % self.version)
        if not self._validate_custom(height=height):
            raise ValueError('Custom validation failed')
        if self.txhash != self.generate_txhash():
            raise ValueError('Invalid slash transaction hash')
        if verify_signature and not self.verify_evidence():
            raise ValueError('Invalid slash evidence')
        return True

    def validate_all(self, state_container, check_nonce=True):
        try:
            self.validate_or_raise(True, state_container.block_number)
        except ValueError:
            return False
        return self._validate_extended(state_container)

    def _validate_extended(self, state_container):
        if state_container.block_number < state_container.current_dev_config.stake_activation_height:
            logger.warning('[SlashTransaction] staking not activated')
            return False
        if self.height > state_container.block_number:
            logger.warning('[SlashTransaction] slash height is in the future')
            return False
        # Bind the account that is slashed to the key that produced the
        # equivocating votes. Without this check any account's stake can be
        # zeroed by submitting evidence for an unrelated key.
        offender = address_from_pk(bytes(self._data.slash.public_key))
        if bytes(self.addr_from) != offender:
            logger.warning('[SlashTransaction] offender address does not match evidence key')
            return False
        address_state = state_container.addresses_state[self.addr_from]
        staked = address_state.staked_balance
        unbonding = address_state.unbonding_balance
        if self._data.slash.staked_amount != staked:
            return False
        if self._data.slash.unbonding_amount != unbonding:
            return False
        if self._data.slash.unbonding_height != address_state.unbonding_height:
            return False
        if staked + unbonding == 0:
            return False
        reporter = self.reporter
        if reporter:
            # A reward is a consensus change: old nodes would burn the stake
            # the new ones pay out, so it waits for its activation height.
            if state_container.block_number < pos.SLASH_REPORTER_ACTIVATION_HEIGHT:
                logger.warning('[SlashTransaction] reporter reward is not active')
                return False
            if reporter == offender:
                logger.warning('[SlashTransaction] reporter must not be the offender')
                return False
        # A key can only be slashed once. Requiring it makes the revert exact:
        # the flag it clears can only have been clear before this transaction.
        if is_slashed(state_container.validator_registry, self.addr_from):
            logger.warning('[SlashTransaction] key is already slashed')
            return False
        if int(state_container.block_number) >= int(pos.REINSTATEMENT_ACTIVATION_HEIGHT):
            entry = find_by_address(state_container.validator_registry, self.addr_from)
            cutoff = int(getattr(entry, 'slashed_height', 0) or 0) if entry is not None else 0
            if cutoff and int(self.height) <= cutoff:
                logger.warning('[SlashTransaction] evidence predates the last slash or reinstatement')
                return False
        # The delegations the burn will drop must be stated, so a revert can put
        # them back without relying on container memory a revert does not have.
        dropped = [(bytes(entry.delegator), bytes(entry.validator), int(entry.amount))
                   for entry in delegation.delegators_of_records(
                       state_container.delegation_book, self.addr_from)]
        if int(state_container.block_number) >= int(pos.DELEGATION_TRIM_ACTIVATION_HEIGHT):
            # The keys that backed this validator lose their attribution as
            # well: a slashed key never proposes again, so an entry aimed at it
            # would hold a book slot for weight the chain cannot use. The coin
            # stays staked on the delegator's own account.
            dropped.extend((bytes(delegator), bytes(self.addr_from), int(amount))
                           for delegator, amount in delegation.delegators_of(
                               state_container.delegation_book, self.addr_from))
        dropped.sort()
        expected = b''.join(delegator + validator + amount.to_bytes(8, 'big')
                            for delegator, validator, amount in dropped)
        carried_entries = sorted((bytes(entry.delegator), bytes(entry.validator),
                                  int(entry.amount))
                                 for entry in self._data.slash.dropped_delegations)
        carried = b''.join(delegator + validator + amount.to_bytes(8, 'big')
                           for delegator, validator, amount in carried_entries)
        if carried != expected:
            logger.warning('[SlashTransaction] carried delegations do not match the book')
            return False
        return True

    def apply(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        burned = int(address_state.staked_balance) + int(address_state.unbonding_balance)
        address_state.update_staked_balance(address_state.staked_balance, subtract=True)
        address_state.update_unbonding_balance(address_state.unbonding_balance, subtract=True)
        address_state.set_unbonding_height(0)
        # Tombstone the key. Burning the stake alone left the registry entry in
        # place, so the same key could stake again and rejoin the proposer set;
        # the offence now follows the key for the life of the chain.
        slash_height = int(state_container.block_number)
        if slash_height < int(pos.REINSTATEMENT_ACTIVATION_HEIGHT):
            slash_height = 0
        from qsc.core.validator_registry import find_by_address as _find_entry
        try:
            prior_entry = _find_entry(state_container.validator_registry, self.addr_from)
        except Exception:
            prior_entry = None
        if prior_entry is not None:
            saved = getattr(state_container, 'slash_prior_slashed_height', None)
            if not isinstance(saved, dict):
                saved = {}
                try:
                    state_container.slash_prior_slashed_height = saved
                except Exception:
                    pass
            saved[bytes(self.addr_from)] = int(getattr(prior_entry, 'slashed_height', 0) or 0)
        mark_slashed(state_container.validator_registry, self.addr_from, slash_height)
        # The burned stake may have been delegated to other validators. Those
        # entries now point at coin that does not exist, so they are dropped:
        # otherwise the backed validators would keep weight the chain can no
        # longer pay for. The transaction carries what it drops, so the revert
        # restores it from the transaction rather than from container memory.
        delegation.drop_delegator(state_container.delegation_book, self.addr_from)
        if int(state_container.block_number) >= int(pos.DELEGATION_TRIM_ACTIVATION_HEIGHT):
            delegation.drop_validator(state_container.delegation_book, self.addr_from)
        reporter = self.reporter
        reward = pos.slash_reporter_reward(burned, state_container.block_number) if reporter else 0
        if reporter and reward:
            state_container.addresses_state[reporter].update_balance(state_container, reward)
        self._adjust_supply(state, state_container, -(burned - (reward if reporter else 0)))
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return True

    def revert(self, state, state_container) -> bool:
        address_state = state_container.addresses_state[self.addr_from]
        address_state.update_staked_balance(self._data.slash.staked_amount)
        address_state.update_unbonding_balance(self._data.slash.unbonding_amount)
        address_state.set_unbonding_height(self._data.slash.unbonding_height)
        # Validation required the entry to be un-slashed, so clearing the flag
        # restores exactly what this transaction set.
        from qsc.core.validator_registry import find_by_address
        entry = find_by_address(state_container.validator_registry, self.addr_from)
        if entry is not None:
            entry.slashed = False
            saved = getattr(state_container, 'slash_prior_slashed_height', {})
            prior_height = saved.get(bytes(self.addr_from)) if isinstance(saved, dict) else None
            if prior_height is None:
                chain_manager = getattr(state_container, 'chain_manager', None)
                parent_hash = getattr(state_container, 'parent_headerhash', b'') or b''
                if (chain_manager is not None and isinstance(parent_hash, (bytes, bytearray))
                        and parent_hash):
                    try:
                        parent_registry = chain_manager.get_validator_registry_at_hash(bytes(parent_hash))
                        parent_entry = find_by_address(parent_registry, self.addr_from)
                        if parent_entry is not None:
                            prior_height = int(getattr(parent_entry, 'slashed_height', 0) or 0)
                    except Exception:
                        prior_height = None
            if prior_height is not None:
                entry.slashed_height = int(prior_height)
        burned = int(self._data.slash.staked_amount) + int(self._data.slash.unbonding_amount)
        reporter = self.reporter
        reward = pos.slash_reporter_reward(burned, state_container.block_number) if reporter else 0
        if reporter and reward:
            state_container.addresses_state[reporter].update_balance(state_container,
                                                                    reward, subtract=True)
        for dropped in self._data.slash.dropped_delegations:
            if not delegation.add(state_container.delegation_book, bytes(dropped.delegator),
                                  bytes(dropped.validator), int(dropped.amount)):
                logger.warning('[SlashTransaction] cannot restore a dropped delegation')
                return False
        self._adjust_supply(state, state_container, burned - (reward if reporter else 0))
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return True

    @staticmethod
    def _adjust_supply(state, state_container, delta: int):
        """Accumulate a signed supply delta (slashing burns coins).

        The delta is applied once by ChainManager after all transactions in the
        block: reading and writing the supply per transaction would drop the
        deltas of earlier slashes, because reads do not see pending batch
        writes.
        """
        state_container.total_supply_delta = (
            int(getattr(state_container, 'total_supply_delta', 0)) + int(delta))
