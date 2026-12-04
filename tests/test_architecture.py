# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Structural tests for the modular architecture (see docs/architecture.rst).

These tests read the import graph with ``ast`` -- no extra dependency and no
import of the modules themselves -- and lock in the dependency rules that the
current tree already satisfies. Rules are added here in the migration phase
that makes them true, so the suite never carries a knowingly failing rule.
"""
import ast
import os
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'src'

# (importer prefix, forbidden prefixes, why)
LAYER_RULES = [
    ('qsc.generated', ['qsc.core', 'qsc.crypto', 'qsc.services', 'qsc.daemon',
                       'qsc.proxy', 'qsc.network_manifest', 'qsc.cli', 'qsc.main',
                       'qsc.dashboard'],
     'generated protobuf stubs are a leaf; they must not depend on project code'),
    ('qsc.crypto', ['qsc.core', 'qsc.services', 'qsc.daemon', 'qsc.proxy', 'qsc.cli',
                    'qsc.main', 'qsc.dashboard'],
     'cryptography primitives must not depend on node, storage or API code'),
    ('qsc.core', ['qsc.cli', 'qsc.daemon', 'qsc.dashboard', 'qsc.services', 'qsc.proxy',
                  'qsc.main', 'qsc.deploy'],
     'the core package must never import the application layer'),
    ('qsc.core.txs', ['qsc.core.p2p', 'qsc.core.processors', 'qsc.services',
                      'qsc.daemon', 'qsc.proxy', 'qsc.cli', 'qsc.dashboard'],
     'transaction types must stay independent of networking, services and the app'),
    ('qsc.daemon', ['qsc.cli', 'qsc.dashboard', 'qsc.main'],
     'the wallet daemon is a standalone entry point'),
    ('qsc.proxy', ['qsc.daemon', 'qsc.cli', 'qsc.dashboard', 'qsc.main', 'qsc.services'],
     'the proxy only speaks gRPC/core, not other entry points'),
]


def _module_name(path: Path) -> str:
    name = os.path.relpath(path, str(SRC))[:-3].replace(os.sep, '.')
    return name[:-9] if name.endswith('.__init__') else name


def _modules():
    modules = {}
    for dirpath, dirnames, filenames in os.walk(str(SRC / 'qsc')):
        dirnames[:] = [d for d in dirnames if d != '__pycache__']
        for filename in filenames:
            if filename.endswith('.py'):
                path = Path(dirpath) / filename
                modules[_module_name(path)] = path
    return modules


def _imports(path: Path):
    tree = ast.parse(path.read_text(), filename=str(path))
    found = set()
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        elif isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        found.update(name for name in names if name == 'qsc' or name.startswith('qsc.'))
    return found


def _matches(module: str, prefixes) -> bool:
    return any(module == prefix or module.startswith(prefix + '.') for prefix in prefixes)


class TestArchitecture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modules = _modules()
        cls.imports = {name: _imports(path) for name, path in cls.modules.items()}

    def test_layer_contracts(self):
        violations = []
        for importer_prefix, forbidden, why in LAYER_RULES:
            for module, imports in self.imports.items():
                if not _matches(module, [importer_prefix]):
                    continue
                for imported in imports:
                    if _matches(imported, forbidden):
                        violations.append('%s -> %s  (%s)' % (module, imported, why))
        self.assertEqual([], sorted(violations),
                         'Layer contract violated:\n  ' + '\n  '.join(sorted(violations)))

    def test_nothing_imports_the_entry_point(self):
        violations = ['%s -> %s' % (module, imported)
                      for module, imports in self.imports.items()
                      for imported in imports
                      if _matches(imported, ['qsc.main'])]
        self.assertEqual([], sorted(violations),
                         'qsc.main is an entry point and must not be imported:\n  ' +
                         '\n  '.join(sorted(violations)))



if __name__ == '__main__':
    unittest.main()
