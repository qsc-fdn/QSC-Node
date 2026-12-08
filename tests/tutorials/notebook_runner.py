#!/usr/bin/env python3
"""Execute one tutorial notebook's code cells in a single namespace.

The notebooks are written to be run top to bottom, so the runner does exactly
that: no cell is skipped, and an exception stops the run with the cell index in
the traceback. It is a separate process on purpose - a notebook starts a node,
signs transactions and rewrites process-global configuration, none of which
should leak into the test suite that invoked it.

Usage::

    QSC_SKIP_INSTALL=1 QSC_DEVNET_DIR=/tmp/devnet QSC_DEVNET_PORT=20300 \\
        python tests/tutorials/notebook_runner.py Tutorial/1-run-a-node.ipynb
"""
import json
import os
import sys
import traceback

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.join(REPO, 'src') not in sys.path:
    sys.path.insert(0, os.path.join(REPO, 'src'))


def run_notebook(path):
    """Run every code cell of ``path`` in order; raise on the first failure."""
    with open(path) as handle:
        notebook = json.load(handle)

    namespace = {'__name__': '__main__', '__file__': path}
    try:
        for index, cell in enumerate(notebook['cells']):
            if cell['cell_type'] != 'code':
                continue
            source = ''.join(cell['source'])
            print('\n=== %s cell %d ===' % (os.path.basename(path), index), flush=True)
            exec(compile(source, '%s#%d' % (path, index), 'exec'), namespace)
    finally:
        _stop_leftover_node(namespace)
    print('\n%s: all code cells executed' % os.path.basename(path), flush=True)


def _stop_leftover_node(namespace):
    """A cell that raised can leave the devnet node running; stop it here."""
    node = namespace.get('node')
    devnet = namespace.get('devnet')
    if node is None or devnet is None:
        return
    try:
        if node.poll() is None:
            devnet.stop_node(node)
    except Exception:                                 # already gone, or half started
        traceback.print_exc()


def main(argv):
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    run_notebook(argv[1])
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
