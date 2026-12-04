import unittest
from unittest import mock

from qsc.core import config, upgrades
from qsc.core.upgrades import (
    BONDED_STAKING,
    CHAIN_ID,
    ForkSchedule,
    MigrationError,
    MigrationStep,
    Upgrade,
    UpgradeScheduleError,
    UpgradeScheduleMismatch,
)


class FakeDB:
    def __init__(self, raw=None):
        self.raw = dict(raw or {})

    def get_raw(self, key, batch=None):
        if key not in self.raw:
            raise KeyError(key)
        return self.raw[key]

    def put_raw(self, key, value, batch=None):
        self.raw[key] = value


class FakeState:
    def __init__(self, state_version=None):
        self._db = FakeDB()
        self._state_version = (config.dev.state_version
                               if state_version is None else state_version)
        self.stamped = 0

    @property
    def state_version(self):
        return self._state_version

    def get_mainchain_height(self):
        return 10

    def get_state_version(self):
        return self._state_version

    def is_older_state_version(self):
        return self._state_version < config.dev.state_version

    def put_state_version(self):
        self.stamped += 1


class FakeChainManager:
    def __init__(self, state):
        self._state = state
        self.height = 10


class _HeightCase(unittest.TestCase):
    def set_height(self, target, attribute, value):
        old = getattr(target, attribute)
        setattr(target, attribute, value)
        self.addCleanup(setattr, target, attribute, old)


class TestForkSchedule(_HeightCase):
    def test_rejects_unknown_duplicate_and_negative_entries(self):
        with self.assertRaises(UpgradeScheduleError):
            ForkSchedule([Upgrade('unknown_upgrade', 0)])
        with self.assertRaises(UpgradeScheduleError):
            ForkSchedule([Upgrade(CHAIN_ID, 0), Upgrade(CHAIN_ID, 1)])
        with self.assertRaises(UpgradeScheduleError):
            ForkSchedule([Upgrade(CHAIN_ID, -1)])
        with self.assertRaises(UpgradeScheduleError):
            ForkSchedule([Upgrade(CHAIN_ID, 'soon')])

    def test_height_and_activation(self):
        schedule = ForkSchedule([Upgrade(CHAIN_ID, 10), Upgrade(BONDED_STAKING, 4)])
        self.assertEqual(10, schedule.height(CHAIN_ID))
        self.assertFalse(schedule.is_active(CHAIN_ID, 9))
        self.assertTrue(schedule.is_active(CHAIN_ID, 10))
        self.assertEqual((BONDED_STAKING,), schedule.active_at(5))
        self.assertEqual((BONDED_STAKING, CHAIN_ID), schedule.active_at(10))
        self.assertEqual(Upgrade(CHAIN_ID, 10), schedule.next_upgrade(4))
        self.assertEqual(Upgrade(BONDED_STAKING, 4), schedule.next_upgrade(0))
        self.assertIsNone(schedule.next_upgrade(10))
        with self.assertRaises(UpgradeScheduleError):
            schedule.height('unknown_upgrade')

    def test_description_does_not_affect_equality(self):
        described = ForkSchedule([Upgrade(CHAIN_ID, 3, 'documented')])
        plain = ForkSchedule([Upgrade(CHAIN_ID, 3)])
        self.assertEqual(described, plain)

    def test_encode_is_deterministic_and_round_trips(self):
        schedule = ForkSchedule([Upgrade(CHAIN_ID, 10, 'doc'), Upgrade(BONDED_STAKING, 0)])
        self.assertEqual(b'qsc-upgrades-v1\nbonded_staking 0\nchain_id 10\n',
                         schedule.encode())
        self.assertEqual(schedule, ForkSchedule.decode(schedule.encode()))
        self.assertEqual(schedule, ForkSchedule.decode(schedule.encode() + b'\n'))

    def test_decode_rejects_corrupt_schedules(self):
        with self.assertRaises(UpgradeScheduleError):
            ForkSchedule.decode(b'not-a-schedule\nchain_id 0\n')
        with self.assertRaises(UpgradeScheduleError):
            ForkSchedule.decode(b'qsc-upgrades-v1\nchain_id\n')
        with self.assertRaises(UpgradeScheduleError):
            ForkSchedule.decode(b'qsc-upgrades-v1\nunknown_upgrade 0\n')
        with self.assertRaises(UpgradeScheduleError):
            ForkSchedule.decode(b'\xff\xfe')

    def test_merge_accepts_new_upgrades_and_rejects_contradictions(self):
        committed = ForkSchedule([Upgrade(CHAIN_ID, 0)])
        configured = ForkSchedule([Upgrade(CHAIN_ID, 0), Upgrade(BONDED_STAKING, 7)])
        merged = committed.merged_with(configured)
        self.assertEqual((BONDED_STAKING, CHAIN_ID), merged.names())
        self.assertEqual(7, merged.height(BONDED_STAKING))

        with self.assertRaises(UpgradeScheduleMismatch) as raised:
            ForkSchedule([Upgrade(CHAIN_ID, 10)]).merged_with(ForkSchedule([Upgrade(CHAIN_ID, 0)]))
        self.assertIn('chain 10, configuration 0', str(raised.exception))

        # A committed-only upgrade cannot be honoured by this binary.
        with self.assertRaises(UpgradeScheduleMismatch):
            ForkSchedule([Upgrade(CHAIN_ID, 0), Upgrade(BONDED_STAKING, 5)]).merged_with(committed)
        # The other direction is the supported upgrade path: the binary knows an
        # upgrade the chain has not recorded yet, so it is added.
        extended = committed.merged_with(
            ForkSchedule([Upgrade(CHAIN_ID, 0), Upgrade(BONDED_STAKING, 5)]))
        self.assertEqual(5, extended.height(BONDED_STAKING))


class TestConfiguredSchedule(_HeightCase):
    def test_heights_come_from_configuration(self):
        self.set_height(config.user, 'chain_id_activation_height', 42)
        self.set_height(config.dev, 'stake_activation_height', 7)
        schedule = upgrades.configured_schedule()
        self.assertEqual(42, schedule.height(CHAIN_ID))
        self.assertEqual(7, schedule.height(BONDED_STAKING))
        self.assertTrue(schedule.is_active(BONDED_STAKING, 7))
        self.assertFalse(schedule.is_active(BONDED_STAKING, 6))


class TestCommittingSchedule(_HeightCase):
    def test_first_load_commits_and_later_loads_agree(self):
        state = FakeState()
        first = upgrades.load_schedule(state)
        self.assertIn(upgrades.SCHEDULE_KEY, state._db.raw)
        self.assertEqual(first, ForkSchedule.decode(state._db.raw[upgrades.SCHEDULE_KEY]))
        self.assertEqual(first, upgrades.load_schedule(state))

    def test_new_upgrade_extends_the_committed_schedule(self):
        state = FakeState()
        upgrades.commit_schedule(state, ForkSchedule([Upgrade(CHAIN_ID, 0)]))
        schedule = upgrades.load_schedule(state)
        self.assertEqual((BONDED_STAKING, CHAIN_ID), schedule.names())
        self.assertEqual(schedule, ForkSchedule.decode(state._db.raw[upgrades.SCHEDULE_KEY]))

    def test_configuration_change_refuses_to_start(self):
        state = FakeState()
        upgrades.commit_schedule(state, ForkSchedule([Upgrade(CHAIN_ID, 10),
                                                      Upgrade(BONDED_STAKING, 0)]))
        self.set_height(config.user, 'chain_id_activation_height', 0)
        with self.assertRaises(UpgradeScheduleMismatch) as raised:
            upgrades.load_schedule(state)
        self.assertIn(CHAIN_ID, str(raised.exception))

        upgrades.commit_schedule(state, ForkSchedule([Upgrade(CHAIN_ID, 0),
                                                      Upgrade(BONDED_STAKING, 5)]))
        with self.assertRaises(UpgradeScheduleMismatch):
            upgrades.load_schedule(state)

    def test_corrupt_committed_schedule_is_a_state_error(self):
        state = FakeState()
        state._db.raw[upgrades.SCHEDULE_KEY] = b'garbage'
        with self.assertRaises(MigrationError):
            upgrades.load_schedule(state)
        # The bad value is preserved for inspection, never overwritten.
        self.assertEqual(b'garbage', state._db.raw[upgrades.SCHEDULE_KEY])


class TestMigrations(_HeightCase):
    def _steps(self, calls):
        def recorder(chain_manager, migration, from_version):
            calls.append((chain_manager, migration, from_version))

        return (MigrationStep(3, 'third', recorder, None, 'third step'),
                MigrationStep(2, 'second', recorder, None, 'second step'),
                MigrationStep(4, 'gated', recorder, CHAIN_ID, 'gated step'))

    def test_pending_migrations_are_ordered_and_gated(self):
        steps = self._steps([])
        with mock.patch.object(upgrades, 'state_migrations', return_value=steps):
            self.assertEqual((2, 3, 4),
                             tuple(step.target_version
                                   for step in upgrades.pending_migrations(1, 10)))
            self.assertEqual((3, 4),
                             tuple(step.target_version
                                   for step in upgrades.pending_migrations(2, 10)))
            self.assertEqual((),
                             tuple(upgrades.pending_migrations(4, 10)))

            self.set_height(config.user, 'chain_id_activation_height', 100)
            self.assertEqual((2, 3),
                             tuple(step.target_version
                                   for step in upgrades.pending_migrations(1, 10)))

    def test_run_state_migrations_applies_each_step_once_in_order(self):
        state = FakeState()
        chain_manager = FakeChainManager(state)
        calls = []
        steps = self._steps(calls)
        handle = object()
        with mock.patch.object(upgrades, 'state_migrations', return_value=steps):
            applied = upgrades.run_state_migrations(chain_manager, 1, handle)
        self.assertEqual((2, 3, 4), tuple(step.target_version for step in applied))
        self.assertEqual(3, len(calls))
        self.assertIs(chain_manager, calls[0][0])
        self.assertIs(handle, calls[0][1])
        self.assertEqual(1, calls[0][2])
        self.assertEqual(0, state.stamped)

    def test_nothing_registered_for_an_old_version_stamps_the_current_one(self):
        state = FakeState(state_version=3)
        chain_manager = FakeChainManager(state)
        with mock.patch.object(upgrades, 'state_migrations', return_value=()):
            applied = upgrades.run_state_migrations(chain_manager, 3, object())
        self.assertEqual((), applied)
        self.assertEqual(1, state.stamped)

    def test_up_to_date_state_is_not_stamped(self):
        state = FakeState()
        chain_manager = FakeChainManager(state)
        with mock.patch.object(upgrades, 'state_migrations', return_value=()):
            upgrades.run_state_migrations(chain_manager, state.get_state_version(), object())
        self.assertEqual(0, state.stamped)


if __name__ == '__main__':
    unittest.main()
