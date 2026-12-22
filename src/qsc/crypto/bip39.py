# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""BIP39 24-word English phrases for the QSC wallet.

Only 24-word phrases are accepted. The key derivation that turns the 64-byte
BIP39 seed into QSC keys lives in ``qsc.crypto.bip39_derivation``.
"""
import hashlib
import os
import secrets
import unicodedata

WORD_COUNT = 24
ENTROPY_BYTES = 32
CHECKSUM_BITS = 8
WORDLIST_PATH = os.path.join(os.path.dirname(__file__), 'english.txt')


def _load_wordlist():
    with open(WORDLIST_PATH, 'r', encoding='utf-8') as infile:
        words = tuple(w.strip() for w in infile if w.strip())
    if len(words) != 2048 or len(set(words)) != 2048:
        raise RuntimeError("BIP39 English word list must have 2048 unique words")
    return words


WORDLIST = _load_wordlist()
WORD_INDEX = {word: i for i, word in enumerate(WORDLIST)}


def normalize_text(text: str) -> str:
    return unicodedata.normalize('NFKD', text)


def normalize_mnemonic(phrase: str) -> str:
    """NFKD-normalize a phrase and join the words with one space."""
    return ' '.join(normalize_text(phrase).split())


def entropy_to_mnemonic(entropy: bytes) -> str:
    entropy = bytes(entropy)
    if len(entropy) != ENTROPY_BYTES:
        raise ValueError("BIP39 entropy must be 32 bytes")
    checksum = hashlib.sha256(entropy).digest()[0]
    bits = int.from_bytes(entropy, 'big') << CHECKSUM_BITS | checksum
    words = []
    for i in range(WORD_COUNT - 1, -1, -1):
        words.append(WORDLIST[(bits >> (11 * i)) & 0x7FF])
    return ' '.join(words)


def generate_mnemonic() -> str:
    return entropy_to_mnemonic(secrets.token_bytes(ENTROPY_BYTES))


def mnemonic_to_entropy(phrase: str) -> bytes:
    normalized = normalize_mnemonic(phrase)
    words = normalized.split(' ') if normalized else []
    if len(words) != WORD_COUNT:
        raise ValueError("A BIP39 phrase must have exactly 24 words")
    bits = 0
    for word in words:
        if word not in WORD_INDEX:
            raise ValueError("Word is not in the BIP39 English word list: %s" % word)
        bits = (bits << 11) | WORD_INDEX[word]
    checksum = bits & 0xFF
    entropy_int = bits >> CHECKSUM_BITS
    entropy = entropy_int.to_bytes(ENTROPY_BYTES, 'big')
    if hashlib.sha256(entropy).digest()[0] != checksum:
        raise ValueError("BIP39 checksum is not valid")
    if entropy_to_mnemonic(entropy) != normalized:
        raise ValueError("BIP39 phrase does not round-trip")
    return entropy


def mnemonic_to_seed(phrase: str, passphrase: str = '') -> bytes:
    normalized = normalize_mnemonic(phrase)
    salt = 'mnemonic' + normalize_text(passphrase or '')
    return hashlib.pbkdf2_hmac('sha512', normalized.encode('utf-8'),
                               salt.encode('utf-8'), 2048, 64)
