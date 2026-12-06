# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Height-gated consensus upgrades and the state migrations they schedule.

A consensus change that is not "always was true" needs a schedule: the block
height at which every node switches behaviour and, when the change also alters
the on-disk state, the ordered migration that rebuilds that state. This module
owns both halves:

* :class:`ForkSchedule` is the ordered set of named upgrades with their
  activation heights. It is small, deterministic and serialisable, so a node can
  commit it to its state DB on first load and compare it on every later load.
* :func:`load_schedule` is the startup gate. On a fresh chain it commits the
  schedule derived from configuration; afterwards it only verifies it. A node
  whose ``config.yml`` disagrees with the chain it is following refuses to start
  instead of silently producing a different chain from the same block.
* :func:`run_state_migrations` walks the state migrations in target-version
  order, applying exactly the steps the current state version is missing and
  skipping a step until the upgrade it belongs to is active.

Heights are consensus data: every node must use the same value. The copy stored
under ``b'upgrade_schedule'`` is this node's witness of what it was configured
with when it first saw the chain, so a later configuration change is an error
rather than a fork. The key is local metadata and is not part of the state root.

QSC is pre-launch, so every upgrade here activates at height 0 and the schedule
is genesis-active. The machinery exists so a live network can announce an
upgrade well before its height and have every node switch at the same block.
"""
from typing import Dict, Iterable, NamedTuple, Optional, Tuple

from qsc.core import config
from qsc.core.misc import logger


#: Sign with the chain ID derived from the genesis block the node loaded,
#: instead of the historical hard-coded constant (see ``docs/chain-id.rst``).
CHAIN_ID = 'chain_id'

#: Bonded staking: stake/unstake/withdraw, slashing and validator registration.
BONDED_STAKING = 'bonded_staking'

#: Upgrades a schedule may name. Adding one is part of the code change that
#: implements it; the name is what appears in the committed schedule.
KNOWN_UPGRADES = (CHAIN_ID, BONDED_STAKING)

#: State key holding the schedule this node loaded the chain with.
SCHEDULE_KEY = b'upgrade_schedule'

_SCHEDULE_MAGIC = 'qsc-upgrades-v1'


class UpgradeError(Exception):
    """Base class for upgrade-schedule and state-migration failures."""


class UpgradeScheduleError(UpgradeError):
    """A schedule is malformed: unknown name, duplicate entry or bad height."""


class UpgradeScheduleMismatch(UpgradeError):
    """Local configuration and the schedule committed on chain disagree."""


class MigrationError(UpgradeError):
    """A state migration could not be applied to this state."""


class Upgrade(NamedTuple):
    """A named consensus upgrade and the height at which it activates."""

    name: str
    height: int
    description: str = ''


def _height(value, name) -> int:
    try:
        height = int(value)
    except (TypeError, ValueError):
        raise UpgradeScheduleError('upgrade %r has a non-integer activation height %r'
                                   % (name, value))
    if height < 0:
        raise UpgradeScheduleError('upgrade %r has a negative activation height %d'
                                   % (name, height))
    return height


class ForkSchedule:
    """Named consensus upgrades and the height at which each activates."""

    def __init__(self, upgrades: Iterable[Upgrade]):
        by_name: Dict[str, Upgrade] = {}
        for upgrade in upgrades:
            name = str(upgrade.name)
            if name not in KNOWN_UPGRADES:
                raise UpgradeScheduleError('unknown upgrade %r' % name)
            if name in by_name:
                raise UpgradeScheduleError('upgrade %r is listed twice' % name)
            by_name[name] = Upgrade(name, _height(upgrade.height, name),
                                    upgrade.description)
        self._by_name = by_name

    @property
    def upgrades(self) -> Tuple[Upgrade, ...]:
        return tuple(self._by_name[name] for name in sorted(self._by_name))

    def names(self) -> Tuple[str, ...]:
        return tuple(sorted(self._by_name))

    def __contains__(self, name) -> bool:
        return name in self._by_name

    def __len__(self) -> int:
        return len(self._by_name)

    def __eq__(self, other) -> bool:
        # Descriptions are documentation only; encoded schedules decode without
        # them, so equality must compare names and heights alone.
        return isinstance(other, ForkSchedule) and self._key() == other._key()

    def _key(self) -> Tuple[Tuple[str, int], ...]:
        return tuple((upgrade.name, upgrade.height) for upgrade in self.upgrades)

    def __repr__(self) -> str:
        return 'ForkSchedule(%s)' % self.describe()

    def height(self, name: str) -> int:
        try:
            return self._by_name[name].height
        except KeyError:
            raise UpgradeScheduleError('unknown upgrade %r' % name)

    def is_active(self, name: str, block_number) -> bool:
        """Whether ``name`` is active in a block at ``block_number``."""
        return int(block_number) >= self.height(name)

    def active_at(self, block_number) -> Tuple[str, ...]:
        return tuple(upgrade.name for upgrade in self.upgrades
                     if int(block_number) >= upgrade.height)

    def next_upgrade(self, block_number) -> Optional[Upgrade]:
        pending = [upgrade for upgrade in self.upgrades
                   if upgrade.height > int(block_number)]
        if not pending:
            return None
        return min(pending, key=lambda upgrade: (upgrade.height, upgrade.name))

    def describe(self) -> str:
        return ', '.join('%s@%d' % (upgrade.name, upgrade.height)
                         for upgrade in self.upgrades) or 'empty'

    def encode(self) -> bytes:
        """Deterministic wire/storage form: a header plus ``name height`` lines."""
        lines = [_SCHEDULE_MAGIC]
        lines.extend('%s %d' % (upgrade.name, upgrade.height)
                     for upgrade in self.upgrades)
        return ('\n'.join(lines) + '\n').encode()

    @classmethod
    def decode(cls, data: bytes) -> 'ForkSchedule':
        try:
            text = bytes(data).decode()
        except (UnicodeDecodeError, TypeError):
            raise UpgradeScheduleError('upgrade schedule is not UTF-8 text')
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines or lines[0] != _SCHEDULE_MAGIC:
            raise UpgradeScheduleError('upgrade schedule has no %s header' % _SCHEDULE_MAGIC)
        upgrades = []
        for line in lines[1:]:
            name, separator, height = line.partition(' ')
            if not separator:
                raise UpgradeScheduleError('malformed upgrade entry %r' % line)
            upgrades.append(Upgrade(name, height, ''))
        return cls(upgrades)

    def merged_with(self, other: 'ForkSchedule') -> 'ForkSchedule':
        """Union of two schedules, refusing contradictory heights.

        An upgrade only this copy names is added (a new binary announcing an
        upgrade before its height); an upgrade only the committed copy names is
        an error, because this binary cannot honour an activation it does not
        implement.
        """
        if not isinstance(other, ForkSchedule):
            raise UpgradeScheduleError('can only merge another ForkSchedule')
        differences = []
        for name in sorted(set(self._by_name) | set(other._by_name)):
            if name in self and name in other and self.height(name) != other.height(name):
                differences.append('%s: chain %d, configuration %d'
                                   % (name, self.height(name), other.height(name)))
            elif name in self and name not in other:
                differences.append('%s: chain %d, configuration unset'
                                   % (name, self.height(name)))
        if differences:
            raise UpgradeScheduleMismatch(
                'configuration disagrees with the upgrade schedule committed on '
                'this chain (%s); every node must use the same activation heights'
                % '; '.join(differences))
        merged = {upgrade.name: upgrade for upgrade in other.upgrades}
        merged.update({upgrade.name: upgrade for upgrade in self.upgrades})
        return ForkSchedule(merged.values())

    def assert_compatible(self, other: 'ForkSchedule') -> None:
        """Raise :class:`UpgradeScheduleMismatch` if ``other`` would fork."""
        self.merged_with(other)


def configured_schedule() -> ForkSchedule:
    """Schedule implied by this node's configuration.

    ``chain_id_activation_height`` (user config) and ``stake_activation_height``
    (dev config, committed in the state dev-config) are the two heights that
    gate consensus behaviour today. Both default to 0: QSC is pre-launch, so the
    current rules are genesis-active.
    """
    return ForkSchedule([
        Upgrade(CHAIN_ID,
                getattr(config.user, 'chain_id_activation_height', 0),
                'sign with the chain ID derived from the loaded genesis block'),
        Upgrade(BONDED_STAKING,
                getattr(config.dev, 'stake_activation_height', 0),
                'bonded staking: stake, unstake, withdraw, slash, registration'),
    ])


def read_committed(state) -> Optional[ForkSchedule]:
    """The schedule committed in ``state``, or ``None`` on a fresh chain."""
    try:
        data = state._db.get_raw(SCHEDULE_KEY)
    except KeyError:
        return None
    except Exception as exc:
        raise UpgradeError('could not read the upgrade schedule: %s' % exc)
    if not data:
        return None
    try:
        return ForkSchedule.decode(bytes(data))
    except UpgradeScheduleError as exc:
        # Only this node writes the key, so a corrupt value is local damage: it
        # must be inspected, never silently overwritten.
        raise MigrationError('committed upgrade schedule is corrupt: %s' % exc)


def commit_schedule(state, schedule: ForkSchedule, batch=None) -> None:
    state._db.put_raw(SCHEDULE_KEY, schedule.encode(), batch)


def load_schedule(state) -> ForkSchedule:
    """Return the chain's upgrade schedule, committing it on first load."""
    configured = configured_schedule()
    committed = read_committed(state)
    if committed is None:
        commit_schedule(state, configured)
        logger.info('Upgrade schedule committed: %s (next: %s)',
                    configured.describe(), _next_description(configured, state))
        return configured
    schedule = committed.merged_with(configured)
    if schedule != committed:
        commit_schedule(state, schedule)
        logger.info('Upgrade schedule extended: %s (next: %s)',
                    schedule.describe(), _next_description(schedule, state))
    else:
        logger.info('Upgrade schedule: %s (next: %s)',
                    schedule.describe(), _next_description(schedule, state))
    return schedule


def _next_description(schedule: ForkSchedule, state) -> str:
    try:
        height = int(state.get_mainchain_height())
    except Exception:
        height = 0
    upcoming = schedule.next_upgrade(height)
    if upcoming is None:
        return 'none'
    return '%s at %d' % (upcoming.name, upcoming.height)


class MigrationStep(NamedTuple):
    """One state migration, keyed by the state version it produces.

    ``apply(chain_manager, migration, from_version)`` performs the step;
    ``upgrade`` optionally names the upgrade that must be active before the step
    may run (``None`` for a local repair that every chain needs).
    """

    target_version: int
    name: str
    apply: object
    upgrade: Optional[str] = None
    description: str = ''


def state_migrations() -> Tuple[MigrationStep, ...]:
    """State migrations, defined next to the code that transforms the state."""
    from qsc.core.StateMigration import migration_steps

    return migration_steps()


def pending_migrations(current_version, height, schedule: Optional[ForkSchedule] = None
                       ) -> Tuple[MigrationStep, ...]:
    """Steps missing from ``current_version`` that may run at ``height``."""
    current_version = int(current_version)
    height = int(height)
    if schedule is None:
        schedule = configured_schedule()
    pending = []
    for step in sorted(state_migrations(),
                       key=lambda candidate: (candidate.target_version, candidate.name)):
        if step.target_version <= current_version:
            continue
        if step.upgrade is not None and not schedule.is_active(step.upgrade, height):
            logger.info('State migration %s waits for upgrade %s (height %d)',
                        step.name, step.upgrade, schedule.height(step.upgrade))
            continue
        pending.append(step)
    return tuple(pending)


def run_state_migrations(chain_manager, current_version, migration, height=None
                         ) -> Tuple[MigrationStep, ...]:
    """Apply every missing state migration in target-version order.

    ``migration`` is the :class:`~qsc.core.StateMigration.StateMigration` handle
    the caller used for the version-0 database copy, so a replayed chain keeps
    reading from the old database until its final step swaps the files back.
    """
    state = chain_manager._state
    if height is None:
        height = state.get_mainchain_height()
    schedule = read_committed(state) or configured_schedule()
    steps = pending_migrations(current_version, height, schedule)
    for step in steps:
        logger.warning('Please Wait... Starting state migration %s: version %s -> %s (%s)',
                       step.name, current_version, step.target_version, step.description)
        step.apply(chain_manager, migration, int(current_version))
        logger.warning('State migration %s finished', step.name)
    if not steps and state.is_older_state_version():
        # No layout change is registered for the remaining versions; record the
        # version this binary understands so the node stops reporting the state
        # as stale on every start.
        logger.info('No migration registered for state version %s; recording %s',
                    state.get_state_version(), state.state_version)
        state.put_state_version()
    return steps
