# coding=utf-8
"""Devnet regression tests for finality deadlock, splits and chain sync.

These tests start real local nodes on a throwaway devnet built by
``tools/vote_split_devnet.py``.  Every node pair is joined by a TCP proxy, so
each test can form a real partition or stop nodes and heal the network.
"""
import os
import shutil
import sys
from unittest import TestCase

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

# The container CI job does not install the full node dependencies.  Skip the
# devnet suite there; the python-tests job installs them and runs this file.
for _module in ('yaml', 'simplejson', 'grpc', 'twisted', 'plyvel',
                'qsc.core.node'):
    pytest.importorskip(_module)

from tools.vote_split_devnet import (  # noqa: E402
    Harness,
    scenario_balanced,
    scenario_deadlock_split,
    scenario_lock_losing,
    scenario_quorum_loss,
    scenario_slow_round0_and_1_proposer,
    scenario_slow_round0_proposer,
    scenario_sync_after_outage,
)


def _log_tail(harness, lines=25):
    chunks = []
    for index, path in enumerate(harness.log_paths):
        try:
            with open(path, 'r', errors='replace') as handle:
                tail = handle.read().splitlines()[-lines:]
        except OSError:
            tail = ['<no log>']
        chunks.append('node-%d:\n%s' % (index, '\n'.join(tail)))
    return '\n\n'.join(chunks)


@pytest.mark.integration
class TestDevnetRegression(TestCase):
    def _run_scenario(self, scenario, timeout_note='', count=4):
        harness = Harness(REPO, scenario.__name__, count=count)
        try:
            ok = bool(scenario(harness))
            if not ok:
                self.fail('%s did not converge%s\n%s'
                          % (scenario.__name__, timeout_note,
                             _log_tail(harness)))
        finally:
            harness.close()
            shutil.rmtree(harness.workdir, ignore_errors=True)

    def test_balanced_split_heals(self):
        self._run_scenario(scenario_balanced)

    def test_2_2_precommit_deadlock_recovers(self):
        self._run_scenario(scenario_deadlock_split)

    def test_lock_on_losing_block_recovers(self):
        self._run_scenario(scenario_lock_losing)

    def test_chain_sync_after_outage(self):
        self._run_scenario(scenario_sync_after_outage)

    def test_quorum_loss_recovers(self):
        self._run_scenario(scenario_quorum_loss)

    def test_slow_round0_proposer_does_not_split(self):
        self._run_scenario(scenario_slow_round0_proposer)

    def test_slow_round0_proposer_does_not_split_5_nodes(self):
        self._run_scenario(scenario_slow_round0_proposer, count=5)

    def test_slow_round0_and_1_fallback_to_round_2_5_nodes(self):
        self._run_scenario(scenario_slow_round0_and_1_proposer, count=5)
