# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""State-schema migrations.

Each migration is keyed by the state version it produces and is registered with
:func:`migration_steps`, which :mod:`qsc.core.upgrades` runs in order at startup
(see that module for the schedule and the activation gates). Steps must be
deterministic: they rebuild state from committed blocks or committed balances
only, never from local configuration or wall-clock time.
"""
import os
import shutil

from qsc.core import config
from qsc.core.misc import db, logger
from qsc.core.State import State
from qsc.core.Block import Block
from qsc.core.AddressState import AddressState
from qsc.core.MultiSigAddressState import MultiSigAddressState
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.formulas import block_reward
from qsc.core.network_history import LEGACY_DUPLICATE_COINBASE_HEIGHTS


class StateMigration:
    """Ordered, idempotent transformations of the on-disk state."""

    def __init__(self):
        self._tmp_state = None

    ############################################################
    # Version 0 -> 1: different database layout
    ############################################################

    def state_migration_step_1(self, state: State) -> bool:
        """Open a fresh database and keep the old one for replay."""
        if state.is_older_state_version():
            db_dir_v1 = os.path.join(config.user.data_dir, config.dev.db_name + '2')
            self._tmp_state = State(state._db)  # DB pointing to the older state
            state._db = db.DB(db_dir_v1)  # DB pointing to the newer state
            return True
        return False

    def height_from_state_version_0(self) -> int:
        return self._tmp_state.get_mainchain_height()

    def block_from_state_version_0(self, block_number):
        return Block.get_block_by_number(self._tmp_state, block_number)

    def state_migration_step_2(self, state: State):
        """Swap the replayed database in and drop the old one."""
        del self._tmp_state
        self._tmp_state = None
        del state._db

        tmp_db_dir = os.path.join(config.user.data_dir, config.dev.db_name + "3")
        db_dir = os.path.join(config.user.data_dir, config.dev.db_name)
        shutil.move(db_dir, tmp_db_dir)
        tmp_db_dir = os.path.join(config.user.data_dir, config.dev.db_name + "2")
        shutil.move(tmp_db_dir, db_dir)
        state._db = db.DB()
        logger.warning("State Migration Finished")

    ############################################################
    # Version 1 -> 2
    ############################################################

    def migrate_to_v2(self, chain_manager, from_version: int = 1) -> None:
        """Rebuild the emission accounting for the whole chain.

        A version-0 database is first replayed block by block from the old
        database, so every address state, transaction metadata and the state
        tree are rebuilt with the current rules before the supply is verified.
        """
        if int(from_version) == 0:
            self._replay_from_state_version_0(chain_manager)

        state = chain_manager._state
        height = state.get_mainchain_height()
        logger.warning("Please Wait... Starting State Migration From Version 1 to %s",
                       state.state_version)
        logger.warning("Start blockheight %s", 1)
        total_block_reward = 0
        for block_number in range(1, height + 1):
            total_block_reward += int(block_reward(block_number, config.dev))
            if block_number % 1000 == 0:
                logger.warning("Migrated Block %s/%s", block_number, height)

        if chain_manager.height % 1000 != 0:
            logger.warning("Migrated Block %s/%s", chain_manager.height, height)

        logger.warning('Please Wait... While verifying State')
        total_balance = 0
        count = 0
        for address, _ in state._db.db:
            address_state = None
            if AddressState.address_is_valid(address):
                address_state = OptimizedAddressState.get_optimized_address_state(state, address)
            elif MultiSigAddressState.address_is_valid(address):
                address_state = chain_manager.get_multi_sig_address_state(address)

            if not address_state:
                continue

            count += 1
            total_balance += address_state.balance

            if count % 1000 == 0:
                logger.warning("Processed Address %s", count)

        if count % 1000 != 0:
            logger.warning("Processed Address %s", count)

        coinbase_balance = int(config.dev.coin_remaining_at_genesis * config.dev.shor_per_quanta
                               - total_block_reward)
        total_supply = total_balance + coinbase_balance
        if total_supply != config.dev.max_coin_supply * config.dev.shor_per_quanta:
            logger.warning('Total Supply: %s', total_supply)
            logger.warning('Total Max Coin Supply: %s',
                           config.dev.max_coin_supply * config.dev.shor_per_quanta)
            raise Exception('Total supply mismatch, State Verification failed')

        coinbase = OptimizedAddressState.get_optimized_address_state(
            state, config.dev.coinbase_address)
        coinbase.pbdata.balance = coinbase_balance
        coinbase.put_optimized_addresses_state(state, {config.dev.coinbase_address: coinbase})

        coinbase = OptimizedAddressState.get_optimized_address_state(
            state, config.dev.coinbase_address)
        if coinbase.balance != coinbase_balance:
            raise Exception('Unexpected Coinbase balance')

        state.put_state_version()

    def _replay_from_state_version_0(self, chain_manager) -> None:
        logger.warning("Please Wait... Starting State Migration From Version 0 to %s",
                       chain_manager._state.state_version)
        height = self.height_from_state_version_0()
        start_block_number = chain_manager._state.get_mainchain_height() + 1
        logger.warning("Start blockheight %s", start_block_number)
        for block_number in range(start_block_number, height + 1):
            block = self.block_from_state_version_0(block_number)
            if not chain_manager.add_block(block, check_stale=False):
                raise Exception('State migration failed while replaying block %s'
                                % block_number)
            if block_number % 1000 == 0:
                logger.warning("Migrated Block %s/%s", block_number, height)

        if chain_manager.height % 1000 != 0:
            logger.warning("Migrated Block %s/%s", chain_manager.height, height)
        self.state_migration_step_2(chain_manager._state)

    ############################################################
    # Version 2 -> 3
    ############################################################

    def migrate_to_v3(self, chain_manager, from_version: int = 2) -> None:
        """Credit the block reward lost in the legacy duplicate-coinbase block."""
        state = chain_manager._state
        coinbase = OptimizedAddressState.get_optimized_address_state(
            state, config.dev.coinbase_address)
        coinbase.pbdata.balance += int(block_reward(
            min(LEGACY_DUPLICATE_COINBASE_HEIGHTS), config.dev))
        coinbase.put_optimized_addresses_state(state, {config.dev.coinbase_address: coinbase})
        state.put_state_version()

    @staticmethod
    def migrate_to_v4(chain_manager, migration, from_version):
        """Version 4 adds no state layout change; record the version explicitly.

        Without a step the runner stamped the current version as a side effect
        of finding nothing to do. An explicit step makes the transition visible
        in the log and in ``state_migrations()``.
        """
        chain_manager._state.put_state_version()


def migration_steps():
    """The ordered migration plan consumed by :mod:`qsc.core.upgrades`."""
    from qsc.core.upgrades import MigrationStep

    return (
        MigrationStep(2, 'rebuild_supply', StateMigration.migrate_to_v2,
                      None,
                      'replay a version-0 database and verify the emission accounting'),
        MigrationStep(3, 'restore_legacy_coinbase_reward', StateMigration.migrate_to_v3,
                      None,
                      'credit the reward lost in the duplicate-coinbase block'),
        MigrationStep(4, 'record_state_v4', StateMigration.migrate_to_v4,
                      None,
                      'record the current state layout version'),
    )
