# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Static-keyring finality attestations (phase 1).

Validators are the trusted keys in the network-manifest keyring. A validator
signs ``(height, headerhash)``; when valid votes from at least two thirds of the
keyring are seen for a mainchain block, its height becomes final. Bonded stake
and slashing are intentionally out of scope for this phase: the signer set is
the already-trusted manifest keyring, and votes are advisory attestations that
are checked against the local chain before finalization.
"""
import json
import os
import struct
import time

from qsc.core.misc import logger
from qsc.crypto import slhdsa
from qsc.generated import qsclegacy_pb2

DOMAIN = b'QSC-FINALITY-VOTE-V1'
FINALITY_VOTE_WINDOW = 100


class FinalityError(Exception):
    pass


def vote_bytes(height: int, headerhash: bytes) -> bytes:
    return DOMAIN + struct.pack('>Q', int(height)) + bytes(headerhash)


def quorum_threshold(keyring: dict) -> int:
    count = len(keyring or {})
    if count == 0:
        return 0
    return max(1, (2 * count + 2) // 3)


def _verify_one(algorithm: str, public_key: bytes, message: bytes, signature: bytes) -> bool:
    try:
        if algorithm == 'ed25519':
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            Ed25519PublicKey.from_public_bytes(public_key).verify(signature, message)
            return True
        if algorithm in slhdsa.SCHEMES:
            return bool(slhdsa.SCHEMES[algorithm].verify(public_key, message, signature))
    except Exception:
        return False
    return False


def verify_vote(vote: qsclegacy_pb2.FinalityVote, keyring: dict) -> bool:
    entry = (keyring or {}).get(vote.key_id)
    if not isinstance(entry, dict):
        return False
    if entry.get('algorithm') != vote.algorithm:
        return False
    try:
        public_key = bytes.fromhex(entry.get('public_key', ''))
    except (TypeError, ValueError):
        return False
    return _verify_one(vote.algorithm, public_key,
                       vote_bytes(vote.height, vote.headerhash),
                       bytes(vote.signature))


def make_vote(key_id: str, algorithm: str, secret_key: bytes, height: int, headerhash: bytes):
    message = vote_bytes(height, headerhash)
    if algorithm == 'ed25519':
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        signature = Ed25519PrivateKey.from_private_bytes(bytes(secret_key)).sign(message)
    elif algorithm in slhdsa.SCHEMES:
        signature = bytes(slhdsa.SCHEMES[algorithm].sign(bytes(secret_key), message))
    else:
        raise FinalityError('unsupported algorithm: %s' % algorithm)
    return qsclegacy_pb2.FinalityVote(height=int(height),
                                      headerhash=bytes(headerhash),
                                      key_id=key_id,
                                      algorithm=algorithm,
                                      signature=bytes(signature),
                                      timestamp=int(time.time()))


def load_finality_key(path: str, keyring: dict) -> dict:
    """Load a local signing key and check it against the manifest keyring."""
    if os.stat(path).st_mode & 0o077:
        raise FinalityError('finality key file must not be readable by group/others')
    with open(path) as key_file:
        data = json.load(key_file)
    key_id = data.get('key_id')
    algorithm = data.get('algorithm')
    if not isinstance(key_id, str) or not key_id:
        raise FinalityError('finality key_id is required')
    if algorithm not in ('ed25519',) + tuple(slhdsa.SCHEMES):
        raise FinalityError('unsupported finality algorithm: %r' % (algorithm,))
    try:
        secret_key = bytes.fromhex(data.get('secret_key', ''))
    except (TypeError, ValueError):
        raise FinalityError('finality secret_key must be hex')
    entry = (keyring or {}).get(key_id)
    if not isinstance(entry, dict) or entry.get('algorithm') != algorithm:
        raise FinalityError('finality key %s is not in the manifest keyring' % key_id)
    try:
        expected_public = bytes.fromhex(entry.get('public_key', ''))
    except (TypeError, ValueError):
        raise FinalityError('invalid manifest public key for %s' % key_id)

    if algorithm == 'ed25519':
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        public_key = Ed25519PrivateKey.from_private_bytes(secret_key).public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw)
    elif algorithm.startswith('ml_dsa'):
        try:
            public_key = bytes.fromhex(data.get('public_key', ''))
        except (TypeError, ValueError):
            raise FinalityError('ML-DSA finality keys need public_key')
    else:
        public_key = secret_key[64:]

    if public_key != expected_public:
        raise FinalityError('finality key does not match the manifest public key')
    return {'key_id': key_id, 'algorithm': algorithm, 'secret_key': secret_key}


class FinalityManager:
    """Collect finality votes and persist the finalized height through the chain."""

    def __init__(self, chain_manager, keyring: dict, key: dict = None):
        self._chain_manager = chain_manager
        self._keyring = dict(keyring or {})
        self._threshold = quorum_threshold(self._keyring)
        self._votes = {}
        self._first_vote = {}
        self._equivocated = set()
        self._key = key
        self._broadcast = None
        self._last_voted = None

    @property
    def threshold(self):
        return self._threshold

    def set_key(self, key: dict):
        self._key = key
        self._last_voted = None

    def set_broadcast(self, func):
        self._broadcast = func

    def on_vote(self, vote: qsclegacy_pb2.FinalityVote) -> bool:
        if not self._keyring or self._threshold == 0:
            return False
        if not verify_vote(vote, self._keyring):
            logger.warning('Ignoring invalid finality vote from %s', vote.key_id)
            return False
        height = int(vote.height)
        headerhash = bytes(vote.headerhash)
        if height > self._chain_manager.height + FINALITY_VOTE_WINDOW:
            return False
        if height <= self._chain_manager.finalized_height():
            return False
        if vote.key_id in self._equivocated:
            return False
        first = self._first_vote.setdefault((height, vote.key_id), headerhash)
        if first != headerhash:
            self._equivocated.add(vote.key_id)
            for signers in self._votes.values():
                signers.discard(vote.key_id)
            logger.error('Validator %s equivocated at #%d; ignoring its votes',
                         vote.key_id, height)
            return False
        self._votes.setdefault((height, headerhash), set()).add(vote.key_id)
        return self._try_finalize(height, headerhash)

    def note_block(self, block):
        if block is None or not self._votes:
            return False
        return self._try_finalize(block.block_number, bytes(block.headerhash))

    def vote_tip(self, block):
        if self._key is None or block is None:
            return None
        identity = (block.block_number, bytes(block.headerhash))
        if identity == self._last_voted:
            return None
        vote = make_vote(self._key['key_id'], self._key['algorithm'],
                         self._key['secret_key'], block.block_number, block.headerhash)
        self._last_voted = identity
        self.on_vote(vote)
        if self._broadcast is not None:
            self._broadcast(vote)
        return vote

    def _try_finalize(self, height: int, headerhash: bytes) -> bool:
        signers = self._votes.get((height, headerhash), set())
        if len(signers) < self._threshold:
            return False
        block = self._chain_manager.get_block_by_number(height)
        if block is None or bytes(block.headerhash) != headerhash:
            return False
        if not self._chain_manager.set_finalized(height, headerhash):
            return False
        logger.info('Finalized block #%d %s with %d/%d votes',
                    height, headerhash.hex(), len(signers), len(self._keyring))
        for key in list(self._votes):
            if key[0] < height:
                del self._votes[key]
        return True
