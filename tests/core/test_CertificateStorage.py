import threading
from unittest import TestCase
from unittest.mock import Mock, patch

from qsc.core import config, pos
from qsc.core.Block import Block
from qsc.core.BlockHeader import BlockHeader
from qsc.crypto.misc import certificate_digest, sha256
from qsc.generated import qsc_pb2

CERTIFICATE = b'QSC-FINALITY-CERT-V1' + bytes(range(120))


def _header(number):
    data = qsc_pb2.BlockHeader()
    data.block_number = number
    data.timestamp_seconds = 1000
    data.hash_header_prev = b'\x01' * 32
    data.reward_block = 10
    data.reward_fee = 0
    data.merkle_root = b'\x02' * 32
    data.state_root = b'\x03' * 32
    return BlockHeader(data)


def _payload(header):
    """The header hash payload without any certificate commitment."""
    return (BlockHeader.HEADERHASH_DOMAIN +
            header.block_number.to_bytes(8, 'big', signed=False) +
            header.timestamp.to_bytes(8, 'big', signed=False) +
            header.prev_headerhash +
            header.block_reward.to_bytes(8, 'big', signed=False) +
            header.fee_reward.to_bytes(8, 'big', signed=False) +
            header.tx_merkle_root +
            (header.state_root or bytes(32)) +
            header.base_fee.to_bytes(8, 'big', signed=False))


def _block(number, certificate=b'', digest=b'', header_certificate=b''):
    data = qsc_pb2.Block()
    data.header.block_number = number
    data.header.timestamp_seconds = 1000
    data.header.hash_header_prev = b'\x01' * 32
    data.header.merkle_root = b'\x02' * 32
    data.header.state_root = b'\x03' * 32
    if header_certificate:
        data.header.pos_certificate = header_certificate
    if digest:
        data.header.certificate_digest = digest
    if certificate:
        data.pos_certificate = certificate
    data.header.hash_header = bytes([number % 256]) * 32
    return Block(data)


class TestCertificateCommitment(TestCase):
    """The header hash commits the certificate, not the way it is stored."""

    def test_certificate_and_its_digest_hash_identically(self):
        number = pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT
        in_header = _header(number)
        in_header.pbdata.pos_certificate = CERTIFICATE
        by_digest = _header(number)
        by_digest.pbdata.certificate_digest = certificate_digest(CERTIFICATE)
        self.assertEqual(in_header.generate_headerhash(config.dev),
                         by_digest.generate_headerhash(config.dev))

    def test_certificate_header_matches_the_original_formula(self):
        # Byte compatibility with the pre-activation header hash: a header that
        # carries the certificate must hash exactly as it did before the digest
        # field existed.
        header = _header(1000)
        header.pbdata.pos_certificate = CERTIFICATE
        expected = sha256(_payload(header) + sha256(b'QSC-POS-CERT-V1' + CERTIFICATE))
        self.assertEqual(header.generate_headerhash(config.dev), expected)

    def test_header_without_certificate_is_unchanged(self):
        # Blocks below the certificate activation commit nothing extra, so their
        # header hashes stay identical to a node that never heard of the field.
        header = _header(1000)
        self.assertEqual(header.generate_headerhash(config.dev), sha256(_payload(header)))


class TestCertificatePlacement(TestCase):
    """Which certificate form a block may use at a given height."""

    ACTIVATION = pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT

    def test_before_activation_no_certificate_is_accepted(self):
        # Certificates start at the same height as the digest rule, so there is
        # no pre-activation form at all: not in the header, not in the body.
        block = _block(self.ACTIVATION - 1, header_certificate=CERTIFICATE)
        certificate, problem = block.finality_certificate()
        self.assertEqual(certificate, b'')
        self.assertIn('in the header', problem)
        block = _block(self.ACTIVATION - 1, certificate=CERTIFICATE)
        certificate, problem = block.finality_certificate()
        self.assertEqual(certificate, b'')
        self.assertIn('before activation', problem)
        block = _block(self.ACTIVATION - 1)
        self.assertEqual(block.finality_certificate(), (b'', None))

    def test_digest_before_activation_is_rejected(self):
        block = _block(self.ACTIVATION - 1, digest=certificate_digest(CERTIFICATE))
        certificate, problem = block.finality_certificate()
        self.assertEqual(certificate, b'')
        self.assertIn('before activation', problem)

    def test_activation_moves_the_certificate_to_the_body(self):
        block = _block(self.ACTIVATION, certificate=CERTIFICATE,
                       digest=certificate_digest(CERTIFICATE))
        certificate, problem = block.finality_certificate()
        self.assertIsNone(problem)
        self.assertEqual(certificate, CERTIFICATE)

    def test_header_certificate_after_activation_is_rejected(self):
        # Otherwise the same block would have two encodings: one with the bytes
        # in the header and one with them in the body.
        block = _block(self.ACTIVATION, header_certificate=CERTIFICATE)
        certificate, problem = block.finality_certificate()
        self.assertEqual(certificate, b'')
        self.assertIn('in the header', problem)

    def test_body_certificate_must_match_the_committed_digest(self):
        block = _block(self.ACTIVATION, certificate=CERTIFICATE,
                       digest=certificate_digest(b'another certificate'))
        certificate, problem = block.finality_certificate()
        self.assertEqual(certificate, b'')
        self.assertIn('does not match', problem)

    def test_body_certificate_without_a_digest_is_rejected(self):
        block = _block(self.ACTIVATION, certificate=CERTIFICATE)
        certificate, problem = block.finality_certificate()
        self.assertEqual(certificate, b'')
        self.assertIn('does not match', problem)

    def test_missing_certificate_is_left_to_the_quorum_check(self):
        block = _block(self.ACTIVATION)
        certificate, problem = block.finality_certificate()
        self.assertIsNone(problem)
        self.assertEqual(certificate, b'')


class TestStoredBlock(TestCase):
    """What pruning does to a block on disk."""

    def test_dropping_the_body_certificate_keeps_the_header_hash(self):
        number = pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT + 10
        block = _block(number, certificate=CERTIFICATE,
                       digest=certificate_digest(CERTIFICATE))
        block.pbdata.header.hash_header = block.blockheader.generate_headerhash(config.dev)
        stored = Block.deserialize(block.serialize())
        header_hash = stored.headerhash
        self.assertEqual(bytes(stored.pbdata.pos_certificate), CERTIFICATE)
        stored.pbdata.ClearField('pos_certificate')
        reread = Block.deserialize(stored.serialize())
        self.assertEqual(reread.headerhash, header_hash)
        self.assertEqual(bytes(reread.pbdata.pos_certificate), b'')
        self.assertEqual(reread.pbdata.header.certificate_digest,
                         certificate_digest(CERTIFICATE))


class TestCertificatePruning(TestCase):
    """Old certificate bytes are droppable; header hashes are not."""

    ACTIVATION = pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT
    TIP = ACTIVATION + 500
    KEEP = 400

    def _manager(self, blocks, finality_height=None):
        from qsc.core.ChainManager import ChainManager
        manager = ChainManager.__new__(ChainManager)
        manager.lock = threading.RLock()
        manager._state = Mock()
        manager._state.batch = object()
        manager._state.write_batch = Mock()
        manager._state.compact = Mock()
        manager._last_block = Mock()
        manager._last_block.block_number = self.TIP
        manager._finality_height = finality_height
        manager._certificates_pruned_to = 0
        manager._checkpoints_raw = object()
        manager._checkpoints_cache = {}
        manager.get_block_by_number = lambda number: blocks.get(number)
        return manager

    def _blocks(self, start, stop):
        blocks = {}
        for number in range(start, stop + 1):
            if number < self.ACTIVATION:
                blocks[number] = _block(number)
            else:
                blocks[number] = _block(number, certificate=CERTIFICATE,
                                        digest=certificate_digest(CERTIFICATE))
        return blocks

    def test_pruning_clears_old_certificates_and_keeps_headers(self):
        blocks = self._blocks(max(0, self.ACTIVATION - 5), self.TIP)
        hashes = {number: blocks[number].headerhash for number in blocks}
        manager = self._manager(blocks)
        with patch('qsc.core.ChainManager.configured_checkpoints', return_value={}), \
                patch('qsc.core.ChainManager.Block.put_block') as put_block:
            pruned = manager.prune_block_certificates(self.KEEP)
        cutoff = self.TIP - self.KEEP
        expected = sum(1 for number in range(self.ACTIVATION, cutoff + 1))
        self.assertEqual(pruned, expected)
        for number, block in blocks.items():
            if self.ACTIVATION <= number <= cutoff:
                self.assertEqual(bytes(block.pbdata.pos_certificate), b'')
            self.assertEqual(block.headerhash, hashes[number])
            if number < self.ACTIVATION:
                self.assertEqual(bytes(block.pbdata.header.pos_certificate), b'')
        self.assertTrue(put_block.called)

    def test_the_retention_window_keeps_its_certificates(self):
        blocks = self._blocks(self.TIP - 10, self.TIP)
        manager = self._manager(blocks)
        with patch('qsc.core.ChainManager.configured_checkpoints', return_value={}):
            pruned = manager.prune_block_certificates(self.KEEP)
        self.assertEqual(pruned, 0)
        for block in blocks.values():
            self.assertEqual(bytes(block.pbdata.pos_certificate), CERTIFICATE)

    def test_checkpoints_and_the_finalized_height_are_protected(self):
        blocks = self._blocks(self.ACTIVATION, self.TIP)
        checkpoint = self.ACTIVATION + 10
        manager = self._manager(blocks, finality_height=self.ACTIVATION + 20)
        with patch('qsc.core.ChainManager.configured_checkpoints',
                   return_value={checkpoint: b'\x09' * 32}):
            manager.prune_block_certificates(self.KEEP)
        self.assertEqual(bytes(blocks[checkpoint].pbdata.pos_certificate), CERTIFICATE)
        self.assertEqual(bytes(blocks[self.ACTIVATION + 20].pbdata.pos_certificate),
                         CERTIFICATE)
        self.assertEqual(bytes(blocks[self.ACTIVATION].pbdata.pos_certificate), b'')

    def test_zero_retention_keeps_every_certificate_without_a_checkpoint(self):
        # Zero means "follow the signed checkpoint"; with none configured there
        # is no trusted floor, so nothing is old enough to be redundant.
        blocks = self._blocks(self.ACTIVATION, self.ACTIVATION + 5)
        manager = self._manager(blocks)
        with patch('qsc.core.ChainManager.configured_checkpoints', return_value={}):
            self.assertEqual(manager.prune_block_certificates(0), 0)
        for block in blocks.values():
            self.assertEqual(bytes(block.pbdata.pos_certificate), CERTIFICATE)

