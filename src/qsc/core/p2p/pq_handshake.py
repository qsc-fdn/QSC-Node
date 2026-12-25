# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Falcon-1024 + ML-KEM-1024 authenticated P2P handshake and channel."""
import hashlib
import json
import os
import secrets
import stat
import struct
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from pqcrypto.kem import ml_kem_1024

try:
    from pqcrypto.sign import falcon_1024
    FALCON_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on the pqcrypto release
    falcon_1024 = None
    FALCON_AVAILABLE = False
from qsc.crypto.address import keccak_512
from qsc.generated import qsclegacy_pb2

HELLO_DOMAIN = b'QSC-P2P-PQ-HELLO-V1'
ACK_DOMAIN = b'QSC-P2P-PQ-ACK-V1'
TRANSCRIPT_DOMAIN = b'QSC-P2P-PQ-TRANSCRIPT-V2'
KEY_INFO = b'QSC-P2P-PQ-KEYS-V1'
IDENTITY_ALGORITHM = 'falcon_1024'
# Must cover the largest block (16 MiB) plus framing/signature overhead, and
# matches config.dev.max_receivable_bytes so the transport and application
# limits cannot disagree.
MAX_FRAME_SIZE = 32 * 1024 * 1024
HANDSHAKE_SKEW_SECONDS = 300


class PQHandshakeError(Exception):
    pass


class PQHandshakeStaleError(PQHandshakeError):
    """The peer hello timestamp aged out while the local event loop stalled."""
    pass


def identity_fingerprint(public_key: bytes) -> str:
    """128-character Keccak-512 fingerprint of a peer identity key."""
    return keccak_512(bytes(public_key)).hex()


def identity_fingerprint_legacy(public_key: bytes) -> str:
    """Old 64-character SHA-256 fingerprint, accepted for existing pins."""
    return hashlib.sha256(bytes(public_key)).hexdigest()


def load_or_create_identity(path: str) -> dict:
    if not FALCON_AVAILABLE:
        raise PQHandshakeError('Falcon-1024 is not available in this pqcrypto build')
    try:
        # POSIX permission bits only; Windows reports group/other bits for every
        # file, so the check would reject a valid identity there.
        if os.name == 'posix' and os.stat(path).st_mode & 0o077:
            raise PQHandshakeError('P2P identity file must not be readable by group/others')
        with open(path) as identity_file:
            data = json.load(identity_file)
        if data.get('algorithm') != IDENTITY_ALGORITHM:
            raise PQHandshakeError('unsupported P2P identity algorithm')
        public_key = bytes.fromhex(data['public_key'])
        secret_key = bytes.fromhex(data['secret_key'])
        if len(public_key) != falcon_1024.PUBLIC_KEY_SIZE:
            raise PQHandshakeError('invalid Falcon public key')
        if len(secret_key) != falcon_1024.SECRET_KEY_SIZE:
            raise PQHandshakeError('invalid Falcon secret key')
        return {'algorithm': IDENTITY_ALGORITHM,
                'public_key': public_key,
                'secret_key': secret_key}
    except FileNotFoundError:
        pass

    public_key, secret_key = falcon_1024.generate_keypair()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp_path = path + '.tmp'
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(tmp_path, flags, stat.S_IRUSR | stat.S_IWUSR)
    try:
        with os.fdopen(fd, 'w') as identity_file:
            json.dump({'algorithm': IDENTITY_ALGORITHM,
                       'public_key': public_key.hex(),
                       'secret_key': secret_key.hex()}, identity_file)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)
    os.replace(tmp_path, path)
    return {'algorithm': IDENTITY_ALGORITHM,
            'public_key': public_key,
            'secret_key': secret_key}


def _hello_signature_payload(nonce: bytes, public_key: bytes, kem_pk: bytes, timestamp: int) -> bytes:
    return (HELLO_DOMAIN + bytes(nonce) + bytes(public_key) + bytes(kem_pk) +
            int(timestamp).to_bytes(8, 'big'))


def _ack_signature_payload(transcript_hash: bytes, ciphertext: bytes) -> bytes:
    return ACK_DOMAIN + bytes(transcript_hash) + bytes(ciphertext)


def _kem_keypair():
    if hasattr(ml_kem_1024, 'keygen'):
        return ml_kem_1024.keygen()
    return ml_kem_1024.generate_keypair()


def _kem_encapsulate(public_key: bytes):
    if hasattr(ml_kem_1024, 'encaps'):
        return ml_kem_1024.encaps(public_key)
    return ml_kem_1024.encrypt(public_key)


def _kem_decapsulate(secret_key: bytes, ciphertext: bytes):
    if hasattr(ml_kem_1024, 'decaps'):
        return ml_kem_1024.decaps(secret_key, ciphertext)
    return ml_kem_1024.decrypt(secret_key, ciphertext)


class PQHandshake(object):
    def __init__(self, identity: dict, expected_peer_key: bytes = None):
        self._identity = identity
        self._expected_peer_key = expected_peer_key
        self._hello = None
        self._peer_hello = None
        self._kem_secret_key = None
        self._send_key = None
        self._receive_key = None
        self.is_client = None
        self.complete = False

    def make_hello(self) -> qsclegacy_pb2.PQHello:
        kem_pk, self._kem_secret_key = _kem_keypair()
        nonce = secrets.token_bytes(16)
        timestamp = int(time.time())
        signature = falcon_1024.sign(
            self._identity['secret_key'],
            _hello_signature_payload(nonce, self._identity['public_key'], kem_pk, timestamp))
        self._hello = qsclegacy_pb2.PQHello(falcon_pk=self._identity['public_key'],
                                           kem_pk=kem_pk,
                                           nonce=nonce,
                                           timestamp=timestamp,
                                           signature=bytes(signature))
        return self._hello

    def process_hello(self, hello: qsclegacy_pb2.PQHello):
        if self._hello is None:
            raise PQHandshakeError('hello received before local hello')
        if self._peer_hello is not None:
            raise PQHandshakeError('duplicate hello')
        if len(hello.falcon_pk) != falcon_1024.PUBLIC_KEY_SIZE:
            raise PQHandshakeError('invalid peer Falcon key')
        if len(hello.kem_pk) != ml_kem_1024.PUBLIC_KEY_SIZE:
            raise PQHandshakeError('invalid peer ML-KEM key')
        if len(hello.nonce) != 16:
            raise PQHandshakeError('invalid handshake nonce')
        if abs(int(time.time()) - int(hello.timestamp)) > HANDSHAKE_SKEW_SECONDS:
            raise PQHandshakeStaleError('handshake timestamp outside allowed skew')
        if self._expected_peer_key is not None and bytes(hello.falcon_pk) != self._expected_peer_key:
            raise PQHandshakeError('peer Falcon key does not match configured pin')

        payload = _hello_signature_payload(hello.nonce, hello.falcon_pk,
                                           hello.kem_pk, hello.timestamp)
        if not falcon_1024.verify(bytes(hello.falcon_pk), payload, bytes(hello.signature)):
            raise PQHandshakeError('invalid hello signature')

        self._peer_hello = hello
        self.is_client = bytes(self._hello.nonce) < bytes(hello.nonce)
        if bytes(self._hello.nonce) == bytes(hello.nonce):
            self.is_client = bytes(self._identity['public_key']) < bytes(hello.falcon_pk)

        if self.is_client:
            return None
        return self._make_ack()

    def _canonical_hellos(self):
        local = self._hello.SerializeToString(deterministic=True)
        peer = self._peer_hello.SerializeToString(deterministic=True)
        if self.is_client:
            return local, peer
        return peer, local

    def connection_key(self) -> bytes:
        client_hello, server_hello = self._canonical_hellos()
        return keccak_512(TRANSCRIPT_DOMAIN +
                          len(client_hello).to_bytes(4, 'big') + client_hello +
                          len(server_hello).to_bytes(4, 'big') + server_hello)

    def _transcript(self, ciphertext: bytes) -> bytes:
        client_hello, server_hello = self._canonical_hellos()
        return (TRANSCRIPT_DOMAIN +
                len(client_hello).to_bytes(4, 'big') + client_hello +
                len(server_hello).to_bytes(4, 'big') + server_hello +
                len(ciphertext).to_bytes(4, 'big') + bytes(ciphertext))

    def _derive_keys(self, shared_secret: bytes, ciphertext: bytes):
        transcript_hash = keccak_512(self._transcript(ciphertext))
        key_material = HKDF(algorithm=hashes.SHA256(),
                            length=64,
                            salt=transcript_hash,
                            info=KEY_INFO).derive(bytes(shared_secret))
        first, second = key_material[:32], key_material[32:]
        if self.is_client:
            self._send_key, self._receive_key = first, second
        else:
            self._send_key, self._receive_key = second, first
        self.complete = True
        return transcript_hash

    def _make_ack(self) -> qsclegacy_pb2.PQHelloAck:
        if self.is_client:
            raise PQHandshakeError('client cannot create an ack')
        ciphertext, shared_secret = _kem_encapsulate(bytes(self._peer_hello.kem_pk))
        transcript_hash = self._derive_keys(shared_secret, ciphertext)
        signature = falcon_1024.sign(
            self._identity['secret_key'],
            _ack_signature_payload(transcript_hash, ciphertext))
        return qsclegacy_pb2.PQHelloAck(ciphertext=ciphertext,
                                        nonce=self._peer_hello.nonce,
                                        transcript_hash=transcript_hash,
                                        signature=bytes(signature))

    def process_ack(self, ack: qsclegacy_pb2.PQHelloAck):
        if self.is_client is not True:
            raise PQHandshakeError('unexpected handshake ack')
        if len(ack.ciphertext) != ml_kem_1024.CIPHERTEXT_SIZE:
            raise PQHandshakeError('invalid ML-KEM ciphertext')
        transcript_hash = keccak_512(self._transcript(ack.ciphertext))
        if bytes(ack.transcript_hash) != transcript_hash:
            raise PQHandshakeError('transcript mismatch')
        if not falcon_1024.verify(bytes(self._peer_hello.falcon_pk),
                                  _ack_signature_payload(transcript_hash, ack.ciphertext),
                                  bytes(ack.signature)):
            raise PQHandshakeError('invalid ack signature')
        shared_secret = _kem_decapsulate(self._kem_secret_key, ack.ciphertext)
        self._derive_keys(shared_secret, ack.ciphertext)


class PQChannel(object):
    def __init__(self, send_key: bytes, receive_key: bytes, is_client: bool = True):
        self._send_key = AESGCM(bytes(send_key))
        self._receive_key = AESGCM(bytes(receive_key))
        self._send_direction = 1 if is_client else 2
        self._receive_direction = 2 if is_client else 1
        self._send_counter = 0
        self._receive_counter = 0

    @staticmethod
    def _nonce(direction: int, counter: int) -> bytes:
        return bytes((direction,)) + counter.to_bytes(11, 'big')

    def encrypt(self, plaintext: bytes) -> bytes:
        if self._send_counter >= 2 ** 88:
            raise PQHandshakeError('P2P send counter exhausted')
        nonce = self._nonce(self._send_direction, self._send_counter)
        self._send_counter += 1
        ciphertext = self._send_key.encrypt(nonce, bytes(plaintext), None)
        return struct.pack('>L', len(ciphertext)) + ciphertext

    def decrypt_frames(self, buffer: bytes):
        plaintexts = []
        while len(buffer) >= 4:
            length = struct.unpack('>L', buffer[:4])[0]
            if length <= 0 or length > MAX_FRAME_SIZE:
                raise PQHandshakeError('invalid encrypted frame length')
            if len(buffer) < 4 + length:
                break
            ciphertext = buffer[4:4 + length]
            buffer = buffer[4 + length:]
            if self._receive_counter >= 2 ** 88:
                raise PQHandshakeError('P2P receive counter exhausted')
            nonce = self._nonce(self._receive_direction, self._receive_counter)
            self._receive_counter += 1
            try:
                plaintexts.append(self._receive_key.decrypt(nonce, ciphertext, None))
            except Exception as exc:
                raise PQHandshakeError('P2P frame authentication failed') from exc
        return plaintexts, buffer
