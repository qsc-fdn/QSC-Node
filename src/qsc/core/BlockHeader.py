# coding=utf-8

from google.protobuf.json_format import MessageToJson, Parse
from qsc.crypto.qrllib_compat import bin2hstr

from qsc.core.config import DevConfig, user as user_config
from qsc.core.formulas import block_reward, tail_emission_reward
from qsc.core.misc import ntp, logger
from qsc.crypto.misc import sha256, certificate_digest
from qsc.generated import qsc_pb2


class BlockHeader(object):
    def __init__(self, protobuf_blockheader=None):
        """
        >>> BlockHeader() is not None
        True
        """
        self._seed_hash = None
        self._seed_height = None
        self._data = protobuf_blockheader
        if protobuf_blockheader is None:
            self._data = qsc_pb2.BlockHeader()

    @property
    def pbdata(self):
        """
        Returns a protobuf object that contains persistable data representing this object
        :return: A protobuf BlockHeader object
        :rtype: qsc_pb2.BlockHeader
        """
        return self._data

    @property
    def block_number(self):
        return self._data.block_number

    @property
    def timestamp(self):
        return self._data.timestamp_seconds

    @property
    def headerhash(self):
        return self._data.hash_header

    @property
    def prev_headerhash(self):
        return self._data.hash_header_prev

    @property
    def block_reward(self):
        return self._data.reward_block

    @property
    def fee_reward(self):
        return self._data.reward_fee

    @property
    def tx_merkle_root(self):
        return self._data.merkle_root

    @property
    def state_root(self):
        return self._data.state_root

    @property
    def base_fee(self):
        return self._data.base_fee

    @property
    def extra_nonce(self):
        return self._data.extra_nonce

    @property
    def pos_certificate(self):
        return self._data.pos_certificate

    @property
    def certificate_digest(self):
        """Commitment to the parent's finality certificate, from activation.

        Empty for every header before ``CERTIFICATE_DIGEST_ACTIVATION_HEIGHT``
        and for blocks that still carry the certificate itself.
        """
        return self._data.certificate_digest

    @property
    def mining_nonce(self):
        return self._data.mining_nonce

    HEADERHASH_DOMAIN = b'QSC-HEADER-V1'

    def generate_headerhash(self, dev_config: DevConfig):
        # PoS block hash: a plain SHA-256 over the consensus header fields.
        # PoW nonce/seed/Qryptonight are gone.
        payload = (self.HEADERHASH_DOMAIN +
                   self.block_number.to_bytes(8, byteorder='big', signed=False) +
                   self.timestamp.to_bytes(8, byteorder='big', signed=False) +
                   self.prev_headerhash +
                   self.block_reward.to_bytes(8, byteorder='big', signed=False) +
                   self.fee_reward.to_bytes(8, byteorder='big', signed=False) +
                   self.tx_merkle_root +
                   (self.state_root or bytes(32)) +
                   self.base_fee.to_bytes(8, byteorder='big', signed=False))
        # The finality certificate is committed by its digest, and only when one
        # is present. Every historical header has an empty certificate, so the
        # payload is byte-identical to what it was before this field existed.
        # From CERTIFICATE_DIGEST_ACTIVATION_HEIGHT the digest arrives on its own
        # and the certificate bytes live in the block body; the payload bytes are
        # the same either way, so the header hash does not change with storage.
        certificate = bytes(self.pos_certificate or b'')
        digest = bytes(self.certificate_digest or b'')
        if certificate:
            payload += certificate_digest(certificate)
        elif digest:
            payload += digest
        return sha256(payload)

    @staticmethod
    def create(dev_config: DevConfig,
               blocknumber: int,
               prev_headerhash: bytes,
               prev_timestamp: int,
               hashedtransactions: bytes,
               fee_reward: int,
               seed_height: int,
               seed_hash: bytes,
               state_root: bytes = None,
               base_fee: int = 0,
               total_coin_supply: int = None):
        bh = BlockHeader()
        bh._data.block_number = blocknumber

        if bh._data.block_number != 0:
            if getattr(user_config, 'deterministic_block_timestamp', False):
                bh._data.timestamp_seconds = prev_timestamp + 1
            else:
                bh._data.timestamp_seconds = int(ntp.getTime())
                # If current block timestamp is less than or equals to the previous block timestamp
                # then set current block timestamp 1 sec higher than prev_timestamp
                if bh._data.timestamp_seconds <= prev_timestamp:
                    bh._data.timestamp_seconds = prev_timestamp + 1
                if bh._data.timestamp_seconds == 0:
                    logger.warning('Failed to get NTP timestamp')
                    return
        else:
            bh._data.timestamp_seconds = prev_timestamp  # Set timestamp for genesis block

        bh._data.hash_header_prev = prev_headerhash
        bh._data.merkle_root = hashedtransactions
        bh._data.reward_fee = fee_reward
        bh._data.state_root = bytes(state_root or bytes(32))
        bh._data.base_fee = int(base_fee)

        bh._data.reward_block = bh.block_reward_calc(blocknumber, dev_config, total_coin_supply)

        if seed_hash is None:
            seed_hash = bytes(32)
        if seed_height is None:
            seed_height = 0

        bh._seed_hash = seed_hash
        bh._seed_height = seed_height
        bh.set_nonces(dev_config, 0, 0)
        return bh

    def update_merkle_root(self, dev_config: DevConfig, hashedtransactions: bytes):
        self._data.merkle_root = hashedtransactions
        self.set_nonces(dev_config, 0, 0)

    def set_nonces(self, dev_config: DevConfig, mining_nonce, extra_nonce=0):
        self._data.mining_nonce = mining_nonce
        self._data.extra_nonce = extra_nonce
        self._data.hash_header = self.generate_headerhash(dev_config)

    @staticmethod
    def block_reward_calc(block_number, dev_config: DevConfig, total_coin_supply: int = None):
        """
        return block reward for the block_n
        :return:
        """
        if block_number == 0:
            return dev_config.supplied_coins
        reward = int(block_reward(block_number, dev_config))
        if total_coin_supply is not None:
            reward += int(tail_emission_reward(total_coin_supply, dev_config))
        return reward

    def validate(self, fee_reward, coinbase_amount, tx_merkle_root, dev_config: DevConfig,
                 total_coin_supply: int = None, genesis_timestamp: int = None):
        current_time = ntp.getTime()
        allowed_timestamp = current_time + dev_config.block_lead_timestamp
        if self.timestamp > allowed_timestamp:
            logger.warning('BLOCK timestamp is more than the allowed block lead timestamp')
            logger.warning('Block timestamp %s ', self.timestamp)
            logger.warning('threshold timestamp %s', allowed_timestamp)
            return False

        # The genesis timestamp is part of the chain, not a local setting: use
        # the timestamp committed in block 0 so every node applies the same
        # lower bound. Fall back to the configured value for genesis itself.
        if genesis_timestamp is None:
            genesis_timestamp = user_config.genesis_timestamp
        if self.timestamp < genesis_timestamp:
            logger.warning('Timestamp lower than genesis timestamp')
            logger.warning('Genesis Timestamp %s', genesis_timestamp)
            logger.warning('Block Timestamp %s', self.timestamp)
            return False

        generated_hash = self.generate_headerhash(dev_config)
        if generated_hash != self.headerhash:
            logger.warning('received:   {}'.format(bin2hstr(self.headerhash)))
            logger.warning('calculated: {}'.format(bin2hstr(generated_hash)))
            logger.warning('Headerhash false for block: failed validation')
            return False

        if self.block_reward != self.block_reward_calc(self.block_number, dev_config, total_coin_supply):
            logger.warning('Block reward incorrect for block: failed validation')
            return False

        if self.fee_reward != fee_reward:
            logger.warning('Block Fee reward incorrect for block: failed validation')
            return False

        if self.block_reward + self.fee_reward != coinbase_amount:
            logger.warning('Block_reward + fee_reward doesnt sums up to coinbase_amount')
            return False

        if self.tx_merkle_root != tx_merkle_root:
            logger.warning('Invalid TX Merkle Root')
            return False

        return True

    def validate_parent_child_relation(self, parent_block):
        if not parent_block:
            logger.warning('Parent Block not found')
            return False

        if parent_block.block_number != self.block_number - 1:
            logger.warning('Block numbers out of sequence: failed validation')
            return False

        if parent_block.headerhash != self.prev_headerhash:
            logger.warning('Headerhash not in sequence: failed validation')
            return False

        if self.timestamp <= parent_block.timestamp:
            logger.warning('BLOCK timestamp must be greater than parent block timestamp')
            logger.warning('block timestamp %s ', self.timestamp)
            logger.warning('must be greater than %s', parent_block.timestamp)
            return False

        return True

    @staticmethod
    def from_json(json_data):
        pbdata = qsc_pb2.BlockHeader()
        Parse(json_data, pbdata)
        return BlockHeader(pbdata)

    def to_json(self):
        # FIXME: Remove once we move completely to protobuf
        return MessageToJson(self._data, sort_keys=True)
