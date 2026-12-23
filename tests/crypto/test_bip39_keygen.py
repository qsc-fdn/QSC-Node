# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import hashlib
from unittest import TestCase, mock

from pqcrypto.sign import ml_dsa_44, ml_dsa_65, ml_dsa_87

from qsc.crypto import bip39, bip39_derivation, mldsa_keygen, slhdsa

PHRASE = ('abandon abandon abandon abandon abandon abandon abandon abandon '
          'abandon abandon abandon abandon abandon abandon abandon abandon '
          'abandon abandon abandon abandon abandon abandon abandon art')
ADDRESS_ML_DSA_44_INDEX0 = (
    'Q154F092ad6Db8408FDA0EC87e3A8EF0AB727B8Fbf1CDeF8c8BE464B9c841199'
    'E93E6Cb3984C25534bE4416952493F2350a882583dC99C897dE085228170328c5')
ADDRESS_ML_DSA_44_INDEX1 = (
    'Q7FCb459c00F9dc3bD7F67327a814e2D40E0aa347Cf3d322A349539e0b53a99E'
    '174B2FdC29A9d7D4d4cDcd52b6da98e6e2368d024e3688e517f97685C0481894f')
WALLET_SEED_INDEX0 = (
    '547eb60706dda9b38cc2624adde468284b8914a61a17f6e07375ae48175cab11'
    'b83e3c1961747f6f9fceb3ce71d04828')
SLH_ADDRESS_INDEX0 = (
    'Q4016f8f30f2b76d2B0ddC4Ee8d527031B2Ab4c0607A2EC559BF92CD49931011a'
    '4c712FBd12788a772731Fb5f85365cE6c04E82DE5923E08F22A58E75F2Ace40C')
ML_DSA_44_PASSPHRASE_PK_SHA256 = (
    'ac95b4953beaeb17d19fede73126a521a33225c53f362d80e9ed7cf127d6d9c2')
SLH_SEED_PK_SHA256 = (
    '77bc2592929e69ec3a8546a07b032c8c61db4b1241f89d06821a842e39bb8edd')
SLH_SEED_SK_SHA256 = (
    '56e57696c22b826a2e33b277afd6ed7e7257980556ee0bb11f828d3ba8a45e1a')
SCHEME_SEED_SHA256 = {
    'ml_dsa_44': 'd2aa98070a84a237a51f5f57446b6b30',
    'ml_dsa_65': 'b245f5f39dcc49e1d46f6e44d3e13fb6',
    'ml_dsa_87': '3b39abd9ec5be7c857a7d9f41dab6829',
    'slh_dsa_sha2_256s': 'c535e220b61778b360254395dba8ecb1',
}
MLDSA_SEED_SEQ_SHA256 = {
    'ml_dsa_44': ('9f107644c1084526af3bc8098680b05499a2325a644e388fb4f970e058d19d46',
                  '04bf6b9f579166a627961dfc5c3bf9717df868db88863856356c4668c8b56b0b'),
    'ml_dsa_65': ('d666806e11cee19a7c989f7445f90dd419cf4d2d51db8c0fdb4c0f0a542238c9',
                  '9f1e24f47795fe50040384e3d6183988047170fa2d866406b70fe0a3f8216063'),
    'ml_dsa_87': ('91dc389cfaa01470b7f66eee45a4ae9026d154817c754dfe22298b3fa241ffcd',
                  '764d3e223ed90c07bc91a0ab6ecd170e5c66ffe39f7039298596039a36005435'),
}


class TestDerivation(TestCase):
    def test_fixed_wallet_seed(self):
        seed = bip39.mnemonic_to_seed(PHRASE)
        self.assertEqual(WALLET_SEED_INDEX0,
                         bip39_derivation.qsc_wallet_seed(seed, 0).hex())

    def test_wallet_seed_shared_and_scheme_seeds_differ(self):
        seed = bip39.mnemonic_to_seed(PHRASE)
        wallet_seed = bip39_derivation.qsc_wallet_seed(seed, 0)
        scheme_seeds = {}
        for scheme in SCHEME_SEED_SHA256:
            scheme_seeds[scheme] = bip39_derivation.scheme_seed(wallet_seed, scheme)
            self.assertEqual(SCHEME_SEED_SHA256[scheme],
                             hashlib.sha256(scheme_seeds[scheme]).hexdigest()[:32])
        self.assertEqual(len(set(scheme_seeds.values())), len(scheme_seeds))

    def test_seed_lengths(self):
        seed = bip39.mnemonic_to_seed(PHRASE)
        wallet_seed = bip39_derivation.qsc_wallet_seed(seed, 0)
        for scheme in ('ml_dsa_44', 'ml_dsa_65', 'ml_dsa_87'):
            self.assertEqual(32, len(bip39_derivation.scheme_seed(wallet_seed, scheme)))
        self.assertEqual(96, len(bip39_derivation.scheme_seed(wallet_seed, 'slh_dsa_sha2_256s')))
        with self.assertRaises(ValueError):
            bip39_derivation.qsc_wallet_seed(b'short', 0)
        with self.assertRaises(ValueError):
            bip39_derivation.scheme_seed(b'short', 'ml_dsa_44')
        with self.assertRaises(ValueError):
            bip39_derivation.scheme_seed(wallet_seed, 'unknown')

    def test_index_limits(self):
        seed = bip39.mnemonic_to_seed(PHRASE)
        self.assertEqual(48, len(bip39_derivation.qsc_wallet_seed(seed, 0xFFFFFFFF)))
        for bad in (-1, 0x100000000, '0', None):
            with self.assertRaises(ValueError):
                bip39_derivation.qsc_wallet_seed(seed, bad)

    def test_fixed_addresses(self):
        self.assertEqual(ADDRESS_ML_DSA_44_INDEX0,
                         bip39_derivation.derive_keypair(PHRASE, 'ml_dsa_44', 0).qaddress)
        self.assertEqual(ADDRESS_ML_DSA_44_INDEX1,
                         bip39_derivation.derive_keypair(PHRASE, 'ml_dsa_44', 1).qaddress)

    def test_scheme_index_passphrase_change_the_key(self):
        base = bip39_derivation.derive_keypair(PHRASE, 'ml_dsa_44', 0)
        self.assertNotEqual(base.pk, bip39_derivation.derive_keypair(PHRASE, 'ml_dsa_44', 1).pk)
        self.assertNotEqual(base.pk, bip39_derivation.derive_keypair(PHRASE, 'ml_dsa_65', 0).pk)
        self.assertNotEqual(base.pk, bip39_derivation.derive_keypair(PHRASE, 'ml_dsa_44', 0, 'x').pk)

    def test_bad_phrase_is_rejected(self):
        bad = PHRASE.rsplit(' ', 1)[0] + ' abandon'
        with self.assertRaises(ValueError):
            bip39_derivation.derive_keypair(bad)

    def test_fixed_slh_address_and_passphrase_key(self):
        key = bip39_derivation.derive_keypair(PHRASE, 'slh_dsa_sha2_256s', 0)
        self.assertEqual(SLH_ADDRESS_INDEX0, key.qaddress)
        self.assertEqual(64, len(key.pk))
        self.assertEqual(128, len(key.sk))
        passphrase_key = bip39_derivation.derive_keypair(
            PHRASE, 'ml_dsa_44', 0, 'my passphrase')
        self.assertEqual(ML_DSA_44_PASSPHRASE_PK_SHA256,
                         hashlib.sha256(passphrase_key.pk).hexdigest())

    def test_phrase_and_passphrase_are_normalized(self):
        messy = '  ' + PHRASE.replace(' ', '\t ') + '  '
        clean = bip39_derivation.derive_keypair(PHRASE, 'ml_dsa_44', 4)
        other = bip39_derivation.derive_keypair(messy, 'ml_dsa_44', 4)
        self.assertEqual(clean.pk, other.pk)
        self.assertEqual(PHRASE, other.mnemonic)
        self.assertEqual(4, other.ots_index)
        composed = bip39_derivation.derive_keypair(
            PHRASE, 'ml_dsa_44', 0, 'caf\u00e9')
        decomposed = bip39_derivation.derive_keypair(
            PHRASE, 'ml_dsa_44', 0, 'cafe\u0301')
        self.assertEqual(composed.pk, decomposed.pk)

    def test_bad_scheme_index_and_index_type_are_rejected(self):
        with self.assertRaises(ValueError):
            bip39_derivation.derive_keypair(PHRASE, 'unknown')
        with self.assertRaises(ValueError):
            bip39_derivation.derive_keypair(PHRASE, 'ml_dsa_44', -1)
        with self.assertRaises(ValueError):
            bip39_derivation.derive_keypair(PHRASE, 'ml_dsa_44', True)
        for bad in (True, False, 1.0, '1',
                    bip39_derivation.MAX_INDEX + 1, -1):
            with self.assertRaises(ValueError):
                bip39_derivation.validate_index(bad)
        self.assertEqual(0, bip39_derivation.validate_index(0))
        self.assertEqual(bip39_derivation.MAX_INDEX,
                         bip39_derivation.validate_index(
                             bip39_derivation.MAX_INDEX))


class TestSeededKeygen(TestCase):
    def test_ml_dsa_matches_fixed_vectors(self):
        seed = bytes(range(32))
        for scheme, (pk_hash, sk_hash) in MLDSA_SEED_SEQ_SHA256.items():
            pk, sk = mldsa_keygen.keygen_from_seed(seed, scheme)
            self.assertEqual(pk_hash, hashlib.sha256(pk).hexdigest())
            self.assertEqual(sk_hash, hashlib.sha256(sk).hexdigest())
            self.assertEqual(mldsa_keygen.PUBLIC_KEY_SIZE[scheme], len(pk))
            self.assertEqual(mldsa_keygen.SECRET_KEY_SIZE[scheme], len(sk))
            self.assertEqual((pk, sk), mldsa_keygen.keygen_from_seed(seed, scheme))

    def test_ml_dsa_keys_sign_and_verify_with_pqcrypto(self):
        seed = bytes(range(32))
        for scheme, module in (('ml_dsa_44', ml_dsa_44), ('ml_dsa_65', ml_dsa_65),
                               ('ml_dsa_87', ml_dsa_87)):
            pk, sk = mldsa_keygen.keygen_from_seed(seed, scheme)
            signature = module.sign(sk, b'qsc')
            self.assertTrue(module.verify(pk, b'qsc', signature))

    def test_ml_dsa_seed_length(self):
        with self.assertRaises(ValueError):
            mldsa_keygen.keygen_from_seed(b'short', 'ml_dsa_44')
        with self.assertRaises(ValueError):
            mldsa_keygen.keygen_from_seed(bytes(32), 'unknown')

    def test_slh_dsa_seeded_keygen(self):
        seed = bytes(range(96))
        key1 = slhdsa.KeyPair.from_seed(seed, 'slh_dsa_sha2_256s')
        key2 = slhdsa.KeyPair.from_seed(seed, 'slh_dsa_sha2_256s')
        self.assertEqual(key1.pk, key2.pk)
        self.assertEqual(key1.sk, key2.sk)
        self.assertEqual(64, len(key1.pk))
        self.assertEqual(128, len(key1.sk))
        self.assertTrue(slhdsa.verify(key1.pk, b'qsc', key1.sign(b'qsc')))
        with self.assertRaises(ValueError):
            slhdsa.KeyPair.from_seed(bytes(48), 'slh_dsa_sha2_256s')

    def test_slh_dsa_seeded_matches_fixed_vectors_and_fallback(self):
        seed = bytes(range(96))
        key = slhdsa.KeyPair.from_seed(seed, 'slh_dsa_sha2_256s')
        self.assertEqual(SLH_SEED_PK_SHA256,
                         hashlib.sha256(key.pk).hexdigest())
        self.assertEqual(SLH_SEED_SK_SHA256,
                         hashlib.sha256(key.sk).hexdigest())
        previous = slhdsa._SLH_SEED_KEYPAIR
        self.addCleanup(setattr, slhdsa, '_SLH_SEED_KEYPAIR', previous)
        slhdsa._SLH_SEED_KEYPAIR = False
        pk, sk = slhdsa.keygen_from_seed(seed, 'slh_dsa_sha2_256s')
        self.assertEqual(key.pk, pk)
        self.assertEqual(key.sk, sk)

    def test_slh_keygen_falls_back_when_symbol_cannot_load(self):
        seed = bytes(96)
        previous = slhdsa._SLH_SEED_KEYPAIR
        self.addCleanup(setattr, slhdsa, '_SLH_SEED_KEYPAIR', previous)
        slhdsa._SLH_SEED_KEYPAIR = None
        with mock.patch.object(slhdsa.ctypes, 'CDLL',
                               side_effect=OSError('missing')):
            pk, sk = slhdsa.keygen_from_seed(seed, 'slh_dsa_sha2_256s')
        self.assertIs(False, slhdsa._SLH_SEED_KEYPAIR)
        self.assertEqual(64, len(pk))
        self.assertEqual(128, len(sk))
        self.assertEqual(pk[32:], sk[96:])

    def test_slh_keygen_native_failure_raises(self):
        class FailingNative:
            argtypes = None
            restype = None

            def __call__(self, *args):
                return 1

        previous = slhdsa._SLH_SEED_KEYPAIR
        self.addCleanup(setattr, slhdsa, '_SLH_SEED_KEYPAIR', previous)
        slhdsa._SLH_SEED_KEYPAIR = FailingNative()
        with self.assertRaises(RuntimeError):
            slhdsa.keygen_from_seed(bytes(96), 'slh_dsa_sha2_256s')

    def test_keypair_from_seed_rejects_unknown_scheme_and_bad_length(self):
        with self.assertRaises(ValueError):
            slhdsa.KeyPair.from_seed(bytes(96), 'unknown')
        with self.assertRaises(ValueError):
            slhdsa.keygen_from_seed(bytes(5), 'slh_dsa_sha2_256s')
        with self.assertRaises(ValueError):
            slhdsa.keygen_from_seed(bytes(5), 'ml_dsa_44')

    def test_keypair_keeps_mnemonic(self):
        key = bip39_derivation.derive_keypair(PHRASE, 'ml_dsa_44', 0)
        self.assertEqual(PHRASE, key.mnemonic)
        self.assertEqual(0, key.ots_index)
        self.assertEqual('ml_dsa_44', key.hash_function)
        self.assertEqual(3, key.signature_type)
