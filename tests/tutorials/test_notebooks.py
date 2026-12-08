"""Run the Tutorial/ notebooks end to end, one devnet each.

The notebooks are the documentation, so they double as the acceptance test for
the flows they describe: each one builds a throwaway single-validator chain,
mines on it, stakes, delegates and unstakes, and asserts its own numbers. A
change that breaks a step should fail on the revision that broke it, not in a
reader's Colab session a week later.

Every notebook runs in its own process (``notebook_runner.py``) because they
start nodes and rewrite process-global configuration. They are in this folder
rather than in ``tests/core`` so the default suite stays fast; CI runs them as
a separate step, and locally::

    PYTHONPATH=src pytest tests/tutorials -q -o addopts=""
"""
import os
import socket
import subprocess
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TUTORIAL = os.path.join(REPO, 'Tutorial')
RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'notebook_runner.py')

# Order matters when debugging: each notebook is independent, but this is the
# order a reader meets them in.
NOTEBOOKS = ['1-run-a-node.ipynb',
             '2-create-a-wallet.ipynb',
             '3-mining-without-staking.ipynb',
             '4-stake-to-earn.ipynb']

PORT_RANGE = range(20300, 21000, 10)   # each devnet needs base and base + 8
_CLAIMED = set()                       # ports handed out to earlier notebooks
NOTEBOOK_TIMEOUT = 900                 # a notebook mines and waits; minutes, not seconds


def _free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(('127.0.0.1', port))
        except OSError:
            return False
        return True


def _free_base_port(used):
    """A base port whose p2p and api ports are both free and not yet claimed."""
    for base in PORT_RANGE:
        if base in used:
            continue
        if _free(base) and _free(base + 8):
            used.add(base)
            return base
    raise RuntimeError('no free devnet port pair in %d..%d'
                       % (PORT_RANGE.start, PORT_RANGE.stop))


@pytest.mark.tutorial
@pytest.mark.parametrize('name', NOTEBOOKS)
def test_tutorial_notebook_completes(name, tmp_path):
    path = os.path.join(TUTORIAL, name)
    if not os.path.exists(path):
        pytest.fail('missing notebook: %s' % path)

    port = _free_base_port(_CLAIMED)
    environment = dict(os.environ)
    environment.update({
        # The repository is already checked out and installed: no clone, no pip.
        'QSC_SKIP_INSTALL': '1',
        'QSC_DEVNET_DIR': str(tmp_path / name.replace('.ipynb', '')),
        'QSC_DEVNET_PORT': str(port),
        'PYTHONPATH': os.pathsep.join(
            filter(None, [os.path.join(REPO, 'src'), environment.get('PYTHONPATH')])),
    })

    result = subprocess.run([sys.executable, '-u', RUNNER, path],
                            cwd=REPO, env=environment,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, timeout=NOTEBOOK_TIMEOUT)
    if result.returncode != 0:
        pytest.fail('%s failed (exit %d)\n\n%s'
                    % (name, result.returncode, result.stdout[-8000:]))
