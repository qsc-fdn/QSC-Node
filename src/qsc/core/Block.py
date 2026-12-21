# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Block: the on-chain block structure.

Assembly (create), consensus validation (validate), and helpers for persisting
and reading blocks from the state DB.
"""
from collections import OrderedDict
from statistics import median
from typing import Optional

from google.protobuf.json_format import MessageToJson, Parse
from qsc.crypto.qrllib_compat import bin2hstr

from qsc.core.config import DevConfig
from qsc.core.misc import logger, ntp
from qsc.core.State import State
from qsc.core.txs.Transaction import Transaction
from qsc.core.txs.CoinBase import CoinBase
from qsc.core.BlockHeader import BlockHeader
from qsc.core.network_history import allows_duplicate_coinbase
from qsc.crypto.misc import merkle_tx_hash, certificate_digest
from qsc.generated import qsc_pb2


class _DryRunState:
    """State stand-in for validation-only transaction apply.

    Applying a transaction is needed to validate the next transaction in the
    same block. Only the policy undo journal writes through ``state``; during
    validation it must not touch the live database.
    """

    def put_policy_undo(self, *args, **kwargs):
        return None

    def delete_policy_undo(self, *args, **kwargs):
        return None

    def get_policy_undo(self, *args, **kwargs):
        return None


class Block(object):
    def __init__(self, protobuf_block=None):
        self._data = protobuf_block
        if protobuf_block is None:
            self._data = qsc_pb2.Block()

        self.blockheader = BlockHeader(self._data.header)

    def __eq__(self, other):
        equality = (self.block_number == other.block_number) and (self.headerhash == other.headerhash) and (
                self.prev_headerhash == other.prev_headerhash) and (self.timestamp == other.timestamp) and (
                           self.round_number == other.round_number)
        return equality

    @property
    def size(self):
        return self._data.ByteSize()

    @property
    def pbdata(self):
        """
        Returns a protobuf object that contains persistable data representing this object
        :return: A protobuf Block object
        :rtype: qsc_pb2.Block
        """
        return self._data

    @property
    def block_number(self):
        return self.blockheader.block_number

    @property
    def headerhash(self):
        return self.blockheader.headerhash

    @property
    def prev_headerhash(self):
        return self.blockheader.prev_headerhash

    @property
    def transactions(self):
        return self._data.transactions

    @property
    def round_number(self):
        return self.blockheader.round_number

    @property
    def block_reward(self):
        return self.blockheader.block_reward

    @property
    def fee_reward(self):
        return self.blockheader.fee_reward

    @property
    def timestamp(self):
        return self.blockheader.timestamp

    @staticmethod
    def from_json(json_data):
        pbdata = qsc_pb2.Block()
        Parse(json_data, pbdata)
        return Block(pbdata)

    def update_header_hash(self, dev_config: DevConfig, round_number: int = None):
        self.blockheader.update_header_hash(dev_config, round_number)
        self._data.header.MergeFrom(self.blockheader.pbdata)

    def to_json(self) -> str:
        # FIXME: Remove once we move completely to protobuf
        return MessageToJson(self._data, sort_keys=True)

    def serialize(self) -> str:
        return self._data.SerializeToString()

    @staticmethod
    def deserialize(data):
        pbdata = qsc_pb2.Block()
        pbdata.ParseFromString(bytes(data))
        block = Block(pbdata)
        return block

    @staticmethod
    def _copy_tx_pbdata_into_block(block, tx):
        block._data.transactions.extend([tx.pbdata])

    @staticmethod
    def create(dev_config: DevConfig,
               block_number: int,
               prev_headerhash: bytes,
               prev_timestamp: int,
               transactions: list,
               miner_address: bytes,
               seed_height: Optional[int],
               seed_hash: Optional[bytes],
               state_root: Optional[bytes] = None,
               base_fee: int = 0,
               coinbase_rewards=None,
               proposer_payout=None,
               proposer_stake=None,
               total_coin_supply: Optional[int] = None,
               timestamp: Optional[int] = None):
        """Assemble a new block.

        Prepend the coinbase (block reward + summed transaction fees) to the given
        transactions, build the transaction merkle root, and create the matching
        header with mining nonces zeroed.
        """
        block = Block()

        # Process transactions
        hashedtransactions = []
        fee_reward = 0

        for tx in transactions:
            fee_reward += tx.fee

        # Prepare coinbase tx
        total_reward_amount = BlockHeader.block_reward_calc(block_number, dev_config,
                                                            total_coin_supply) + fee_reward
        coinbase_tx = CoinBase.create(dev_config, total_reward_amount, miner_address, block_number,
                                      rewards=coinbase_rewards,
                                      proposer_payout=proposer_payout,
                                      proposer_stake=proposer_stake)
        hashedtransactions.append(coinbase_tx.txhash)
        Block._copy_tx_pbdata_into_block(block, coinbase_tx)  # copy memory rather than sym link

        for tx in transactions:
            hashedtransactions.append(tx.txhash)
            Block._copy_tx_pbdata_into_block(block, tx)  # copy memory rather than sym link

        txs_hash = merkle_tx_hash(hashedtransactions, height=block_number)  # FIXME: Find a better name, type changes

        tmp_blockheader = BlockHeader.create(dev_config=dev_config,
                                             blocknumber=block_number,
                                             prev_headerhash=prev_headerhash,
                                             prev_timestamp=prev_timestamp,
                                             hashedtransactions=txs_hash,
                                             fee_reward=fee_reward,
                                             seed_height=seed_height,
                                             seed_hash=seed_hash,
                                             state_root=state_root,
                                             base_fee=base_fee,
                                             total_coin_supply=total_coin_supply,
                                             timestamp=timestamp)

        block.blockheader = tmp_blockheader

        block._data.header.MergeFrom(tmp_blockheader.pbdata)

        block.update_header_hash(dev_config)

        return block

    def set_state_root(self, dev_config: DevConfig, state_root: bytes):
        """Set the state root and recompute the header hash."""
        seed_height = self.blockheader._seed_height
        seed_hash = self.blockheader._seed_hash
        self._data.header.state_root = bytes(state_root)
        self.blockheader = BlockHeader(self._data.header)
        self.blockheader._seed_height = seed_height
        self.blockheader._seed_hash = seed_hash
        self.blockheader.update_header_hash(dev_config, self.blockheader.round_number)
        self._data.header.MergeFrom(self.blockheader.pbdata)

    def update_mining_address(self, dev_config: DevConfig, mining_address: bytes):
        """
        Point the coinbase at a new miner address and recompute the header's
        merkle root accordingly (used by the miner before submitting a block).
        """
        coinbase_tx = Transaction.from_pbdata(self.transactions[0])
        coinbase_tx.update_mining_address(mining_address)
        hashedtransactions = []

        for tx in self.transactions:
            hashedtransactions.append(tx.transaction_hash)

        self.blockheader.update_merkle_root(dev_config, merkle_tx_hash(hashedtransactions, height=self.block_number))

        self._data.header.MergeFrom(self.blockheader.pbdata)

    def finality_certificate(self):
        """The parent's finality certificate this block carries, and what is wrong.

        From ``pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT`` (the same height
        certificates start at) the certificate is block data and the header
        commits only its digest, so a node can drop old certificate bytes
        without changing a header hash or a proposer signature. A body that does
        not match the committed digest is malformed. Below the activation height
        no certificate exists at all, so any certificate or digest there is
        rejected too.

        Returns ``(certificate, problem)``: ``problem`` is a message when the
        block breaks its height's rule, otherwise ``None``. An empty certificate
        is returned as-is and left for the quorum check to reject.
        """
        # Imported here: pos imports state modules that import Block at module
        # level, so a top-level import would be circular.
        from qsc.core import pos
        try:
            body_certificate = bytes(self.pbdata.pos_certificate or b'')
            digest = bytes(self.blockheader.pbdata.certificate_digest or b'')
        except (TypeError, ValueError):
            # An unreadable field reads as "no certificate", which the quorum
            # check then rejects at every height that requires one.
            return b'', None
        if self.block_number < pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT:
            if digest or body_certificate:
                return b'', ('Block #%s carries a finality certificate before activation'
                             % self.block_number)
            return b'', None
        if body_certificate and certificate_digest(body_certificate, height=self.block_number) != digest:
            return b'', ('Block #%s certificate does not match its committed digest'
                         % self.block_number)
        return body_certificate, None

    def signature_checks(self, certificate: bytes = b'') -> int:
        """Signature verifications this block forces on every node.

        One per signature a transaction verifies -- two for a slash, which
        checks both halves of the evidence -- plus one per finality certificate
        signer. The count is derived from committed bytes, so every node
        computes the same number.
        """
        checks = 0
        for proto_tx in self.transactions[1:]:
            kind = proto_tx.WhichOneof('transactionType')
            if kind == 'coinbase':
                continue
            checks += 2 if kind == 'slash' else 1
        if certificate:
            from qsc.core import finality
            cert = finality.decode_certificate(bytes(certificate))
            if cert:
                checks += len(cert.get('signers') or ())
                checks += len(cert.get('attesters') or ())
        return checks

    def validate_admission(self, chain_manager, future_blocks: OrderedDict) -> bool:
        """Header-level consensus checks that every block must pass.

        Covers duplicates, the parent, median-time-past, the proposer signature
        and the finality certificate. The transaction and coinbase economics
        are checked by :meth:`validate` and re-checked while applying the block,
        so a caller that reaches ``ChainManager.add_block`` directly cannot skip
        the rules that make the block that block.
        """
        if chain_manager.get_block_is_duplicate(self):
            logger.warning('Duplicate Block #%s %s', self.block_number, bin2hstr(self.headerhash))
            return False

        parent_block = chain_manager.get_block(self.prev_headerhash)
        dev_config = chain_manager.get_config_by_block_number(self.block_number)

        # If parent block not found in state, then check if its in the future block list
        if not parent_block:
            try:
                parent_block = future_blocks[self.prev_headerhash]
            except KeyError:
                logger.warning('Parent block not found')
                logger.warning('Parent block headerhash %s', bin2hstr(self.prev_headerhash))
                return False

        if not self._validate_parent_child_relation(parent_block):
            logger.warning('Failed to validate blocks parent child relation')
            return False

        # Median-time-past: a block's timestamp must be later than the median of
        # its last 11 ancestors, not merely later than its parent. Without it a
        # proposer can walk the clock backwards one header at a time (and shift
        # the clock bounds that other rules rely on).
        # Imported here: pos imports state modules that import Block at module
        # level, so a top-level import would be circular.
        from qsc.core import pos
        if self.block_number >= pos.HARDENING_ACTIVATION_HEIGHT:
            median_time = pos.median_time_past(chain_manager, parent_block)
            if median_time is not None and int(self.timestamp) <= int(median_time):
                logger.warning('Block #%s timestamp %s is not after median-time-past %s',
                               self.block_number, self.timestamp, median_time)
                return False

        if not chain_manager.validate_block_proposer(self.blockheader, dev_config):
            logger.warning('Failed proposer signature validation')
            return False

        certificate, problem = self.finality_certificate()
        if problem:
            logger.warning('%s', problem)
            return False
        if not chain_manager.validate_pos_certificate(parent_block, certificate,
                                                      self.block_number):
            logger.warning('Invalid finality certificate for the parent of block #%s',
                           self.block_number)
            return False

        if self.block_number >= pos.SIGNATURE_BUDGET_ACTIVATION_HEIGHT:
            checks = self.signature_checks(certificate)
            if checks > pos.MAX_BLOCK_SIGNATURE_CHECKS:
                logger.warning('Block #%s needs %d signature checks, above the %d budget',
                               self.block_number, checks,
                               pos.MAX_BLOCK_SIGNATURE_CHECKS)
                return False
        return True

    def validate(self, chain_manager, future_blocks: OrderedDict) -> bool:
        """
        Fully validate a received block against consensus rules.

        Rejects duplicates and blocks with an unknown parent, checks the
        parent/child relation and the proposer signature, requires exactly one
        coinbase (except the historical block 2078158), then rebuilds the
        transaction merkle root and fee reward from the block's transactions and
        confirms the header agrees. Returns True only if every check passes.
        """
        if not self.validate_admission(chain_manager, future_blocks):
            return False

        parent_block = chain_manager.get_block(self.prev_headerhash)
        dev_config = chain_manager.get_config_by_block_number(self.block_number)
        certificate, _ = self.finality_certificate()

        if len(self.transactions) == 0:
            return False

        parent_hash = getattr(parent_block, 'headerhash', None)
        parent_hash = bytes(parent_hash) if isinstance(parent_hash, (bytes, bytearray)) else b''
        last_block = getattr(chain_manager, 'last_block', None)
        last_hash = getattr(last_block, 'headerhash', None)
        last_hash = bytes(last_hash) if isinstance(last_hash, (bytes, bytearray)) else b''
        side_branch = bool(parent_hash and last_hash and parent_hash != last_hash)
        if side_branch:
            return self._validate_against_parent(chain_manager, parent_block, dev_config)

        try:
            state_container = chain_manager.new_state_container(set(),
                                                                self.block_number,
                                                                False,
                                                                None,
                                                                parent_headerhash=self.prev_headerhash)
            if state_container is None:
                return False

            coinbase_txn = Transaction.from_pbdata(self.transactions[0])
            coinbase_amount = coinbase_txn.amount

            # Load the reward/proposer accounts before validating the coinbase:
            # its payout/stake split may draw on an accumulated pending pool
            # (Mode 2 auto-stake), and an empty state container would look like
            # a zero pool and reject the promotion block.
            if not chain_manager.update_state_container(coinbase_txn, state_container):
                return False
            if not coinbase_txn.validate_all(state_container):
                return False
            # Validate user transactions against the state after the coinbase
            # and each earlier transaction, exactly as block application does.
            # Validation must be read-only: always use the dry-run state so a
            # policy undo journal entry is never written to the live database.
            validation_state = _DryRunState()
            can_apply = isinstance(getattr(state_container, 'addresses_state', None), dict)
            if can_apply and not coinbase_txn.apply(validation_state, state_container):
                return False

            free_txs = 0
            if not allows_duplicate_coinbase(self.block_number):
                for proto_tx in self.transactions[1:]:
                    if proto_tx.WhichOneof('transactionType') == 'coinbase':
                        logger.warning("Multiple coinbase transaction found")
                        return False
                    tx = Transaction.from_pbdata(proto_tx)
                    # Load every sender's state, not only master_addr spends:
                    # otherwise a plain transfer's nonce, signature and balance
                    # were never checked by Block.validate.
                    if not chain_manager.update_state_container(tx, state_container):
                        return False
                    if proto_tx.WhichOneof('transactionType') == 'slave':
                        for idx, slave_pk in enumerate(tx.slave_pks):
                            state_container.slaves.data.setdefault(
                                (tx.addr_from, slave_pk),
                                qsc_pb2.SlaveMetadata(access_type=tx.access_types[idx],
                                                      tx_hash=tx.txhash))
                    if not tx.validate_all(state_container):
                        return False
                    if not chain_manager.transaction_meets_base_fee(self, tx):
                        logger.warning('Base fee not met for tx in block #%s', self.block_number)
                        return False
                    if not chain_manager.transaction_pays_base_fee(self, tx):
                        free_txs += 1
                        if free_txs > chain_manager.free_tx_budget(self.block_number):
                            logger.warning('Block #%s carries more than %d zero-fee '
                                           'transactions', self.block_number,
                                           chain_manager.free_tx_budget(self.block_number))
                            return False
                    if can_apply and not tx.apply(validation_state, state_container):
                        logger.warning('Transaction %s failed to apply during validation',
                                       bin2hstr(tx.txhash))
                        return False

        except Exception as e:
            logger.warning('Exception %s', e)
            return False

        # Build transaction merkle tree, calculate fee reward, and then see if BlockHeader also agrees.
        hashedtransactions = []

        for tx in self.transactions:
            tx = Transaction.from_pbdata(tx)
            hashedtransactions.append(tx.txhash)

        fee_reward = 0
        for index in range(1, len(self.transactions)):
            fee_reward += self.transactions[index].fee

        # The coinbase must pay the protocol-defined reward split, not whatever
        # the proposer chose: totals alone cannot detect a diverted attester pool.
        if not chain_manager.validate_coinbase_rewards(self, parent_block, fee_reward):
            logger.warning('Invalid coinbase reward distribution')
            return False

        genesis_block = chain_manager.get_block_by_number(0)
        genesis_timestamp = genesis_block.timestamp if genesis_block is not None else None
        if not self.blockheader.validate(fee_reward,
                                         coinbase_amount,
                                         merkle_tx_hash(hashedtransactions, height=self.block_number),
                                         dev_config,
                                         chain_manager.total_coin_supply,
                                         genesis_timestamp):
            return False

        return True

    def validate_economics(self, chain_manager) -> bool:
        """Recheck header economics and coinbase split for a direct add_block.

        ``Block.validate`` already runs these checks for the P2P path. This
        helper lets ``ChainManager.add_block`` enforce the same boundary for
        every other caller that reaches the apply path directly.
        """
        if self.block_number == 0:
            return True
        try:
            parent_block = chain_manager.get_block(self.prev_headerhash)
            if parent_block is None or len(self.transactions) == 0:
                return False
            dev_config = chain_manager.get_config_by_block_number(self.block_number)
            tip = getattr(chain_manager, 'last_block', None)
            if (tip is not None and
                    bytes(self.prev_headerhash) != bytes(tip.headerhash)):
                # A competing block at the tip height is checked against its
                # parent's committed state, not the live tip that already
                # includes the other block at this height.
                return self._validate_against_parent(chain_manager, parent_block,
                                                      dev_config)
            coinbase_txn = Transaction.from_pbdata(self.transactions[0])
            if not isinstance(coinbase_txn, CoinBase):
                return False
            hashedtransactions = []
            fee_reward = 0
            for index, proto_tx in enumerate(self.transactions):
                tx = Transaction.from_pbdata(proto_tx)
                hashedtransactions.append(tx.txhash)
                if index > 0:
                    if (not allows_duplicate_coinbase(self.block_number) and
                            proto_tx.WhichOneof('transactionType') == 'coinbase'):
                        return False
                    fee_reward += int(tx.fee)
            coinbase_amount = int(coinbase_txn.amount)
            parent_supply = None
            getter = getattr(chain_manager, 'total_coin_supply_at_hash', None)
            if callable(getter):
                try:
                    parent_supply = getter(bytes(parent_block.headerhash))
                except Exception as exc:
                    logger.warning('Could not determine coin supply at parent #%s: %s',
                                   parent_block.block_number, exc)
                    parent_supply = None
            if parent_supply is None:
                logger.warning('Cannot check block reward for #%s: parent coin supply unknown',
                               self.block_number)
                return False
            if not chain_manager.validate_coinbase_rewards(self, parent_block, fee_reward):
                logger.warning('Invalid coinbase reward distribution')
                return False
            genesis_block = chain_manager.get_block_by_number(0)
            genesis_timestamp = genesis_block.timestamp if genesis_block is not None else None
            if not self.blockheader.validate(fee_reward,
                                             coinbase_amount,
                                             merkle_tx_hash(hashedtransactions,
                                                            height=self.block_number),
                                             dev_config,
                                             parent_supply,
                                             genesis_timestamp):
                return False
        except Exception as exc:
            logger.warning('Block #%s economics check raised %s', self.block_number, exc)
            return False
        return True

    def _validate_against_parent(self, chain_manager, parent_block,
                                 dev_config: DevConfig) -> bool:
        """Validate a side-branch block without reading the live tip state.

        A competing block at the tip height has a parent one block behind the
        tip, so address balances, nonces and the coin supply in the live DB are
        already past that parent. Header economics and the coinbase split are
        checked against the parent's committed state here; the full state
        transition (balances, signatures, nonces, state root) is validated when
        the branch is applied after the rollback, and a failing branch is
        discarded and the old chain restored.
        """
        try:
            coinbase_txn = Transaction.from_pbdata(self.transactions[0])
            if not isinstance(coinbase_txn, CoinBase):
                logger.warning('Block #%s does not start with a coinbase', self.block_number)
                return False
            coinbase_amount = int(coinbase_txn.amount)
            hashedtransactions = []
            fee_reward = 0
            for index, proto_tx in enumerate(self.transactions):
                tx = Transaction.from_pbdata(proto_tx)
                hashedtransactions.append(tx.txhash)
                if index > 0:
                    if (not allows_duplicate_coinbase(self.block_number) and
                            proto_tx.WhichOneof('transactionType') == 'coinbase'):
                        logger.warning('Multiple coinbase transaction found')
                        return False
                    fee_reward += int(tx.fee)
        except Exception as e:
            logger.warning('Exception %s', e)
            return False

        parent_supply = None
        getter = getattr(chain_manager, 'total_coin_supply_at_hash', None)
        if callable(getter):
            try:
                parent_supply = getter(bytes(parent_block.headerhash))
            except Exception as exc:
                logger.warning('Could not determine coin supply at parent #%s: %s',
                               parent_block.block_number, exc)
                parent_supply = None
        if parent_supply is None:
            logger.warning('Cannot check block reward for #%s: parent coin supply unknown',
                           self.block_number)
            return False

        if not chain_manager.validate_coinbase_rewards(self, parent_block, fee_reward):
            logger.warning('Invalid coinbase reward distribution')
            return False

        genesis_block = chain_manager.get_block_by_number(0)
        genesis_timestamp = genesis_block.timestamp if genesis_block is not None else None
        return self.blockheader.validate(fee_reward,
                                         coinbase_amount,
                                         merkle_tx_hash(hashedtransactions, height=self.block_number),
                                         dev_config,
                                         parent_supply,
                                         genesis_timestamp)

    def is_future_block(self, dev_config: DevConfig) -> bool:
        # Use the same tolerance as BlockHeader.validate, so a block that is
        # valid to add is not also held in the future-block queue.
        if self.timestamp > ntp.getTime() + dev_config.block_lead_timestamp:
            return True

        return False

    def _validate_parent_child_relation(self, parent_block) -> bool:
        return self.blockheader.validate_parent_child_relation(parent_block)

    @staticmethod
    def put_block(state: State, block, batch):
        state._db.put_raw(block.headerhash, block.serialize(), batch)

    @staticmethod
    def get_block(state: State, header_hash: bytes):
        try:
            data = state._db.get_raw(header_hash)
            return Block.deserialize(data)
        except KeyError:
            logger.debug('[get_block] Block header_hash %s not found', bin2hstr(header_hash).encode())
        except Exception as e:
            logger.error('[get_block] %s', e)

        return None

    @staticmethod
    def get_block_size_limit(state: State, block, dev_config: DevConfig):
        """
        Return the allowed block size: the median size of the last 10 blocks,
        clamped between the configured min and max block-size limits.

        Read stored block bytes and number mappings instead of deserializing
        ten full blocks. Large blocks can be several MB each, so this path runs
        on every mining round and should not allocate their transactions.
        """
        block_size_list = []
        number = block.block_number - 1
        window = int(getattr(dev_config, 'number_of_blocks_to_analyze', 10) or 10)
        for _ in range(0, window):
            if number < 0:
                break
            mapping = Block.get_block_number_mapping(state, number)
            if not mapping:
                return None
            try:
                block_size_list.append(len(state._db.get_raw(mapping.headerhash)))
            except KeyError:
                return None
            if number == 0:
                break
            number -= 1
        if not block_size_list:
            return None
        return min(dev_config.block_max_size_limit_in_bytes,
                   max(dev_config.block_min_size_limit_in_bytes,
                       dev_config.size_multiplier * median(block_size_list)))

    @staticmethod
    def remove_blocknumber_mapping(state: State, block_number, batch):
        state._db.delete(str(block_number).encode(), batch)

    @staticmethod
    def put_block_number_mapping(state: State, block_number: int, block_number_mapping, batch):
        state._db.put_raw(str(block_number).encode(), MessageToJson(block_number_mapping, sort_keys=True).encode(), batch)

    @staticmethod
    def get_block_number_mapping(state: State, block_number: int):
        try:
            data = state._db.get_raw(str(block_number).encode())
            block_number_mapping = qsc_pb2.BlockNumberMapping()
            return Parse(data, block_number_mapping)
        except KeyError:
            logger.debug('[get_block_number_mapping] Block #%s not found', block_number)
        except Exception as e:
            logger.error('[get_block_number_mapping] %s', e)

        return None

    @staticmethod
    def get_block_by_number(state: State, block_number: int):
        block_number_mapping = Block.get_block_number_mapping(state, block_number)
        if not block_number_mapping:
            return None
        return Block.get_block(state, block_number_mapping.headerhash)

    @staticmethod
    def get_block_header_hash_by_number(state: State, block_number: int):
        block_number_mapping = Block.get_block_number_mapping(state, block_number)
        if not block_number_mapping:
            return None
        return block_number_mapping.headerhash

    @staticmethod
    def last_block(state: State):
        block_number = state.get_mainchain_height()
        return Block.get_block_by_number(state, block_number)
