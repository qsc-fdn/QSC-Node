# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from qsc.core import pos
from qsc.core.misc import logger
from qsc.core.txs.Transaction import Transaction
from qsc.core.validator_registry import (MAX_VALIDATORS, add_entry, count_by_voucher,
                                         count_free_attesters, find_by_address,
                                         find_by_ip, find_by_key_id)
from qsc.crypto.misc import address_from_pk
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
        """key_id of the bonded validator that backs this attester."""
        return str(self._data.register_validator.voucher_key_id)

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
        # one node's claim onto another node's address. The voucher is signed
        # too, because it decides which bonded validator spends a slot on this
        # key. Each part carries its own length, so two different splits of the
        # same bytes cannot encode the same registration.
        if not self.attester_only and not self.ip and not self.voucher_key_id:
            return signed
        voucher = self.voucher_key_id.encode()
        return (signed + (b'\x01' if self.attester_only else b'\x00') +
                bytes([len(self.ip)]) + self.ip + bytes([len(voucher)]) + voucher)

    @staticmethod
    def create(xmss_pk, algorithm: str, key_id: str, fee: int = 0,
               master_addr: bytes = None, attester_only: bool = False,
               ip: bytes = b'', voucher_key_id: str = ''):
        transaction = RegisterValidatorTransaction()
        if master_addr:
            transaction._data.master_addr = master_addr
        transaction._data.public_key = bytes(xmss_pk)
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
        if find_by_address(registry, self.addr_from) is not None:
            logger.warning('[RegisterValidatorTransaction] already registered')
            return False
        # key_id identifies a signer in the finality keyring, so it must be
        # unique chain-wide: a duplicate id would shadow an honest validator.
        if find_by_key_id(registry, self.key_id) is not None:
            logger.warning('[RegisterValidatorTransaction] duplicate key_id')
            return False
        # One IP backs one node. Without this, a single host could register a
        # bonded validator and up to 64 attester keys that all run on the same
        # machine and take the whole attester share.
        if self.ip and find_by_ip(registry, self.ip) is not None:
            logger.warning('[RegisterValidatorTransaction] ip already registered')
            return False
        if state_container.block_number >= pos.HARDENING_ACTIVATION_HEIGHT:
            # A full registry must reject the transaction rather than consume a
            # nonce and silently not register (L-3).
            if len(registry.entries) >= MAX_VALIDATORS:
                logger.warning('[RegisterValidatorTransaction] registry is full')
                return False
            if self.attester_only:
                # An attester posts no bond and needs no coin at all. Its key
                # must still be its own (checked in _validate_custom), so the
                # earning address is bound to the key that signs the vote. The
                # tier is free, so a full tier is a hard rejection: the sender
                # keeps its nonce instead of spending it on a silent skip.
                # A key whose pay auto-staked to the bond is a proposer now, so
                # it does not hold a free slot any more.
                free = count_free_attesters(
                    registry,
                    staked_lookup=(lambda address: getattr(
                        state_container.addresses_state.get(bytes(address)),
                        'staked_balance', 0)),
                    min_stake=pos.MIN_STAKE)
                if free >= int(pos.MAX_FREE_ATTESTERS):
                    logger.warning('[RegisterValidatorTransaction] attester tier is full')
                    return False
                # A free key must not be free to multiply. A bonded validator
                # backs at most pos.MAX_ATTESTERS_PER_VOUCHER attesters, so one
                # host cannot fill the tier on its own, and the tier can grow
                # only as fast as the set that vouches for it.
                if not self.voucher_key_id:
                    logger.warning('[RegisterValidatorTransaction] attester needs a voucher')
                    return False
                voucher = find_by_key_id(registry, self.voucher_key_id)
                if voucher is None:
                    logger.warning('[RegisterValidatorTransaction] voucher is not registered')
                    return False
                if bool(getattr(voucher, 'slashed', False)) or \
                        int(getattr(voucher, 'deregistered_height', 0) or 0) != 0:
                    logger.warning('[RegisterValidatorTransaction] voucher is not active')
                    return False
                voucher_state = state_container.addresses_state[bytes(voucher.address)]
                if int(getattr(voucher_state, 'staked_balance', 0) or 0) < int(pos.MIN_STAKE):
                    logger.warning('[RegisterValidatorTransaction] voucher is not bonded')
                    return False
                used = count_by_voucher(registry, self.voucher_key_id)
                if used >= int(pos.MAX_ATTESTERS_PER_VOUCHER):
                    logger.warning('[RegisterValidatorTransaction] voucher is full')
                    return False
                # The first slot of a voucher is free. Every later one is paid
                # for: the deposit is held on the entry and returns on exit.
                if int(state_container.addresses_state[self.addr_from].balance) < \
                        pos.attester_deposit(used):
                    logger.warning('[RegisterValidatorTransaction] attester deposit not met')
                    return False
                return True
            # Registration bond (H-1). Free registration let an attacker fill
            # the registry with keys generated offline, and every validator then
            # pays a state proof per entry on every block. The bond is credited
            # to the registrant's staked balance, so it is refundable through the
            # normal unbonding path and counts toward consensus weight.
            if state_container.addresses_state[self.addr_from].balance < \
                    int(pos.REGISTRATION_BOND):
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
        voucher = self.voucher_key_id if self.attester_only else ''
        deposit = 0
        if bond_active and self.attester_only:
            # The slot count is read here as well: apply must move the same coin
            # that validation required, whatever the batch order was.
            deposit = pos.attester_deposit(
                count_by_voucher(state_container.validator_registry, voucher))
        added = add_entry(state_container.validator_registry, self.addr_from,
                          self.PK, self.algorithm, self.key_id, self.attester_only,
                          self.ip, voucher, deposit)
        if not added and bond_active:
            # Validation already rejected a full or duplicate registry, so this
            # can only be an inconsistent batch: fail closed.
            logger.warning('[RegisterValidatorTransaction] registry rejected the entry')
            return False
        address_state = state_container.addresses_state[self.addr_from]
        if added and bond_active and not self.attester_only:
            bond = int(pos.REGISTRATION_BOND)
            address_state.update_balance(state_container, bond, subtract=True)
            address_state.update_staked_balance(bond)
        if added and deposit:
            # Held, not staked: the deposit earns nothing and carries no weight.
            address_state.update_balance(state_container, deposit, subtract=True)
        state_container.paginated_tx_hash.insert(address_state, self.txhash)
        return self._apply_state_changes_for_PK(state_container)

    def revert(self, state, state_container) -> bool:
        registry = state_container.validator_registry
        deposit = 0
        for index, entry in enumerate(registry.entries):
            if bytes(entry.address) == self.addr_from:
                deposit = int(getattr(entry, 'deposit', 0) or 0)
                del registry.entries[index]
                break
        address_state = state_container.addresses_state[self.addr_from]
        if self._bond_active(state_container) and not self.attester_only:
            bond = int(pos.REGISTRATION_BOND)
            address_state.update_staked_balance(bond, subtract=True)
            address_state.update_balance(state_container, bond)
        if deposit:
            address_state.update_balance(state_container, deposit)
        state_container.paginated_tx_hash.remove(address_state, self.txhash)
        return self._revert_state_changes_for_PK(state_container)
