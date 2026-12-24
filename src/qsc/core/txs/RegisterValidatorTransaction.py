# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core import pos
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.core.validator_registry import (add_entry,
                                         count_free_attesters, find_by_address,
                                         find_by_ip, is_prunable_tombstone,
                                         key_id_is_taken, registration_has_room)
from qsc.crypto.misc import address_from_pk, sha256
from qsc.crypto import slhdsa
from qsc.generated import qsclegacy_pb2

REGISTER_VALIDATOR_DOMAIN = b'QSC-REGISTER-VALIDATOR-V1'


class RegisterValidatorTransaction(Transaction):
    legacy_type = qsclegacy_pb2.LegacyMessage.FINALITY

    def __init__(self, protobuf_transaction=None):
        super(RegisterValidatorTransaction, self).__init__(protobuf_transaction)

    @property
    def max_size_limit(self):
        return self._max_size_limit(10314)

    @property
    def algorithm(self):
        return self._data.register_validator.algorithm

    @property
    def key_id(self):
        return self._data.register_validator.key_id

    @property
    def attester_only(self) -> bool:
        return bool(self._data.register_validator.attester_only)

    @property
    def ip(self) -> bytes:
        """The public P2P address this node claims, 4 or 16 bytes."""
        return bytes(self._data.register_validator.ip)

    @property
    def voucher_key_id(self) -> str:
        """key_id of the bonded validator that backed this attester, if any.

        The field is kept for the entries and blocks that carry it. It no longer
        decides whether a registration is accepted: a free key needs no voucher.
        """
        return str(self._data.register_validator.voucher_key_id)

    def _legacy_payload_hashes(self):
        """Payload digests of the registration forms older blocks signed.

        The chain started before the attester flag, the claimed IP and the
        voucher had their final place in the signed bytes. Those blocks are
        history: their transaction hash and signature are checked against each
        old form below ``LEGACY_PAYLOAD_FORK_HEIGHT``.
        """
        signed = (REGISTER_VALIDATOR_DOMAIN + bytes(self.PK) +
                  self.algorithm.encode() + b'\x00' + self.key_id.encode() +
                  self.fee.to_bytes(8, 'big'))
        flag = b'\x01' if self.attester_only else b'\x00'
        ip = bytes(self.ip)
        forms = [signed]
        if self.attester_only:
            forms.append(signed + b'\x01')
        if self.attester_only or ip:
            forms.append(signed + flag + ip)
        return tuple(sha256(form) for form in forms)

    def get_data_bytes(self):
        signed = (REGISTER_VALIDATOR_DOMAIN + bytes(self.PK) +
                  self.algorithm.encode() + b'\x00' + self.key_id.encode() +
                  self.fee.to_bytes(8, 'big'))
        # The attester flag decides whether a bond is paid, so the signature must
        # cover it: without this byte a relayer could turn a bonded registration
        # into a free one. Only the true case adds it, so an ordinary proposer
        # registration signs exactly the bytes it signed before.
        #
        # The claimed IP is signed for the same reason: it decides whether the
        # registration is accepted at all, so a relayer must not be able to move
        # one node's claim onto another node's address. The voucher is still
        # covered when a transaction carries one, so an older transaction keeps
        # the digest it signed. Each part carries its own length, so two
        # different splits of the same bytes cannot encode the same registration.
        if not self.attester_only and not self.ip and not self.voucher_key_id:
            return signed
        voucher = self.voucher_key_id.encode()
        return (signed + (b'\x01' if self.attester_only else b'\x00') +
                bytes([len(self.ip)]) + self.ip + bytes([len(voucher)]) + voucher)

    @staticmethod
    def create(public_key, algorithm: str, key_id: str, fee: int = 0,
               master_addr: bytes = None, attester_only: bool = False,
               ip: bytes = b'', voucher_key_id: str = ''):
        transaction = RegisterValidatorTransaction()
        if master_addr:
            transaction._data.master_addr = master_addr
        transaction._data.public_key = bytes(public_key)
        transaction._data.register_validator.algorithm = algorithm
        transaction._data.register_validator.key_id = key_id
        transaction._data.register_validator.attester_only = bool(attester_only)
        if ip:
            transaction._data.register_validator.ip = bytes(ip)
        if voucher_key_id:
            transaction._data.register_validator.voucher_key_id = str(voucher_key_id)
        transaction._data.fee = int(fee)
        transaction.validate_or_raise(verify_signature=False)
        return transaction

    def _validate_custom(self):
        if not self.validate_size():
            return False
        if self.algorithm not in slhdsa.SUPPORTED_ALGORITHMS:
            logger.warning('[RegisterValidatorTransaction] unsupported algorithm')
            return False
        if not self.PK:
            logger.warning('[RegisterValidatorTransaction] empty public key')
            return False
        if not self.key_id or len(self.key_id) > 64:
            logger.warning('[RegisterValidatorTransaction] invalid key_id')
            return False
        # An IPv4 address is 4 bytes and an IPv6 address is 16. Any other length
        # is not an address, so it can never match another entry's claim.
        if self.ip and len(self.ip) not in (4, 16):
            logger.warning('[RegisterValidatorTransaction] invalid ip length')
            return False
        if self.voucher_key_id and len(self.voucher_key_id) > 64:
            logger.warning('[RegisterValidatorTransaction] invalid voucher_key_id')
            return False
        if self.fee != 0:
            logger.warning('[RegisterValidatorTransaction] non-zero fee')
            return False
        # A validator registers its own proposer key. Slaves cannot register a
        # key for somebody else's account.
        if bytes(self.addr_from) != address_from_pk(self.PK):
            logger.warning('[RegisterValidatorTransaction] key does not belong to sender')
            return False
        return True

    def _validate_extended(self, state_container):
        if (state_container.block_number <
                state_container.current_dev_config.stake_activation_height):
            logger.warning('[RegisterValidatorTransaction] staking not activated')
            return False
        # An algorithm shipped ahead of its activation height cannot sign yet, so
        # registering it would take a slot it cannot use.
        if not slhdsa.scheme_active(self.algorithm, state_container.block_number):
            logger.warning('[RegisterValidatorTransaction] algorithm %s is not active',
                           self.algorithm)
            return False
        # A retired algorithm cannot author a proposal, attestation or vote, so
        # a registration under it would take a registry slot and a bond and then
        # be unable to serve. Refused from the retirement height on; validators
        # registered before it keep their entry and have to deregister.
        from qsc.core import policy

        if policy.is_scheme_disabled(getattr(state_container, 'policy_record', None),
                                     self.algorithm, state_container.block_number):
            logger.warning('[RegisterValidatorTransaction] algorithm %s is retired',
                           self.algorithm)
            return False
        # The attester tier is a fork-gated field: a node that predates the rule
        # must not accept it, and a node that has it must not read it below the
        # fork height.
        if self.attester_only and \
                state_container.block_number < pos.ATTESTER_ONLY_ACTIVATION_HEIGHT:
            logger.warning('[RegisterValidatorTransaction] attester tier not activated')
            return False
        registry = state_container.validator_registry
        existing = find_by_address(registry, self.addr_from)
        if existing is not None and not is_prunable_tombstone(
                existing, state_container.block_number):
            logger.warning('[RegisterValidatorTransaction] already registered')
            return False
        # key_id identifies a signer in the finality keyring, so it must be
        # unique chain-wide: a duplicate id would shadow an honest validator.
        if key_id_is_taken(registry, self.key_id):
            logger.warning('[RegisterValidatorTransaction] duplicate key_id')
            return False
        # One IP backs one node. Without this, a single host could register a
        # bonded validator and up to MAX_FREE_ATTESTERS attester keys that all run on the same
        # machine and take the whole attester share.
        if self.ip:
            if int(state_container.block_number) >= int(pos.AUDIT_FOLLOWUP_ACTIVATION_HEIGHT):
                existing = find_by_ip(registry, self.ip,
                                      height=state_container.block_number)
            else:
                existing = find_by_ip(registry, self.ip)
            if existing is not None:
                logger.warning('[RegisterValidatorTransaction] ip already registered')
                return False
        block_number = int(state_container.block_number)
        if block_number >= pos.HARDENING_ACTIVATION_HEIGHT:
            # A full registry must reject the transaction rather than consume a
            # nonce and silently not register (L-3). An expired voluntary exit
            # gives its slot back, so tombstones cannot hold the cap full.
            if not registration_has_room(registry, block_number):
                logger.warning('[RegisterValidatorTransaction] registry is full')
                return False
            if self.attester_only:
                # An attester posts no bond. Its key must still be its own
                # (checked in _validate_custom), so the earning address is
                # bound to the key that signs the vote. A full tier is a hard
                # rejection: the sender keeps its nonce instead of spending it
                # on a silent skip.
                # A key whose pay auto-staked to the bond is a proposer now, so
                # it does not hold a free slot any more. A key that exited or
                # was slashed holds no slot either: otherwise 64 keys could fill
                # the tier for good and freeze it.
                free = count_free_attesters(
                    registry,
                    staked_lookup=(lambda address: getattr(
                        state_container.addresses_state.get(bytes(address)),
                        'staked_balance', 0)),
                    min_stake=pos.min_stake_at(block_number),
                    height=block_number)
                if free >= int(pos.MAX_FREE_ATTESTERS):
                    logger.warning('[RegisterValidatorTransaction] attester tier is full')
                    return False
                # Between ATTESTER_REWARD_ACTIVATION_HEIGHT and
                # ATTESTER_FREE_JOIN_ACTIVATION_HEIGHT the entry costs a small
                # stake of its own, so keys that hold nothing cannot fill the
                # tier and earn from it. It stays below the bond: the key is an
                # attester, not a proposer. From the free-join height the tier
                # is free again, because an ordinary user holds no QSC.
                if (pos.attester_stake_required(state_container.block_number) and
                        int(getattr(state_container.addresses_state.get(
                            bytes(self.addr_from)), 'staked_balance', 0)) <
                        int(pos.attester_min_stake_at(state_container.block_number))):
                    logger.warning('[RegisterValidatorTransaction] attester stake is too small')
                    return False
                return True
            # Registration bond (H-1). Free registration let an attacker fill
            # the registry with keys generated offline, and every validator then
            # pays a state proof per entry on every block. The bond is credited
            # to the registrant's staked balance, so it is refundable through the
            # normal unbonding path and counts toward consensus weight.
            if state_container.addresses_state[self.addr_from].balance < \
                    int(pos.registration_bond_at(state_container.block_number)):
                logger.warning('[RegisterValidatorTransaction] registration bond not met')
                return False
        return True

    def _bond_active(self, state_container) -> bool:
        try:
            height = int(state_container.block_number)
        except (AttributeError, TypeError, ValueError):
            return False
        return height >= int(pos.HARDENING_ACTIVATION_HEIGHT)

    def apply(self, state, state_container) -> bool:
        bond_active = self._bond_active(state_container)
        try:
            block_number = int(state_container.block_number)
        except (AttributeError, TypeError, ValueError):
            block_number = 0
        registry = state_container.validator_registry
        snapshot = None
        try:
            snapshot = registry.SerializeToString()
        except Exception:
            snapshot = None
        added = add_entry(registry, self.addr_from,
                          self.PK, self.algorithm, self.key_id, self.attester_only,
                          self.ip, prune_height=block_number)
        if not added and bond_active:
            # Validation already rejected a full or duplicate registry, so this
            # can only be an inconsistent batch: fail closed.
            logger.warning('[RegisterValidatorTransaction] registry rejected the entry')
            return False
        if added and snapshot is not None:
            # Pruning can remove expired exits. Keep the exact registry bytes so
            # a single-transaction revert restores them too.
            saved = getattr(state_container, 'registry_snapshots_before_add', None)
            if not isinstance(saved, dict):
                saved = {}
                state_container.registry_snapshots_before_add = saved
            saved[bytes(self.txhash)] = snapshot
        address_state = state_container.addresses_state[self.addr_from]
        if added and bond_active and not self.attester_only:
            bond = int(pos.registration_bond_at(state_container.block_number))
            address_state.update_balance(state_container, bond, subtract=True)
            address_state.update_staked_balance(bond)
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        registry = state_container.validator_registry
        deposit = 0
        snapshots = getattr(state_container, 'registry_snapshots_before_add', None)
        snapshot = None
        if isinstance(snapshots, dict):
            snapshot = snapshots.pop(bytes(self.txhash), None)
        if snapshot is not None:
            for entry in registry.entries:
                if bytes(entry.address) == self.addr_from:
                    deposit = int(getattr(entry, 'deposit', 0) or 0)
                    break
            del registry.entries[:]
            registry.ParseFromString(snapshot)
        else:
            for index, entry in enumerate(registry.entries):
                if bytes(entry.address) == self.addr_from:
                    deposit = int(getattr(entry, 'deposit', 0) or 0)
                    del registry.entries[index]
                    break
        address_state = state_container.addresses_state[self.addr_from]
        if self._bond_active(state_container) and not self.attester_only:
            bond = int(pos.registration_bond_at(state_container.block_number))
            address_state.update_staked_balance(bond, subtract=True)
            address_state.update_balance(state_container, bond)
        if deposit:
            address_state.update_balance(state_container, deposit)
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
