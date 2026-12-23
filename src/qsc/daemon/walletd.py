# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from concurrent.futures import ThreadPoolExecutor

import argparse
import functools
import os
import logging
import threading
import grpc
from typing import Optional
from time import sleep
try:
    from daemonize import Daemonize
except ImportError:  # Windows has no fcntl, which daemonize needs.
    Daemonize = None

from qsc.crypto.qrllib_compat import hstr2bin, bin2hstr
from qsc.crypto.misc import address_from_pk

from qsc.core import config
from qsc.core.misc.grpc_config import channel
from qsc.core.security import (BearerAuthInterceptor, bind_api_port,
                               validate_api_security)
from qsc.core.AddressState import AddressState
from qsc.daemon.helper import logger
from qsc.daemon.helper.DaemonHelper import WalletDecryptionError, Wallet, UNRESERVED_OTS_INDEX_START
from qsc.services.WalletAPIService import WalletAPIService
from qsc.generated import qsc_pb2, qsc_pb2_grpc, qscwallet_pb2
from qsc.generated.qscwallet_pb2_grpc import add_WalletAPIServicer_to_server
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.core.txs.MessageTransaction import MessageTransaction
from qsc.core.txs.SlaveTransaction import SlaveTransaction
from qsc.core.txs.TokenTransaction import TokenTransaction
from qsc.core.txs.TransferTokenTransaction import TransferTokenTransaction
from qsc.crypto.slhdsa import is_slhdsa_key, SCHEMES as SLHDSA_SCHEMES, KeyPair as SLHDSAKey

CONNECTION_TIMEOUT = 30
config.create_path(config.user.wallet_dir)
pid = os.path.join(config.user.wallet_dir, 'qsc_walletd.pid')


def ots_locked(method):
    """
    Serialize a wallet method that selects, signs with, and persists an OTS
    index. Without this, concurrent requests for the same address share the
    ``lru_cache``-d key returned by ``Wallet.get_key_by_index`` and can each
    read the same ``ots_index``, signing two different transactions with the
    same one-time key.
    """
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._tx_lock:
            return method(self, *args, **kwargs)
    return wrapper


class WalletD:
    def __init__(self):
        self._wallet_path = os.path.join(config.user.wallet_dir, 'walletd.json')
        self._public_stub = qsc_pb2_grpc.PublicAPIStub(channel(config.user.public_api_server))
        self._wallet = None
        self._passphrase = None
        # Reentrant: signing entry points (relay_*/add_new_address_with_slaves)
        # and the inner sign_and_push_transaction all take this lock.
        self._tx_lock = threading.RLock()
        self.load_wallet()

    def to_plain_blocks(self, block):
        pheader = qscwallet_pb2.PlainBlockHeader()
        pheader.hash_header = bin2hstr(block.header.hash_header)
        pheader.block_number = block.header.block_number
        pheader.timestamp_seconds = block.header.timestamp_seconds
        pheader.hash_header_prev = bin2hstr(block.header.hash_header_prev)
        pheader.reward_block = block.header.reward_block
        pheader.reward_fee = block.header.reward_fee
        pheader.merkle_root = bin2hstr(block.header.merkle_root)
        pheader.version = block.header.version
        pheader.round = block.header.round

        pblock = qscwallet_pb2.PlainBlock()
        pblock.header.MergeFrom(pheader)

        for tx in block.transactions:
            pblock.transactions.extend([self.to_plain_transaction(tx)])

        for genesis_balance in block.genesis_balance:
            pgb = qscwallet_pb2.PlainGenesisBalance()
            pgb.address = self.address_to_qaddress(genesis_balance.address)
            pgb.balance = genesis_balance.balance
            pblock.genesis_balance.extend([pgb])

        return pblock

    @staticmethod
    def to_plain_address_amount(address_amount):
        am = qscwallet_pb2.PlainAddressAmount()
        am.address = bin2hstr(address_amount.address)
        am.amount = address_amount.amount
        return am

    def to_plain_transaction(self, tx):
        ptx = qscwallet_pb2.PlainTransaction()
        if not tx.WhichOneof('transactionType'):
            return ptx
        if tx.master_addr:
            ptx.master_addr = self.address_to_qaddress(tx.master_addr)
        ptx.fee = tx.fee
        ptx.public_key = bin2hstr(tx.public_key)
        ptx.signature = bin2hstr(tx.signature)
        ptx.nonce = tx.nonce
        ptx.transaction_hash = bin2hstr(tx.transaction_hash)
        if tx.WhichOneof('transactionType') != 'coinbase':
            ptx.signer_addr = self.get_address_from_pk(ptx.public_key)

        if tx.WhichOneof('transactionType') == "transfer":
            ptx.transfer.amounts.extend(tx.transfer.amounts)
            for addr in tx.transfer.addrs_to:
                ptx.transfer.addrs_to.extend([self.address_to_qaddress(addr)])

        elif tx.WhichOneof('transactionType') == 'coinbase':
            ptx.coinbase.addr_to = self.address_to_qaddress(tx.coinbase.addr_to)
            ptx.coinbase.amount = tx.coinbase.amount

        elif tx.WhichOneof('transactionType') == 'latticePK':
            ptx.latticePK.kyber_pk = bin2hstr(tx.latticePK.pk1)
            ptx.latticePK.dilithium_pk = bin2hstr(tx.latticePK.pk2)

        elif tx.WhichOneof('transactionType') == 'message':
            ptx.message.message_hash = bin2hstr(tx.message.message_hash)

        elif tx.WhichOneof('transactionType') == 'token':
            try:
                ptx.token.symbol = tx.token.symbol.decode()
            except UnicodeDecodeError:
                ptx.token.symbol = bin2hstr(tx.token.symbol)
            except Exception:
                ptx.token.symbol = str(tx.token.symbol)
            try:
                ptx.token.name = tx.token.name.decode()
            except UnicodeDecodeError:
                ptx.token.name = bin2hstr(tx.token.name)
            except Exception:
                ptx.token.name = str(tx.token.name)

            ptx.token.owner = self.address_to_qaddress(tx.token.owner)
            ptx.token.decimals = tx.token.decimals
            for initial_balance in tx.token.initial_balances:
                ptx.token.initial_balances.extend([self.to_plain_address_amount(initial_balance)])

        elif tx.WhichOneof('transactionType') == 'transfer_token':
            ptx.transfer_token.token_txhash = bin2hstr(tx.transfer_token.token_txhash)
            ptx.transfer_token.addrs_to.extend(self.addresses_to_qaddress(tx.transfer_token.addrs_to))
            ptx.transfer_token.amounts.extend(tx.transfer_token.amounts)

        elif tx.WhichOneof('transactionType') == 'slave':
            for slave_pk in tx.slave.slave_pks:
                ptx.slave.slave_pks.extend([bin2hstr(slave_pk)])
            ptx.slave.access_types.extend(tx.slave.access_types)

        return ptx

    def generate_slave_tx(self, signer_pk: bytes, slave_pk_list: list, master_addr=None):
        return SlaveTransaction.create(slave_pks=slave_pk_list,
                                       access_types=[0] * len(slave_pk_list),
                                       fee=0,
                                       public_key=signer_pk,
                                       master_addr=master_addr)

    def load_wallet(self):
        self._wallet = Wallet(self._wallet_path)

    @staticmethod
    def address_to_qaddress(address: bytes):
        return 'Q' + bin2hstr(address)

    @staticmethod
    def addresses_to_qaddress(addresses: list):
        qaddresses = []
        for address in addresses:
            qaddresses.append(WalletD.address_to_qaddress(address))
        return qaddresses

    @staticmethod
    def qaddress_to_address(qaddress: str) -> bytes:
        if not qaddress:
            return qaddress
        return bytes(hstr2bin(qaddress[1:]))

    @staticmethod
    def qaddresses_to_address(qaddresses: list) -> list:
        if not qaddresses:
            return qaddresses
        addresses = []
        for qaddress in qaddresses:
            addresses.append(WalletD.qaddress_to_address(qaddress))
        return addresses

    def authenticate(self):
        if not self._passphrase:
            if self._wallet.is_encrypted():
                raise ValueError('Failed: Passphrase Missing')

    def _encrypt_last_item(self):
        if not self._passphrase:
            return
        self._wallet.encrypt_item(len(self._wallet.address_items) - 1, self._passphrase)

    def _get_wallet_index_key(self, signer_address: str, ots_index: int):
        index, _ = self._wallet.get_address_item(signer_address)
        if index is None:
            raise Exception("Signer Address Not Found %s" % signer_address)
        key = self._wallet.get_key_by_index(index, self._passphrase)
        if ots_index > 0:
            key.set_ots_index(ots_index)
        return index, key

    def get_pk_list_from_key_list(self, slave_key_list):
        return [key.pk for key in slave_key_list]

    def add_new_address(self, height=0, hash_function=None) -> str:
        self.authenticate()

        if not hash_function or hash_function == 'daily':
            hash_function = config.user.daily_signature_scheme
        elif hash_function == 'critical':
            hash_function = config.user.critical_signature_scheme

        self._wallet.add_new_address(height, hash_function, True)
        self._encrypt_last_item()
        self._wallet.save()
        logger.info("Added New Address")
        return self._wallet.address_items[-1].qaddress

    @ots_locked
    def add_new_address_with_slaves(self,
                                    height=0,
                                    number_of_slaves=config.user.number_of_slaves,
                                    hash_function=None) -> str:
        self.authenticate()

        if not hash_function or hash_function == 'daily':
            hash_function = config.user.daily_signature_scheme
        elif hash_function == 'critical':
            hash_function = config.user.critical_signature_scheme

        if hash_function in SLHDSA_SCHEMES:
            # Stateless keys need no slave trees; a plain address is enough.
            return self.add_new_address(height, hash_function)

        if height < 6:
            raise Exception("Height cannot be less than 6")

        if not number_of_slaves:
            number_of_slaves = config.user.number_of_slaves

        if number_of_slaves > 100:
            raise Exception("Number of slaves cannot be more than 100")

        key = self._wallet.add_new_address(height, hash_function, True)
        slave_key_list = self._wallet.add_slave(index=-1,
                                                 height=height,
                                                 number_of_slaves=number_of_slaves,
                                                 hash_function=hash_function,
                                                 force=True)
        self._encrypt_last_item()

        slave_pk_list = self.get_pk_list_from_key_list(slave_key_list)
        slave_tx = self.generate_slave_tx(key.pk, slave_pk_list)
        self.sign_and_push_transaction(slave_tx, key, -1)

        self._wallet.save()
        logger.info("Added New Address With Slaves")
        return self._wallet.address_items[-1].qaddress

    def add_address_from_seed(self, seed=None, hash_function=None, index=0,
                              passphrase='') -> str:
        self.authenticate()

        if not self._wallet.is_encrypted() or not self._passphrase:
            raise ValueError("Wallet must be encrypted to store a phrase-backed address")
        if seed is None or not str(seed).strip():
            raise ValueError("Seed is required")
        seed = str(seed).strip()
        if len(seed.split()) > 1:
            self._wallet.add_new_address(0, hash_function, True, mnemonic=seed,
                                         index=index, passphrase=passphrase)
        else:
            lowered = seed.lower()
            try:
                raw = bytes.fromhex(lowered)
            except ValueError:
                raise ValueError("Seed must be a 24-word phrase or a hexseed")
            if len(raw) == 128:
                key = SLHDSAKey.from_secret_key(raw, 'slh_dsa_sha2_256s')
            else:
                raise ValueError("Hexseed import supports SLH-DSA 128-byte keys only")
            self._wallet.append_key(key)
        self._encrypt_last_item()
        self._wallet.save()
        logger.info("Added Address From Seed")
        return self._wallet.address_items[-1].qaddress

    def list_address(self) -> list:
        self.authenticate()

        addresses = []
        for item in self._wallet.address_items:
            addresses.append(item.qaddress)

        return addresses

    def remove_address(self, qaddress: str) -> bool:
        self.authenticate()
        if self._wallet.remove(qaddress):
            logger.info("Removed Address %s", qaddress)
            return True

        return False

    def validate_address(self, qaddress: str) -> bool:
        try:
            return AddressState.address_is_valid(bytes(hstr2bin(qaddress[1:])))
        except Exception:
            return False

    def get_recovery_seeds(self, qaddress: str):
        self.authenticate()

        key = self._wallet.get_key_by_qaddress(qaddress, self._passphrase)
        if key:
            logger.info("Recovery seeds requested for %s", qaddress)
            return key.hexseed, key.mnemonic

        raise ValueError("No such address found in wallet")

    def get_wallet_info(self):
        self.authenticate()

        return self._wallet.wallet_info()

    def get_address_state(self, qaddress: str) -> AddressState:
        request = qsc_pb2.GetAddressStateReq(address=bytes(hstr2bin(qaddress[1:])))

        resp = self._public_stub.GetAddressState(request=request)
        return AddressState(resp.state)

    def _base_fee(self) -> int:
        try:
            info = self._public_stub.GetNodeState(qsc_pb2.GetNodeStateReq()).info
            return int(info.base_fee)
        except Exception:
            return 0

    def _signed_size_estimate(self, tx, key, signing_height, fee=None):
        """Serialized size of ``tx`` once signed, without signing it.

        The signature and its envelope fields are added by ``tx.sign`` after
        the fee is chosen. Use a placeholder of the exact signature length and
        the committed hash length, so the base fee covers the signed bytes.
        """
        from qsc.core.txs.Transaction import (scheme_tag_activation_height,
                                               tx_version_at)
        from qsc.crypto.slhdsa import scheme_from_public_key, scheme_id
        scheme = (getattr(key, 'scheme', None)
                  or getattr(key, 'hash_function', None)
                  or scheme_from_public_key(tx.PK))
        if scheme not in SLHDSA_SCHEMES:
            raise ValueError('Unsupported signature scheme: %r' % (scheme,))
        candidate = qsc_pb2.Transaction()
        candidate.CopyFrom(tx.pbdata)
        version = tx_version_at(signing_height)
        candidate.version = version
        candidate.signature_scheme = (scheme_id(scheme)
                                      if signing_height >= scheme_tag_activation_height()
                                      else 0)
        candidate.signature = b'\x00' * int(SLHDSA_SCHEMES[scheme].SIGNATURE_SIZE)
        candidate.transaction_hash = b'\x00' * (64 if version >= 2 else 32)
        if fee is not None:
            candidate.fee = int(fee)
        return candidate.ByteSize()

    def _required_base_fee(self, tx, key, signing_height) -> int:
        base_fee = self._base_fee()
        if base_fee <= 0:
            return 0
        fee = max(int(tx.fee), 0)
        for _ in range(8):
            required = base_fee * self._signed_size_estimate(
                tx, key, signing_height, fee=fee)
            if required <= fee:
                return fee
            fee = required
        return base_fee * self._signed_size_estimate(
            tx, key, signing_height, fee=fee)

    def ensure_base_fee(self, tx, key=None, signing_height=None):
        if key is not None and signing_height is not None:
            required = self._required_base_fee(tx, key, signing_height)
        else:
            required = self._base_fee() * tx.size
        if tx.fee < required:
            tx._data.fee = required

    def _next_block_height(self) -> int:
        try:
            return int(self.get_height()) + 1
        except Exception:
            from qsc.core import chainid
            return chainid.next_block_height()

    @ots_locked
    def sign_and_push_transaction(self,
                                  tx,
                                  key,
                                  index,
                                  group_index=None,
                                  slave_index=None,
                                  enable_save=True):
        logger.info("Signing %s transaction by %s | OTS index %s", tx.type, key.qaddress, key.ots_index)

        # Reserve the one-time key *before* signing: persist the next index
        # first, so a crash between signing and writing the wallet cannot leave
        # the just-used index on disk as "next unused" (which would reuse the
        # key on the next start). Signing advances key.ots_index to exactly the
        # reserved value, so the persisted state matches the on-chain state.
        if enable_save and not is_slhdsa_key(key):
            reserved_index = key.ots_index + 1
            if slave_index is None:  # noqa
                self._wallet.set_ots_index(index, reserved_index)
            else:
                self._wallet.set_slave_ots_index(index, group_index, slave_index, reserved_index)

        # A transaction is only valid with nonce = committed nonce + 1. The
        # wallet daemon builds the raw transaction, so it must fill this in
        # before computing the signed-size base fee and before signing.
        try:
            signer_state = self.get_address_state(key.qaddress)
            tx._data.nonce = int(signer_state.nonce) + 1
        except Exception:
            tx._data.nonce = max(1, int(getattr(tx._data, 'nonce', 0)) + 1)
        signing_height = self._next_block_height()
        self.ensure_base_fee(tx, key=key, signing_height=signing_height)
        tx.sign(key, height=signing_height)
        base_fee = self._base_fee()
        if base_fee > 0 and int(tx.fee) < base_fee * int(tx.size):
            raise Exception('Transaction fee does not cover its signed size')
        if not tx.validate(True, height=signing_height):
            raise Exception("Invalid Transaction")

        push_transaction_req = qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata)
        push_transaction_resp = self._public_stub.PushTransaction(push_transaction_req, timeout=CONNECTION_TIMEOUT)
        if push_transaction_resp.error_code != qsc_pb2.PushTransactionResp.SUBMITTED:
            raise Exception(push_transaction_resp.error_description)

    def try_txn_with_last_slave(self, item, index, group_index, key=None):
        slave = item.slaves[group_index][-1]

        # Ignore usage of last 5 ots indexes for the last slave in slave group
        if slave.index >= 2 ** slave.height - 5:
            return None

        slave_index = len(item.slaves[group_index]) - 1
        slave_address_state = self.get_address_state(slave.qaddress)

        ots_index = slave_address_state.get_unused_ots_index(slave.index)

        if ots_index is None:  # noqa
            self._wallet.set_slave_ots_index(index,
                                             group_index,
                                             slave_index,
                                             2 ** slave.height)
            return None
        if not key:
            target_address_item = slave
            if self._passphrase:
                target_address_item = self._wallet.decrypt_address_item(slave, self._passphrase)
            key = self._wallet.get_key_by_item(target_address_item, ots_index)
        else:
            key.set_ots_index(ots_index)

        return key

    def is_slave(self, master_address: bytes, slave_pk: bytes) -> bool:
        request = qsc_pb2.IsSlaveReq(master_address=master_address,
                                     slave_pk=slave_pk)

        resp = self._public_stub.IsSlave(request=request)
        return resp.result

    def get_unused_ots_index(self, address: bytes, unused_ots_index_from: int) -> Optional[int]:
        request = qsc_pb2.GetOTSReq(address=address,
                                    unused_ots_index_from=unused_ots_index_from)
        resp = self._public_stub.GetOTS(request=request)
        if not resp.unused_ots_index_found:
            return None
        return resp.next_unused_ots_index

    def get_slave(self, master_qaddress):
        index, item = self._wallet.get_address_item(master_qaddress)
        if index is None:
            raise Exception("Signer Address Not Found %s" % master_qaddress)

        # Should we check available OTS for master
        # Get slave list using address state
        address_state = self.get_address_state(master_qaddress)

        slave = item.slaves[-1][0]
        if not address_state.validate_slave_with_access_type(str(bytes(hstr2bin(slave.pk))), [0]):
            if len(item.slaves) == 1:
                qaddress = item.qaddress
                target_address_item = item
                group_index = None
            else:
                qaddress = item.slaves[-2][-1].qaddress
                target_address_item = item.slaves[-2][-1]
                group_index = -2

            address_state = self.get_address_state(qaddress)
            ots_index = address_state.get_unused_ots_index()

            if ots_index >= UNRESERVED_OTS_INDEX_START:
                raise Exception('Fatal Error!!! No reserved OTS index found')

            if self._passphrase:
                target_address_item = self._wallet.decrypt_address_item(target_address_item, self._passphrase)

            key = self._wallet.get_key_by_item(target_address_item, ots_index)

            slaves_pk = [bytes(hstr2bin(slave_item.pk)) for slave_item in item.slaves[-1]]
            tx = self.generate_slave_tx(key.pk,
                                        slaves_pk,
                                        self.qaddress_to_address(master_qaddress))

            self.sign_and_push_transaction(tx,
                                           key,
                                           index,
                                           enable_save=False)

            if len(item.slaves) > 1:
                if self.try_txn_with_last_slave(item, index, group_index, key):
                    return index, len(item.slaves) - 2, len(item.slaves[group_index]) - 1, key

        else:
            if len(item.slaves) > 1:
                group_index = len(item.slaves) - 2
                key = self.try_txn_with_last_slave(item, index, group_index)
                if key:
                    return index, group_index, len(item.slaves[group_index]) - 1, key
            group_index = len(item.slaves) - 1
            last_slaves = item.slaves[-1]
            for slave_index, slave in enumerate(last_slaves):
                # Check if all ots index has been marked as used
                if slave.index > 2 ** slave.height - 1:
                    continue

                # Ignore usage of last 5 ots indexes for the last slave in slave group
                if slave_index + 1 == len(last_slaves) and slave.index >= 2 ** slave.height - 5:
                    continue

                if self._passphrase:
                    slave = self._wallet.decrypt_address_item(slave, self._passphrase)

                slave_address_state = self.get_address_state(slave.qaddress)

                if slave_index + 1 == len(last_slaves) and slave.index > 2 ** slave.height - 100:

                    ots_index = slave_address_state.get_unused_ots_index(0)
                    if ots_index >= UNRESERVED_OTS_INDEX_START:
                        raise Exception("Fatal Error, no unused reserved OTS index")

                    curr_slave_key = self._wallet.get_key_by_item(slave, ots_index)

                    slave_key_list = self._wallet.add_slave(index=index,
                                                             height=slave.height,
                                                             number_of_slaves=config.user.number_of_slaves,
                                                             passphrase=self._passphrase,
                                                             force=True)
                    slave_pk_list = self.get_pk_list_from_key_list(slave_key_list)

                    tx = self.generate_slave_tx(bytes(hstr2bin(slave.pk)),
                                                slave_pk_list,
                                                self.qaddress_to_address(item.qaddress))

                    self.sign_and_push_transaction(tx,
                                                   curr_slave_key,
                                                   index,
                                                   enable_save=False)

                ots_index = slave_address_state.get_unused_ots_index(slave.index)

                if ots_index is None:  # noqa
                    self._wallet.set_slave_ots_index(index,
                                                     group_index,
                                                     slave_index,
                                                     2 ** slave.height)
                    continue

                slave_key = self._wallet.get_key_by_item(slave, ots_index)

                return index, group_index, slave_index, slave_key

        return index, -1, -1, None

    def get_slave_key(self, master_qaddress):
        index, group_index, slave_index, slave_key = self.get_slave(master_qaddress)

        return index, group_index, slave_index, slave_key

    def get_slave_list(self, qaddress) -> list:
        self.authenticate()
        _, addr_item = self._wallet.get_address_item(qaddress)
        if addr_item is None:
            raise Exception("Address Not Found %s" % qaddress)
        return addr_item.slaves

    def verify_ots(self, signer_address, key, user_ots_index):
        if is_slhdsa_key(key):
            # SLH-DSA is stateless: there is no one-time-signature index.
            return
        addr_state = self.get_address_state(signer_address)

        verified_ots_index = self.get_unused_ots_index(addr_state.address, key.ots_index)

        if verified_ots_index is None:  # noqa
            raise Exception("No Unused OTS key found")

        # The top keys are reserved for the final "transfer all" sweep; a normal
        # transaction must not consume them or the funds could be locked once the
        # key space is exhausted. Check the explicitly requested index too, so a
        # daemon client cannot bypass the reserve. A wallet may reserve more than
        # the protocol minimum, but never fewer.
        reserved = max(config.user.reserved_ots_keys, config.RESERVED_OTS_KEYS)
        reserved_from = key.number_signatures - reserved

        def _check_reserved(index_to_use):
            if index_to_use >= reserved_from:
                raise Exception(
                    "Address %s has no spendable OTS keys left (only the reserved "
                    "key for the final transfer-all remains). Use transfer_all to "
                    "move the funds to a new address." % signer_address)

        if user_ots_index > 0:
            _check_reserved(key.ots_index)
            if verified_ots_index != key.ots_index:
                raise Exception("Used OTS Index %s" % user_ots_index)
        else:
            _check_reserved(verified_ots_index)
            key.set_ots_index(verified_ots_index)

    @ots_locked
    def transfer_all(self, signer_address: str, target_address: str, fee: int):
        """
        Sweep the entire balance of ``signer_address`` to ``target_address``.

        A bounded (stateful) address can only sign ``2**height`` transactions; once every
        one-time key has been used no further transaction can be produced and
        the coins are locked forever. This uses the address's reserved OTS keys
        (the top ``config.RESERVED_OTS_KEYS``) to move everything out, and is the
        intended recovery path once normal transactions are no longer possible.

        The keys are consumed in order: if an attempt fails the wallet's index
        has already advanced, so the next attempt uses the next reserved key
        instead of rewinding (a stateful key cannot rewind, and re-signing with the same
        key after an ambiguous broadcast could leak it). This gives a few
        retries before the address is truly exhausted.
        """
        index, item = self._wallet.get_address_item(signer_address)
        if index is None:
            raise Exception("Signer Address Not Found %s" % signer_address)

        if self.qaddress_to_address(target_address) == self.qaddress_to_address(signer_address):
            raise Exception("Cannot sweep an address to itself")

        balance = self.get_balance(signer_address)
        key = self._wallet.get_key_by_index(index, self._passphrase)
        try:
            signer_state = self.get_address_state(signer_address)
            nonce = int(signer_state.nonce) + 1
        except Exception:
            signer_state = None
            nonce = max(1, int(getattr(key, 'nonce', 0)) + 1)
        signing_height = self._next_block_height()

        # Reconcile with on-chain OTS usage rather than trusting the (possibly
        # stale, e.g. restored-wallet) local index: pick the lowest reserved key
        # that is neither used on-chain nor below the wallet's local index (which
        # may be ahead after a previous attempt). Never sign with an already-used
        # key - that would leak the private key.
        if not is_slhdsa_key(key):
            if signer_state is None:
                raise Exception('Cannot read the address state for the OTS sweep index')
            sweep_index = AddressState.find_unused_reserved_ots_index(
                signer_state.ots_bitfield, key.number_signatures, key.ots_index)
            if sweep_index is None:
                raise Exception("No unused reserved OTS key left for a sweep; address %s is exhausted" % signer_address)
            key.set_ots_index(sweep_index)

        # Size the fee from a valid transfer and iterate until the sweep amount
        # matches the fee, so the signed transfer covers its own size and the
        # whole balance leaves the account.
        effective_fee = int(fee)
        amount = balance - effective_fee
        tx = None
        for _ in range(8):
            if amount <= 0:
                raise Exception("Balance (%s) is not enough to cover the fee (%s)"
                                % (balance, effective_fee))
            tx = TransferTransaction.create(addrs_to=[self.qaddress_to_address(target_address)],
                                            amounts=[amount],
                                            message_data=None,
                                            fee=effective_fee,
                                            public_key=key.pk)
            tx._data.nonce = nonce
            required = self._required_base_fee(tx, key, signing_height)
            if required <= effective_fee:
                break
            effective_fee = required
            amount = balance - effective_fee
        if tx is None or amount <= 0:
            raise Exception("Balance (%s) is not enough to cover the fee (%s)"
                            % (balance, effective_fee))
        tx = TransferTransaction.create(addrs_to=[self.qaddress_to_address(target_address)],
                                        amounts=[amount],
                                        message_data=None,
                                        fee=effective_fee,
                                        public_key=key.pk)
        tx._data.nonce = nonce

        self.sign_and_push_transaction(tx, key, index)

        return self.to_plain_transaction(tx.pbdata)

    @ots_locked
    def relay_transfer_txn(self,
                           qaddresses_to: list,
                           amounts: list,
                           fee: int,
                           master_qaddress,
                           signer_address: str,
                           ots_index: int):
        self.authenticate()
        index, key = self._get_wallet_index_key(signer_address, ots_index)
        self.verify_ots(signer_address, key, user_ots_index=ots_index)

        tx = TransferTransaction.create(addrs_to=self.qaddresses_to_address(qaddresses_to),
                                        amounts=amounts,
                                        message_data=None,
                                        fee=fee,
                                        public_key=key.pk,
                                        master_addr=self.qaddress_to_address(master_qaddress))

        self.sign_and_push_transaction(tx, key, index)

        return self.to_plain_transaction(tx.pbdata)

    @ots_locked
    def relay_transfer_txn_by_slave(self,
                                    qaddresses_to: list,
                                    amounts: list,
                                    fee: int,
                                    master_qaddress):
        self.authenticate()
        index, group_index, slave_index, slave_key = self.get_slave_key(master_qaddress)
        if slave_index == -1:
            raise Exception("No Slave Found")

        tx = TransferTransaction.create(addrs_to=self.qaddresses_to_address(qaddresses_to),
                                        amounts=amounts,
                                        message_data=None,
                                        fee=fee,
                                        public_key=slave_key.pk,
                                        master_addr=self.qaddress_to_address(master_qaddress))

        self.sign_and_push_transaction(tx, slave_key, index, group_index, slave_index)

        return self.to_plain_transaction(tx.pbdata)

    @ots_locked
    def relay_message_txn(self,
                          message: str,
                          fee: int,
                          master_qaddress,
                          signer_address: str,
                          ots_index: int):
        self.authenticate()
        index, key = self._get_wallet_index_key(signer_address, ots_index)
        self.verify_ots(signer_address, key, user_ots_index=ots_index)

        tx = MessageTransaction.create(message_hash=message.encode(),
                                       addr_to=None,
                                       fee=fee,
                                       public_key=key.pk,
                                       master_addr=self.qaddress_to_address(master_qaddress))

        self.sign_and_push_transaction(tx, key, index)

        return self.to_plain_transaction(tx.pbdata)

    @ots_locked
    def relay_message_txn_by_slave(self,
                                   message: str,
                                   fee: int,
                                   master_qaddress):
        self.authenticate()
        index, group_index, slave_index, slave_key = self.get_slave_key(master_qaddress)
        if slave_index == -1:
            raise Exception("No Slave Found")

        tx = MessageTransaction.create(message_hash=message.encode(),
                                       addr_to=None,
                                       fee=fee,
                                       public_key=slave_key.pk,
                                       master_addr=self.qaddress_to_address(master_qaddress))

        self.sign_and_push_transaction(tx, slave_key, index, group_index, slave_index)

        return self.to_plain_transaction(tx.pbdata)

    @ots_locked
    def relay_token_txn(self,
                        symbol: str,
                        name: str,
                        owner_qaddress: str,
                        decimals: int,
                        qaddresses: list,
                        amounts: list,
                        fee: int,
                        master_qaddress,
                        signer_address: str,
                        ots_index: int):
        self.authenticate()

        if len(qaddresses) != len(amounts):
            raise Exception("Number of Addresses & Amounts Mismatch")

        index, key = self._get_wallet_index_key(signer_address, ots_index)
        self.verify_ots(signer_address, key, user_ots_index=ots_index)

        initial_balances = []
        for idx, qaddress in enumerate(qaddresses):
            initial_balances.append(qsc_pb2.AddressAmount(address=self.qaddress_to_address(qaddress),
                                                          amount=amounts[idx]))
        tx = TokenTransaction.create(symbol=symbol.encode(),
                                     name=name.encode(),
                                     owner=self.qaddress_to_address(owner_qaddress),
                                     decimals=decimals,
                                     initial_balances=initial_balances,
                                     fee=fee,
                                     public_key=key.pk,
                                     master_addr=self.qaddress_to_address(master_qaddress))

        self.sign_and_push_transaction(tx, key, index)

        return self.to_plain_transaction(tx.pbdata)

    @ots_locked
    def relay_token_txn_by_slave(self,
                                 symbol: str,
                                 name: str,
                                 owner_qaddress: str,
                                 decimals: int,
                                 qaddresses: list,
                                 amounts: list,
                                 fee: int,
                                 master_qaddress):
        self.authenticate()

        if len(qaddresses) != len(amounts):
            raise Exception("Number of Addresses & Amounts Mismatch")

        index, group_index, slave_index, slave_key = self.get_slave_key(master_qaddress)
        if slave_index == -1:
            raise Exception("No Slave Found")

        initial_balances = []
        for idx, qaddress in enumerate(qaddresses):
            initial_balances.append(qsc_pb2.AddressAmount(address=self.qaddress_to_address(qaddress),
                                                          amount=amounts[idx]))
        tx = TokenTransaction.create(symbol=symbol.encode(),
                                     name=name.encode(),
                                     owner=self.qaddress_to_address(owner_qaddress),
                                     decimals=decimals,
                                     initial_balances=initial_balances,
                                     fee=fee,
                                     public_key=slave_key.pk,
                                     master_addr=self.qaddress_to_address(master_qaddress))

        self.sign_and_push_transaction(tx, slave_key, index, group_index, slave_index)

        return self.to_plain_transaction(tx.pbdata)

    @ots_locked
    def relay_transfer_token_txn(self,
                                 qaddresses_to: list,
                                 amounts: list,
                                 token_txhash: str,
                                 fee: int,
                                 master_qaddress,
                                 signer_address: str,
                                 ots_index: int):
        self.authenticate()
        index, key = self._get_wallet_index_key(signer_address, ots_index)
        self.verify_ots(signer_address, key, user_ots_index=ots_index)

        tx = TransferTokenTransaction.create(token_txhash=bytes(hstr2bin(token_txhash)),
                                             addrs_to=self.qaddresses_to_address(qaddresses_to),
                                             amounts=amounts,
                                             fee=fee,
                                             public_key=key.pk,
                                             master_addr=self.qaddress_to_address(master_qaddress))

        self.sign_and_push_transaction(tx, key, index)

        return self.to_plain_transaction(tx.pbdata)

    @ots_locked
    def relay_transfer_token_txn_by_slave(self,
                                          qaddresses_to: list,
                                          amounts: list,
                                          token_txhash: str,
                                          fee: int,
                                          master_qaddress):
        self.authenticate()
        index, group_index, slave_index, slave_key = self.get_slave_key(master_qaddress)
        if slave_index == -1:
            raise Exception("No Slave Found")

        tx = TransferTokenTransaction.create(token_txhash=bytes(hstr2bin(token_txhash)),
                                             addrs_to=self.qaddresses_to_address(qaddresses_to),
                                             amounts=amounts,
                                             fee=fee,
                                             public_key=slave_key.pk,
                                             master_addr=self.qaddress_to_address(master_qaddress))

        self.sign_and_push_transaction(tx, slave_key, index, group_index, slave_index)

        return self.to_plain_transaction(tx.pbdata)

    @ots_locked
    def relay_slave_txn(self,
                        slave_pks: list,
                        access_types: list,
                        fee: int,
                        master_qaddress,
                        signer_address: str,
                        ots_index: int):
        self.authenticate()
        index, key = self._get_wallet_index_key(signer_address, ots_index)
        self.verify_ots(signer_address, key, user_ots_index=ots_index)

        tx = SlaveTransaction.create(slave_pks=slave_pks,
                                     access_types=access_types,
                                     fee=fee,
                                     public_key=key.pk,
                                     master_addr=self.qaddress_to_address(master_qaddress))

        self.sign_and_push_transaction(tx, key, index)

        return self.to_plain_transaction(tx.pbdata)

    @ots_locked
    def relay_slave_txn_by_slave(self,
                                 slave_pks: list,
                                 access_types: list,
                                 fee: int,
                                 master_qaddress):
        self.authenticate()
        index, group_index, slave_index, slave_key = self.get_slave_key(master_qaddress)
        if slave_index == -1:
            raise Exception("No Slave Found")

        tx = SlaveTransaction.create(slave_pks=slave_pks,
                                     access_types=access_types,
                                     fee=fee,
                                     public_key=slave_key.pk,
                                     master_addr=self.qaddress_to_address(master_qaddress))

        self.sign_and_push_transaction(tx, slave_key, index, group_index, slave_index)

        return self.to_plain_transaction(tx.pbdata)

    def encrypt_wallet(self, passphrase: str):
        if self._wallet.is_encrypted():
            raise Exception('Wallet Already Encrypted')
        if not passphrase:
            raise Exception("Missing Passphrase")
        if len(self._wallet.address_items) == 0:
            raise ValueError('Cannot be encrypted as wallet does not have any address.')
        self._wallet.encrypt(passphrase)
        self._wallet.save()
        logger.info("Wallet Encrypted")

    def _clear_key_cache(self):
        clear = getattr(getattr(self._wallet, 'get_key_by_index', None),
                        'cache_clear', None)
        if callable(clear):
            try:
                clear()
            except Exception:
                pass

    def lock_wallet(self):
        if not self._wallet.is_encrypted():
            raise Exception('You cannot lock an unencrypted Wallet')

        self._passphrase = None
        self._clear_key_cache()
        logger.info("Wallet Locked")

    def unlock_wallet(self, passphrase: str):
        if not self._wallet.is_encrypted():
            raise Exception('You cannot unlock an unencrypted Wallet')

        # Verify before caching: a failed unlock must leave the daemon locked.
        try:
            self._wallet.decrypt(passphrase, first_address_only=True)
        except WalletDecryptionError:
            self._passphrase = None
            self._clear_key_cache()
            raise ValueError('Invalid Passphrase')
        except Exception:
            self._passphrase = None
            self._clear_key_cache()
            raise ValueError('Invalid Passphrase')
        self._passphrase = passphrase
        self._clear_key_cache()
        self._wallet.encrypt_item(0, passphrase)  # Re-Encrypt first address item
        logger.info("Wallet Unlocked")

    def change_passphrase(self, old_passphrase: str, new_passphrase: str):
        if len(old_passphrase) == 0:
            raise Exception('Missing Old Passphrase')

        if len(new_passphrase) == 0:
            raise Exception('Missing New Passphrase')

        if old_passphrase == new_passphrase:
            raise Exception('Old Passphrase and New Passphrase cannot be same')

        if not self._wallet:
            self.unlock_wallet(old_passphrase)
        try:
            self._wallet.decrypt(old_passphrase)
        except WalletDecryptionError:
            self._passphrase = None
            self._clear_key_cache()
            raise ValueError('Invalid Old Passphrase')
        except Exception:
            self._passphrase = None
            self._clear_key_cache()
            raise ValueError('Invalid Old Passphrase')

        self._wallet.encrypt(new_passphrase)
        self._wallet.save()
        self.lock_wallet()
        logger.info("Passphrase Changed")

    def get_mini_transactions_by_address(self, qaddress: str, item_per_page: int, page_number: int) -> tuple:
        address = self.qaddress_to_address(qaddress)
        response = self._public_stub.GetMiniTransactionsByAddress(
            qsc_pb2.GetMiniTransactionsByAddressReq(address=address,
                                                    item_per_page=item_per_page,
                                                    page_number=page_number))
        return response.mini_transactions, response.balance

    def get_transaction(self, tx_hash: str):
        txhash = bytes(hstr2bin(tx_hash))
        response = self._public_stub.GetTransaction(qsc_pb2.GetTransactionReq(tx_hash=txhash))
        block_header_hash = None
        if response.block_header_hash:
            block_header_hash = bin2hstr(response.block_header_hash)
        return self.to_plain_transaction(response.tx), str(response.confirmations), response.block_number, block_header_hash

    def get_balance(self, qaddress: str) -> int:
        address = self.qaddress_to_address(qaddress)
        response = self._public_stub.GetBalance(qsc_pb2.GetBalanceReq(address=address))
        return response.balance

    def get_total_balance(self) -> int:
        self.authenticate()

        addresses = []
        for item in self._wallet.address_items:
            addresses.append(bytes(hstr2bin(item.qaddress[1:])))

        response = self._public_stub.GetTotalBalance(qsc_pb2.GetTotalBalanceReq(addresses=addresses))
        return response.balance

    def get_ots(self, qaddress: str):
        address = self.qaddress_to_address(qaddress)
        response = self._public_stub.GetOTS(qsc_pb2.GetOTSReq(address=address))
        return response.ots_bitfield_by_page, response.next_unused_ots_index, response.unused_ots_index_found

    def get_height(self) -> int:
        response = self._public_stub.GetHeight(qsc_pb2.GetHeightReq())
        return response.height

    def get_block(self, header_hash: str):
        headerhash = bytes(hstr2bin(header_hash))
        response = self._public_stub.GetBlock(qsc_pb2.GetBlockReq(header_hash=headerhash))
        return self.to_plain_blocks(response.block)

    def get_block_by_number(self, block_number: int):
        response = self._public_stub.GetBlockByNumber(qsc_pb2.GetBlockByNumberReq(block_number=block_number))
        return self.to_plain_blocks(response.block)

    def get_address_from_pk(self, pk: str) -> str:
        return self.address_to_qaddress(address_from_pk(bytes(hstr2bin(pk))))

    def get_node_info(self):
        return self._public_stub.GetNodeState(qsc_pb2.GetNodeStateReq())


def run():
    violations = validate_api_security(config.user)
    if violations:
        raise SystemExit('Refusing to start wallet API: %s' % '; '.join(violations))
    logger.initialize_default(force_console_output=True).setLevel(logging.INFO)
    file_handler = logger.log_to_file()
    file_handler.setLevel(logging.INFO)

    LOG_FORMAT_CUSTOM = '%(asctime)s| %(levelname)s : %(message)s'  # noqa

    logger.set_colors(False, LOG_FORMAT_CUSTOM)
    logger.set_unhandled_exception_handler()

    walletd = WalletD()  # noqa
    wallet_token = getattr(config.user, 'wallet_api_auth_token', '')
    wallet_server = grpc.server(ThreadPoolExecutor(max_workers=config.user.wallet_api_threads),
                                maximum_concurrent_rpcs=config.user.wallet_api_max_concurrent_rpc,
                                interceptors=[BearerAuthInterceptor(wallet_token)]
                                if wallet_token else ())
    add_WalletAPIServicer_to_server(WalletAPIService(walletd), wallet_server)

    bind_api_port(wallet_server, config.user, 'wallet')
    wallet_server.start()

    logger.info("WalletAPIService Started")

    try:
        while True:
            sleep(60)
    except Exception:  # noqa
        wallet_server.stop(0)


def parse_arguments():
    parser = argparse.ArgumentParser(description='QSC node')
    parser.add_argument('--qscdir', '-d', dest='qsc_dir', default=None,
                        help="Use a different directory for node data/configuration (disables the testnet suffix)")
    parser.add_argument('--network-type', dest='network_type', choices=['mainnet', 'testnet'],
                        default='mainnet', required=False, help="Runs QSC Testnet Node")
    return parser.parse_args()


def main():
    args = parse_arguments()

    qsc_dir_post_fix = ''
    copy_files = []
    if args.qsc_dir is None:
        args.qsc_dir = config.user.qsc_dir
        if args.network_type == 'testnet':
            qsc_dir_post_fix = '-testnet'
    if args.network_type == 'testnet':
        package_directory = os.path.dirname(os.path.abspath(__file__))
        copy_files.append(os.path.join(package_directory, '../network/testnet/genesis.yml'))
        copy_files.append(os.path.join(package_directory, '../network/testnet/config.yml'))

    config.user.qsc_dir = os.path.expanduser(os.path.normpath(args.qsc_dir) + qsc_dir_post_fix)
    config.create_path(config.user.qsc_dir, copy_files)
    config.user.load_yaml(config.user.config_path)

    if Daemonize is None:
        raise RuntimeError("walletd daemon mode is not supported on this platform")
    daemon = Daemonize(app="qsc_walletd", pid=pid, action=run)
    daemon.start()


if __name__ == '__main__':
    main()
