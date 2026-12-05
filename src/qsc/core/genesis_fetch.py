# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Bootstrap the genesis block from a peer.

Genesis data is not shipped with the node: a fresh data directory fetches block
0 from a peer over the P2P protocol and caches it as ``<qsc_dir>/genesis.pb``.
The data is untrusted; what authenticates it is the pinned header hash in
``config.genesis_header_hashes`` plus the state root recomputed from the
block's own transactions, exactly as :class:`qsc.core.GenesisBlock` checks a
local file.

The client is deliberately synchronous: it runs once, before the node's Twisted
reactor starts, so it cannot interfere with the running P2P stack.
"""
import socket
import struct
import time

from qsc.core import config
from qsc.core.misc import logger
from qsc.generated import qsclegacy_pb2

#: P2P messages are length-prefixed with a 4-byte big-endian size.
FRAME_PREFIX = 4
#: Largest plaintext frame we accept while waiting for the genesis block.
MAX_FRAME_BYTES = 32 * 1024 * 1024


class GenesisFetchError(Exception):
    pass


def _wrap_message(message) -> bytes:
    data = message.SerializeToString()
    if not data:
        raise GenesisFetchError('refusing to send an empty P2P message')
    return struct.pack('>L', len(data)) + data


def _iter_messages(buffer: bytes, limit=None):
    """Split complete ``LegacyMessage`` frames; return them and the raw tail.

    ``limit`` caps how many frames are taken in one pass. That matters during
    the handshake: everything after the peer's plaintext hello/ack is
    ciphertext, so it must stay in the raw buffer instead of being parsed.
    """
    messages = []
    while len(buffer) >= FRAME_PREFIX and (limit is None or len(messages) < limit):
        size = struct.unpack('>L', buffer[:FRAME_PREFIX])[0]
        if size <= 0 or size > MAX_FRAME_BYTES:
            raise GenesisFetchError('invalid P2P frame length %d' % size)
        if len(buffer) < FRAME_PREFIX + size:
            break
        message = qsclegacy_pb2.LegacyMessage()
        message.ParseFromString(buffer[FRAME_PREFIX:FRAME_PREFIX + size])
        buffer = buffer[FRAME_PREFIX + size:]
        messages.append(message)
    return messages, buffer


def parse_peer(peer: str):
    """Split ``host:port`` (including ``[v6]:port``) into ``(host, port)``."""
    text = str(peer).strip()
    if not text:
        raise GenesisFetchError('empty peer address')
    if text.startswith('['):
        host, _, rest = text[1:].partition(']')
        port = rest.lstrip(':')
    elif text.count(':') == 1:
        host, port = text.split(':')
    else:
        host, port = text, str(config.user.p2p_public_port)
    try:
        return host, int(port)
    except ValueError:
        raise GenesisFetchError('invalid peer address %r' % peer)


class _PeerSession(object):
    """One short-lived P2P connection used only to read the genesis block."""

    def __init__(self, host: str, port: int, timeout: float, identity_path=None):
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self.identity_path = identity_path
        self.sock = None
        self.channel = None
        self._raw = b''
        self._plain = b''
        self._messages = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def connect(self):
        deadline = time.time() + self.timeout
        self.sock = socket.create_connection((self.host, self.port),
                                             timeout=self.timeout)
        self.sock.settimeout(self.timeout)
        if getattr(config.user, 'p2p_pq_enabled', False):
            self._handshake(deadline)
        return self

    def _send(self, message):
        payload = _wrap_message(message)
        if self.channel is not None:
            payload = self.channel.encrypt(payload)
        self.sock.sendall(payload)

    def _drain(self):
        """Split complete messages out of what the peer has sent so far.

        Before the handshake the raw bytes are the plaintext frames; afterwards
        they are ciphertext. Anything left over stays in ``_raw`` so the part
        that arrived during the handshake is decrypted once keys exist.
        """
        if self.channel is None:
            messages, self._raw = _iter_messages(self._raw, limit=1)
            self._messages.extend(messages)
            return
        if self._raw:
            frames, self._raw = self.channel.decrypt_frames(self._raw)
            self._plain += b''.join(frames)
        messages, self._plain = _iter_messages(self._plain)
        self._messages.extend(messages)

    def _next_message(self, deadline: float):
        while True:
            self._drain()
            if self._messages:
                return self._messages.pop(0)
            timeout = deadline - time.time()
            if timeout <= 0:
                raise GenesisFetchError('timed out waiting for the genesis peer')
            self.sock.settimeout(timeout)
            chunk = self.sock.recv(65536)
            if not chunk:
                raise GenesisFetchError('peer closed the connection during bootstrap')
            self._raw += chunk

    def _handshake(self, deadline: float):
        from qsc.core.p2p.pq_handshake import (PQChannel, PQHandshake,
                                               identity_fingerprint,
                                               load_or_create_identity)
        import os

        path = (getattr(config.user, 'p2p_pq_identity_path', None) or
                os.path.join(config.user.qsc_dir, 'p2p_identity.json'))
        identity = load_or_create_identity(os.path.expanduser(path))
        handshake = PQHandshake(identity)
        self._send(qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.PQH,
            pqHello=handshake.make_hello()))
        # Both ends send a hello and the nonce ordering decides who is the
        # client; the client processes the ack, the server produces it.
        while not handshake.complete:
            message = self._next_message(deadline)
            if message.func_name == qsclegacy_pb2.LegacyMessage.PQH:
                ack = handshake.process_hello(message.pqHello)
                if ack is not None:
                    self._send(qsclegacy_pb2.LegacyMessage(
                        func_name=qsclegacy_pb2.LegacyMessage.PQHA, pqHelloAck=ack))
            elif message.func_name == qsclegacy_pb2.LegacyMessage.PQHA:
                handshake.process_ack(message.pqHelloAck)
            else:
                raise GenesisFetchError('peer replied %s during the PQ handshake'
                                       % message.func_name)
        self.channel = PQChannel(handshake._send_key, handshake._receive_key,
                                 handshake.is_client)
        logger.debug('PQ handshake with genesis peer %s:%s complete (%s)',
                     self.host, self.port,
                     identity_fingerprint(bytes(handshake._peer_hello.falcon_pk))[:16])

    def request_block(self, index: int, deadline: float):
        self._send(qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.VE,
            veData=qsclegacy_pb2.VEData(
                genesis_prev_hash=config.user.genesis_prev_headerhash)))
        self._send(qsclegacy_pb2.LegacyMessage(
            func_name=qsclegacy_pb2.LegacyMessage.FB,
            fbData=qsclegacy_pb2.FBData(index=int(index))))
        while True:
            message = self._next_message(deadline)
            if message.func_name == qsclegacy_pb2.LegacyMessage.PB and message.pbData is not None:
                return message.pbData.block


def verify_genesis_block(pb_block, network_type: str = 'mainnet'):
    """Authenticate a peer-supplied block against the pinned genesis.

    A peer is untrusted for the data: the block is accepted only when its stored
    and recomputed header hash both equal the pinned constant, it builds on the
    configured ``genesis_prev_headerhash``, and its header state root is the one
    this node computes by applying the block's own transactions.
    """
    from qsc.core.Block import Block
    from qsc.core.genesis_state import compute_genesis_state_root

    block = Block(pb_block)
    if int(block.block_number) != 0:
        raise GenesisFetchError('peer returned block #%d, not the genesis block'
                                % int(block.block_number))
    stored = bytes(block.headerhash)
    computed = bytes(block.blockheader.generate_headerhash(config.dev))
    expected = config.genesis_header_hashes.get(network_type)
    if expected is None:
        raise GenesisFetchError('no pinned genesis hash for network %r' % network_type)
    if stored != expected or computed != expected:
        raise GenesisFetchError(
            'fetched genesis does not match the pinned %s hash (stored=%s computed=%s expected=%s)'
            % (network_type, stored.hex(), computed.hex(), expected.hex()))
    previous = bytes(block.blockheader.pbdata.hash_header_prev)
    configured = bytes(config.user.genesis_prev_headerhash)
    if previous != configured:
        raise GenesisFetchError('fetched genesis belongs to a different chain '
                               '(prev=%s expected=%s)' % (previous.hex(), configured.hex()))
    committed_root = bytes(block.blockheader.pbdata.state_root)
    if compute_genesis_state_root(block) != committed_root:
        raise GenesisFetchError('fetched genesis state root does not match its transactions')
    return block


def fetch_genesis_block(peers, timeout: float = 30.0, network_type: str = 'mainnet'):
    """Try each ``host:port`` in order and return the first verified block."""
    peers = [peer for peer in (peers or []) if str(peer).strip()]
    if not peers:
        raise GenesisFetchError('no genesis peer configured (set genesis_peers or peer_list)')
    failures = []
    for peer in peers:
        deadline = time.time() + float(timeout)
        host, port = parse_peer(peer)
        try:
            with _PeerSession(host, port, timeout) as session:
                session.connect()
                pb_block = session.request_block(0, deadline)
            block = verify_genesis_block(pb_block, network_type)
            logger.info('Genesis block bootstrapped from peer %s', peer)
            return block
        except GenesisFetchError as exc:
            failures.append('%s: %s' % (peer, exc))
            logger.warning('Genesis bootstrap from %s failed: %s', peer, exc)
        except Exception as exc:  # socket errors, handshake errors, decode errors
            failures.append('%s: %s' % (peer, exc))
            logger.warning('Genesis bootstrap from %s failed: %s', peer, exc)
    raise GenesisFetchError('could not fetch the genesis block from any peer (%s)'
                            % '; '.join(failures))


def cache_genesis_block(block, path: str):
    """Write a verified block to ``path`` atomically."""
    import os
    import tempfile

    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    handle, tmp_path = tempfile.mkstemp(prefix='genesis-', suffix='.pb', dir=directory)
    try:
        with os.fdopen(handle, 'wb') as f:
            f.write(block.pbdata.SerializeToString(deterministic=True))
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    logger.info('Genesis block cached at %s', path)
    return path
