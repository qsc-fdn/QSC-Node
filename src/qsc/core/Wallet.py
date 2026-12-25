# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os
import threading
from collections import namedtuple
from typing import List, Optional

import simplejson
from filelock import FileLock
from qsc.crypto.qrllib_compat import bin2hstr, hstr2bin

from qsc.core import config
from qsc.core.misc import logger
from qsc.core.misc.fileutils import atomic_write
from qsc.crypto.AESHelper import AESHelper
from qsc.crypto.slhdsa import KeyPair as SLHDSAKey, SCHEMES as SLHDSA_SCHEMES, \
    TYPE_TO_SCHEME as SLHDSA_TYPE_TO_SCHEME
from qsc.crypto.bip39_derivation import derive_keypair

AddressItem = namedtuple('AddressItem',
                         'qaddress pk hexseed mnemonic height hashFunction signatureType index encrypted')


class WalletException(Exception):
    pass


class WalletEncryptionError(WalletException):
    pass


class WalletDecryptionError(WalletException):
    pass


class WalletVersionError(WalletException):
    pass



def _is_slhdsa_item(item) -> bool:
    return item is not None and (getattr(item, 'signatureType', None) in SLHDSA_TYPE_TO_SCHEME or
                                 getattr(item, 'hashFunction', None) in SLHDSA_SCHEMES)


class Wallet:
    def __init__(self, wallet_path=None):
        if wallet_path is None:
            wallet_path = self.get_default_wallet_path()

        self.wallet_path = wallet_path
        self._address_items = []
        self.version = 1
        self._key_lock = threading.RLock()

        self.load()

    @staticmethod
    def get_default_wallet_path() -> str:
        config.create_path(config.user.wallet_dir)
        return os.path.join(config.user.wallet_dir,
                            config.dev.wallet_dat_filename)

    @property
    def address_items(self) -> List[AddressItem]:
        """
        Returns all address items in the wallet
        :return:
        """
        return self._address_items

    @property
    def addresses(self) -> List[bytes]:
        """
        Returns all address items in the wallet
        :return:
        """
        return [bytes(hstr2bin(item.qaddress[1:])) for item in self._address_items]

    @property
    def encrypted(self) -> bool:
        if len(self.address_items) == 0:
            return False
        return all([item.encrypted for item in self.address_items])

    @property
    def encrypted_partially(self) -> bool:
        # FIXME: slow, makes 2 passes over address_items.
        return any([item.encrypted for item in self.address_items]) and not self.encrypted

    def _key_access_lock(self):
        lock = getattr(self, '_key_lock', None)
        if lock is None:
            lock = threading.RLock()
            self._key_lock = lock
        return lock

    def _clear_key_cache(self):
        # Keys and passphrases are no longer cached in memory.
        return None

    def _decrypt_item_copy(self, item, passphrase):
        """Decrypt one item into a temporary copy without changing the wallet."""
        if not passphrase or not getattr(item, 'encrypted', False):
            return item
        cipher = AESHelper(passphrase)
        tmp = item._asdict()
        if getattr(self, 'version', 1) == 0:
            tmp['qaddress'] = cipher.decrypt(tmp['qaddress']).decode()
        tmp['hexseed'] = cipher.decrypt(tmp['hexseed']).decode()
        tmp['mnemonic'] = cipher.decrypt(tmp['mnemonic']).decode()
        tmp['encrypted'] = False
        return AddressItem(**tmp)

    def get_key_by_index(self, idx, passphrase=None) -> Optional[SLHDSAKey]:
        """
        Loads the key based on the information contained in the wallet
        :param idx: The index of the address item
        :param passphrase: passphrase to decrypt
        :return: A key object
        """
        with self._key_access_lock():
            if idx < 0 or idx >= len(self._address_items):
                return None
            item = self._decrypt_item_copy(self._address_items[idx], passphrase)
            return self._key_from_item(item)

    def is_encrypted(self) -> bool:
        if len(self.address_items) == 0:
            return False

        return self.address_items[0].encrypted

    def wallet_info(self):
        """
        Provides Wallet Info
        :return:
        """

        return self.version, len(self._address_items), self.encrypted

    def _get_key_by_index_no_cache(self, idx) -> Optional[SLHDSAKey]:
        """
        Loads the key based on the information contained in the wallet
        :param idx: The index of the address item
        :return: A key object
        """
        if idx >= len(self._address_items):
            return None

        return self._key_from_item(self._address_items[idx])

    def _key_from_item(self, item) -> SLHDSAKey:
        if _is_slhdsa_item(item):
            scheme = item.hashFunction
            sk = bytes.fromhex(item.hexseed)
            pk = bytes(hstr2bin(item.pk)) if item.pk else sk[64:]
            tmp_key = SLHDSAKey.from_keys(pk, sk, scheme, mnemonic=item.mnemonic)
            tmp_key.ots_index = item.index
            if item.qaddress.lower() != tmp_key.qaddress.lower():
                raise Exception("Address does not match.")
            if item.hexseed != tmp_key.hexseed:
                raise Exception("hexseed does not match.")
            return tmp_key

        raise Exception("Unsupported address item: only ML-DSA/SLH-DSA keys are supported")

    @staticmethod
    def _get_Qaddress(addr: bytes) -> str:
        """
        Gets an address in QHex format
        :param addr:
        :return:
        """
        return 'Q' + bin2hstr(addr)

    @staticmethod
    def _get_address_item_from_key(key: SLHDSAKey) -> AddressItem:
        return AddressItem(
            qaddress=Wallet._get_Qaddress(key.address),
            pk=bin2hstr(key.pk) if isinstance(key, SLHDSAKey) else None,
            hexseed=key.hexseed,
            mnemonic=key.mnemonic,
            height=key.height,
            hashFunction=key.hash_function,
            signatureType=key.signature_type,
            index=key.ots_index,
            encrypted=False
        )

    def get_address_item(self, qaddress) -> [int, AddressItem]:
        for idx, item in enumerate(self._address_items):
            if item.qaddress.lower() == qaddress.lower():
                return idx, item
        return -1, None

    def get_key_by_address(self, search_addr) -> Optional[SLHDSAKey]:
        search_addr_str = self._get_Qaddress(search_addr)
        return self.get_key_by_qaddress(search_addr_str)

    def get_key_by_qaddress(self, search_addr_str, passphrase: str=None) -> Optional[SLHDSAKey]:
        idx, _ = self.get_address_item(search_addr_str)

        if idx == -1:
            return None

        return self.get_key_by_index(idx, passphrase)

    def set_ots_index(self, index, ots_index):
        item = self._address_items[index]
        if _is_slhdsa_item(item):
            return
        self._address_items[index] = AddressItem(
            qaddress=item.qaddress,
            pk=item.pk,
            hexseed=item.hexseed,
            mnemonic=item.mnemonic,
            height=item.height,
            hashFunction=item.hashFunction,
            signatureType=item.signatureType,
            index=ots_index,
            encrypted=item.encrypted
        )
        self.save()

    def verify_wallet(self):
        """
        Confirms that json address data is correct and valid.
        In order to verify, it needs to rebuild the keys, so the operation
        is time consuming
        :return: True if valid
        """
        num_items = len(self._address_items)

        if not self.encrypted:
            try:
                for i in range(num_items):
                    self._get_key_by_index_no_cache(i)
            except Exception as e:
                logger.warning(e)
                return False
            return True

        # An encrypted wallet cannot be decrypted without its password, but its
        # payloads must still be well formed. Previously any encrypted wallet
        # was accepted, so a corrupted or plaintext file could be saved over a
        # good one.
        try:
            for item in self._address_items:
                if not (AESHelper.is_encrypted_payload(item.hexseed)
                        and AESHelper.is_encrypted_payload(item.mnemonic)):
                    return False
        except Exception as e:
            logger.warning(e)
            return False
        return True

    def _read_wallet_ver0(self, filename) -> None:
        def get_address_item_from_json(addr_json: dict) -> AddressItem:
            # address -> qaddress for webwallet compatibility
            addr_json["qaddress"] = addr_json.pop("address")
            return AddressItem(**addr_json)

        try:
            with open(filename, "rb") as infile:
                data = simplejson.loads(infile.read())
                answer = [get_address_item_from_json(d) for d in data]
            self._address_items = answer
            self.version = 0
        except FileNotFoundError:
            return

    def _read_wallet_ver1(self, filename) -> None:
        def get_address_item_from_json(addr_json: dict, encrypted: bool) -> AddressItem:
            # address -> qaddress for webwallet compatibility
            addr_json["qaddress"] = addr_json.pop("address")
            return AddressItem(encrypted=encrypted, **addr_json)

        try:
            with open(filename, "rb") as infile:
                data = simplejson.loads(infile.read())
                answer = [get_address_item_from_json(d, data["encrypted"]) for d in data["addresses"]]
            self._address_items = answer
            self.version = 1
        except FileNotFoundError:
            return

    def save_wallet(self, filename):
        with FileLock(filename + '.lock'):
            return self._save_wallet_locked(filename)

    def _save_wallet_locked(self, filename):
        if not self.verify_wallet():
            raise WalletException("Could not be saved. Invalid wallet.")

        address_items_asdict = [a._asdict() for a in self._address_items]
        for a in address_items_asdict:
            a["address"] = a.pop("qaddress")  # for backwards compatibility with webwallet
            a.pop('encrypted')  # ver1 wallet AddressItems do not have encrypted field.

        output = {
            "addresses": address_items_asdict,
            "encrypted": self.encrypted,
            "version": 1
        }
        data_out = simplejson.dumps(output).encode('ascii')
        atomic_write(filename, data_out)

    def decrypt_item(self, index: int, key: str):
        cipher = AESHelper(key)
        tmp = self._address_items[index]._asdict()  # noqa
        tmp['hexseed'] = cipher.decrypt(tmp['hexseed']).decode()
        tmp['mnemonic'] = cipher.decrypt(tmp['mnemonic']).decode()
        tmp['encrypted'] = False
        self._address_items[index] = AddressItem(**tmp)

    def decrypt_item_ver0(self, index: int, key: str):
        cipher = AESHelper(key)
        tmp = self._address_items[index]._asdict()  # noqa
        tmp['qaddress'] = cipher.decrypt(tmp['qaddress']).decode()
        tmp['hexseed'] = cipher.decrypt(tmp['hexseed']).decode()
        tmp['mnemonic'] = cipher.decrypt(tmp['mnemonic']).decode()
        tmp['encrypted'] = False
        self._address_items[index] = AddressItem(**tmp)

    def encrypt_item(self, index: int, key: str):
        cipher = AESHelper(key)
        tmp = self._address_items[index]._asdict()  # noqa
        tmp['hexseed'] = cipher.encrypt(tmp['hexseed'].encode())
        tmp['mnemonic'] = cipher.encrypt(tmp['mnemonic'].encode())
        tmp['encrypted'] = True
        self._address_items[index] = AddressItem(**tmp)

    def decrypt(self, password: str, first_address_only: bool=False):
        self._clear_key_cache()
        if self.encrypted_partially:
            raise WalletEncryptionError("Some addresses are already decrypted. Please re-encrypt all addresses before"
                                        "running decrypt().")
        elif not self.encrypted:
            raise WalletEncryptionError("Wallet is already unencrypted.")

        if self.version == 0:
            decryptor = self.decrypt_item_ver0
        elif self.version == 1:
            decryptor = self.decrypt_item
        else:
            raise WalletVersionError("Wallet.decrypt() can only decrypt wallet.jsons of version 0/1")

        try:
            for i in range(len(self._address_items)):
                decryptor(i, password)
                if first_address_only:
                    return
        except Exception as e:
            raise WalletDecryptionError("Error during decryption. Likely due to invalid password: {}".format(str(e)))

        if not self.verify_wallet():
            raise WalletDecryptionError("Decrypted wallet is not valid. Likely due to invalid password")

        # A fully decrypted wallet holds version 1 AddressItems regardless of
        # the on-disk format it came from (decrypt_item_ver0 also decrypts the
        # qaddress, which is what a ver0 wallet encrypts and ver1 does not), so
        # advance the marker. Without this, save() rejects a just-decrypted
        # ver0 wallet as "still version 0" (github.com/theQRL/QRL#1592).
        self.version = 1
        self._clear_key_cache()

    def encrypt(self, key: str):
        self._clear_key_cache()
        if self.encrypted_partially:
            raise WalletEncryptionError("Please decrypt all addresses before adding a new one to the wallet."
                                        "This is to ensure they are all encrypted with the same key.")
        elif self.encrypted:
            raise WalletEncryptionError("Wallet is already encrypted.")

        for i in range(len(self._address_items)):
            self.encrypt_item(i, key)
        self._clear_key_cache()

    def save(self):
        if self.version == 0:
            raise WalletVersionError("Your wallet.json is version 0. Saving will transform it to version 1."
                                     "Please decrypt your wallet before proceeding.")

        if self.encrypted_partially:
            raise WalletEncryptionError("Not all addresses are encrypted! Please ensure everything is "
                                        "decrypted/encrypted before saving it.")

        for item in self._address_items:
            if item.mnemonic and _is_slhdsa_item(item) and not item.encrypted:
                raise WalletEncryptionError(
                    "A phrase-backed address requires an encrypted wallet. Encrypt the wallet before saving.")

        self.save_wallet(self.wallet_path)

    def load(self):
        try:
            self._read_wallet_ver1(self.wallet_path)
        except TypeError:
            logger.info("ReadWallet: reading ver1 wallet failed, this must be an old wallet")
            self._read_wallet_ver0(self.wallet_path)
        self._clear_key_cache()

    def append_key(self, key):
        tmp_item = self._get_address_item_from_key(key)
        self._address_items.append(tmp_item)
        self._clear_key_cache()

    @staticmethod
    def _resolve_scheme(hash_function=None):
        if not hash_function or hash_function == 'daily':
            hash_function = config.user.daily_signature_scheme
        elif hash_function == 'critical':
            hash_function = config.user.critical_signature_scheme
        if hash_function not in SLHDSA_SCHEMES:
            raise ValueError("Unsupported signature scheme: %s" % hash_function)
        return hash_function

    def add_new_address(self, height, hash_function=None, force=False,
                        mnemonic=None, index=0, passphrase=''):
        if not force:
            if self.encrypted or self.encrypted_partially:
                raise WalletEncryptionError("Please decrypt all addresses in this wallet before adding a new address!")

        hash_function = self._resolve_scheme(hash_function)
        if mnemonic is not None:
            tmp_key = derive_keypair(mnemonic, hash_function, index, passphrase)
        else:
            if index != 0:
                raise ValueError("An index is only valid for a phrase-backed address")
            tmp_key = SLHDSAKey.generate(hash_function)

        self.append_key(tmp_key)
        return tmp_key

    def add_address_from_mnemonic(self, mnemonic, hash_function=None, index=0,
                                  passphrase='', force=False):
        return self.add_new_address(0, hash_function, force=force, mnemonic=mnemonic,
                                    index=index, passphrase=passphrase)

    def remove(self, addr) -> bool:
        for item in self._address_items:
            if item.qaddress.lower() == addr.lower():
                try:
                    self._address_items.remove(item)
                    self._clear_key_cache()
                    self.save_wallet(self.wallet_path)
                    return True
                except ValueError:
                    logger.warning("Could not remove address from wallet")
        return False
