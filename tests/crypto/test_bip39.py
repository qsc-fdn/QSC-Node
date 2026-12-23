# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import hashlib
from unittest import TestCase, mock

from qsc.crypto import bip39

PHRASE_A = ('abandon abandon abandon abandon abandon abandon abandon abandon '
            'abandon abandon abandon abandon abandon abandon abandon abandon '
            'abandon abandon abandon abandon abandon abandon abandon art')
ENTROPY_A = '0000000000000000000000000000000000000000000000000000000000000000'
SEED_A_TREZOR = ('bda85446c68413707090a52022edd26a1c9462295029f2e60cd7c4f2bbd309717'
                 '0af7a4d73245cafa9c3cca8d561a7c3de6f5d4a10be8ed2a5e608d68f92fcc8')
PHRASE_B = ('legal winner thank year wave sausage worth useful legal winner thank '
            'year wave sausage worth useful legal winner thank year wave sausage '
            'worth title')
ENTROPY_B = '7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f'
SEED_B_TREZOR = ('bc09fca1804f7e69da93c2f2028eb238c227f2e9dda30cd63699232578480a40'
                 '21b146ad717fbb7e451ce9eb835f43620bf5c514db0f8add49f5d121449d3e87')


class TestWordList(TestCase):
    def test_count_and_hash(self):
        self.assertEqual(2048, len(bip39.WORDLIST))
        self.assertEqual(2048, len(set(bip39.WORDLIST)))
        digest = hashlib.sha256('\n'.join(bip39.WORDLIST).encode() + b'\n').hexdigest()
        self.assertEqual('2f5eed53a4727b4bf8880d8f3f199efc90e58503646d9ff8eff3a2ed3b24dbda', digest)


class TestMnemonic(TestCase):
    def test_official_vectors(self):
        for entropy_hex, phrase, seed_hex in ((ENTROPY_A, PHRASE_A, SEED_A_TREZOR),
                                              (ENTROPY_B, PHRASE_B, SEED_B_TREZOR)):
            entropy = bytes.fromhex(entropy_hex)
            self.assertEqual(phrase, bip39.entropy_to_mnemonic(entropy))
            self.assertEqual(entropy, bip39.mnemonic_to_entropy(phrase))
            self.assertEqual(seed_hex, bip39.mnemonic_to_seed(phrase, 'TREZOR').hex())

    def test_passphrase_changes_seed(self):
        self.assertNotEqual(bip39.mnemonic_to_seed(PHRASE_A),
                            bip39.mnemonic_to_seed(PHRASE_A, 'extra'))

    def test_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            bip39.mnemonic_to_entropy(' '.join(PHRASE_A.split()[:12]))
        bad_word = PHRASE_A.rsplit(' ', 1)[0] + ' notaword'
        with self.assertRaises(ValueError):
            bip39.mnemonic_to_entropy(bad_word)
        bad_checksum = PHRASE_A.rsplit(' ', 1)[0] + ' abandon'
        with self.assertRaises(ValueError):
            bip39.mnemonic_to_entropy(bad_checksum)
        with self.assertRaises(ValueError):
            bip39.entropy_to_mnemonic(b'too short')

    def test_extra_spaces_and_case_normalize(self):
        messy = '  ' + PHRASE_A.replace(' ', '   ') + ' '
        self.assertEqual(bytes.fromhex(ENTROPY_A), bip39.mnemonic_to_entropy(messy))

    def test_generation_uses_os_random_bytes(self):
        entropy = bytes(range(32))
        with mock.patch('qsc.crypto.bip39.secrets.token_bytes', return_value=entropy) as token:
            phrase = bip39.generate_mnemonic()
        token.assert_called_once_with(32)
        self.assertEqual(bip39.entropy_to_mnemonic(entropy), phrase)
        self.assertNotEqual(bip39.generate_mnemonic(), bip39.generate_mnemonic())

    def test_does_not_import_python_random(self):
        with open(bip39.__file__, 'r', encoding='utf-8') as infile:
            source = infile.read()
        self.assertNotIn('import random', source)

    def test_whitespace_tabs_and_nfkd_normalize(self):
        messy = '\t' + PHRASE_A.replace(' ', '\n  \t') + '\r\n'
        self.assertEqual(PHRASE_A, bip39.normalize_mnemonic(messy))
        self.assertEqual(bytes.fromhex(ENTROPY_A),
                         bip39.mnemonic_to_entropy(messy))
        composed = bip39.mnemonic_to_seed(PHRASE_A, 'caf\u00e9')
        decomposed = bip39.mnemonic_to_seed(PHRASE_A, 'cafe\u0301')
        self.assertEqual(composed, decomposed)
        self.assertEqual(bip39.normalize_text('caf\u00e9'), 'cafe\u0301')

    def test_rejects_empty_and_wrong_word_counts(self):
        for phrase in ('', '   ', 'abandon',
                       ' '.join(['abandon'] * 25)):
            with self.assertRaises(ValueError):
                bip39.mnemonic_to_entropy(phrase)

    def test_upper_case_words_are_rejected(self):
        with self.assertRaises(ValueError):
            bip39.mnemonic_to_entropy(PHRASE_A.upper())

    def test_all_one_entropy_vector_round_trips(self):
        entropy = b'\xff' * 32
        phrase = bip39.entropy_to_mnemonic(entropy)
        self.assertEqual('zoo ' * 23 + 'vote', phrase)
        self.assertEqual(entropy, bip39.mnemonic_to_entropy(phrase))
        self.assertEqual(phrase, bip39.entropy_to_mnemonic(bytearray(entropy)))
