# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""
Benchmark QSC crypto, transaction validation, consensus apply/revert and block
assembly, then derive the bytes-bound TPS from the block budget.

Usage:
    PYTHONPATH=src python tools/benchmark.py
    PYTHONPATH=src python tools/benchmark.py --json out.json

The numbers are machine- and load-dependent; compare runs on the same host.
"""
import argparse
import json
import os
import shutil
import statistics
import tempfile
import time

from qsc.core import config
from qsc.core.Block import Block
from qsc.core.GenesisBlock import GenesisBlock
from qsc.core.Indexer import Indexer
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.State import State
from qsc.core.StateContainer import StateContainer
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.crypto import slhdsa
from qsc.crypto.misc import merkle_tx_hash
from qsc.crypto.xmss import XMSS, XMSSMT_TREE_HEIGHT

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLOCK_MIN_BYTES = 8 * 1024 * 1024
BLOCK_MAX_BYTES = 16 * 1024 * 1024
BLOCK_TIME_SECONDS = 60

# (label, scheme): 'xmss_mt' / 'xmss' are stateful; the rest are stateless.
SCHEMES = [
    ('ml_dsa_44', 'ml_dsa_44'),
    ('ml_dsa_65', 'ml_dsa_65'),
    ('ml_dsa_87', 'ml_dsa_87'),
    ('slh_dsa_sha2_256s', 'slh_dsa_sha2_256s'),
    ('xmss_mt (20/2)', 'xmss_mt'),
    ('xmss (h=10)', 'xmss'),
]

ITERATIONS = {
    'ml_dsa_44': {'keygen': 5, 'sign': 30, 'verify': 60, 'tx_validate': 30, 'apply': 20},
    'ml_dsa_65': {'keygen': 5, 'sign': 30, 'verify': 60, 'tx_validate': 30, 'apply': 20},
    'ml_dsa_87': {'keygen': 5, 'sign': 30, 'verify': 60, 'tx_validate': 30, 'apply': 20},
    'slh_dsa_sha2_256s': {'keygen': 3, 'sign': 3, 'verify': 20, 'tx_validate': 10, 'apply': 5},
    'xmss_mt': {'keygen': 3, 'sign': 3, 'verify': 30, 'tx_validate': 20, 'apply': 5},
    'xmss': {'keygen': 2, 'sign': 30, 'verify': 30, 'tx_validate': 20, 'apply': 10},
}


def bench(fn, iterations, warmup=1):
    for _ in range(warmup):
        fn()
    samples = []
    for _ in range(iterations):
        start = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - start)
    return statistics.median(samples), statistics.mean(samples)


def make_key(scheme):
    if scheme == 'xmss_mt':
        return XMSS.from_height(XMSSMT_TREE_HEIGHT, 'sha2_256')
    if scheme == 'xmss':
        return XMSS.from_height(10, 'sha2_256')
    return slhdsa.KeyPair.generate(scheme)


def sign(key, message):
    return key.sign(message)


def verify(key, message, signature):
    if isinstance(key, slhdsa.KeyPair):
        return slhdsa.verify(key.pk, message, signature)
    return XMSS.validate_signature(message, signature, key.pk)


def make_transfer(key, recipient):
    tx = TransferTransaction.create(addrs_to=[recipient], amounts=[1], message_data=None,
                                    fee=1, xmss_pk=key.pk)
    tx._data.nonce = 1
    tx.sign(key)
    return tx


def make_container(state, sender, recipient, balance=10 ** 15):
    sender_state = OptimizedAddressState.get_default(sender)
    sender_state.pbdata.balance = balance
    recipient_state = OptimizedAddressState.get_default(recipient)
    return StateContainer(addresses_state={sender: sender_state, recipient: recipient_state},
                          tokens=Indexer(b'token', None),
                          slaves=Indexer(b'slave', None),
                          lattice_pk=Indexer(b'lattice_pk', None),
                          multi_sig_spend_txs={},
                          votes_stats={},
                          block_number=1,
                          total_coin_supply=100,
                          current_dev_config=config.dev,
                          write_access=True,
                          my_db=state._db,
                          batch=None)


def setup_state():
    GenesisBlock.allow_custom_genesis(True)
    GenesisBlock.instance = None
    qsc_dir = tempfile.mkdtemp(prefix='qsc-benchmark-')
    shutil.copy(os.path.join(REPO_ROOT, 'tests', 'data', 'core', 'config.yml'), qsc_dir)
    shutil.copy(os.path.join(REPO_ROOT, 'tests', 'data', 'core', 'genesis.yml'), qsc_dir)
    config.user.qsc_dir = qsc_dir
    return qsc_dir, State()


def run(args):
    qsc_dir, state = setup_state()
    recipient = slhdsa.KeyPair.generate('ml_dsa_44').address
    message = b'qsc-benchmark'
    results = {'crypto': [], 'transactions': [], 'consensus': [], 'block': {}}

    print('Machine load at start:', os.getloadavg())
    print('Block budget: %.2f MiB min / %.2f MiB max, %d s block time, %d B/tx overhead\n' %
          (BLOCK_MIN_BYTES / 2 ** 20, BLOCK_MAX_BYTES / 2 ** 20,
           BLOCK_TIME_SECONDS, config.dev.tx_extra_overhead))

    for label, scheme in SCHEMES:
        iters = ITERATIONS[scheme]
        key = make_key(scheme)

        keygen_median, _ = bench(lambda: make_key(scheme), iters['keygen'])
        signature = sign(key, message)
        sign_median, _ = bench(lambda: sign(key, message), iters['sign'])
        verify_median, _ = bench(lambda: verify(key, message, signature), iters['verify'])
        assert verify(key, message, signature)

        tx = make_transfer(key, recipient)
        tx_validate_median, _ = bench(lambda: tx.validate(True), iters['tx_validate'])
        assert tx.validate(True)

        results['crypto'].append({
            'scheme': label,
            'keygen_ms': keygen_median * 1e3,
            'sign_ms': sign_median * 1e3,
            'verify_ms': verify_median * 1e3,
            'pk_bytes': len(key.pk),
            'sig_bytes': len(signature),
        })

        tx_bytes = tx.size
        txs_at_min = BLOCK_MIN_BYTES // (tx_bytes + config.dev.tx_extra_overhead)
        txs_at_max = BLOCK_MAX_BYTES // (tx_bytes + config.dev.tx_extra_overhead)
        verify_tps = 1.0 / verify_median if verify_median > 0 else float('inf')
        results['transactions'].append({
            'scheme': label,
            'tx_bytes': tx_bytes,
            'validate_ms': tx_validate_median * 1e3,
            'tps_8mib': txs_at_min / BLOCK_TIME_SECONDS,
            'tps_16mib': txs_at_max / BLOCK_TIME_SECONDS,
            'verify_bound_tps': verify_tps,
        })

        # Apply + revert (full state transition) for stateless schemes; XMSS
        # transactions additionally consume a one-time key, so skip them here.
        if isinstance(key, slhdsa.KeyPair):
            container = make_container(state, key.address, recipient)
            apply_median, _ = bench(lambda: (tx.apply(state, container), tx.revert(state, container)),
                                    iters['apply'])
            results['consensus'].append({
                'scheme': label,
                'apply_revert_ms': apply_median * 1e3,
                'ops_per_s': 1.0 / apply_median if apply_median > 0 else float('inf'),
            })

        print('%s: keygen %.1f ms, sign %.1f ms, verify %.1f ms, tx %d B (sig %d B, pk %d B), '
              'validate %.1f ms' % (label, keygen_median * 1e3, sign_median * 1e3,
                                    verify_median * 1e3, tx_bytes, len(signature), len(key.pk),
                                    tx_validate_median * 1e3))

    # Block assembly: merkle root over many hashes and a block with N transfers.
    hashes = [os.urandom(32) for _ in range(10000)]
    merkle_ms, _ = bench(lambda: merkle_tx_hash(hashes), 5, warmup=0)
    header_ms, _ = bench(lambda: Block.create(config.dev, 1, b'\x00' * 32, 0,
                                              [], recipient, None, None), 5)
    results['block']['merkle_10k_ms'] = merkle_ms * 1e3
    results['block']['header_create_ms'] = header_ms * 1e3

    key = slhdsa.KeyPair.generate('ml_dsa_44')
    txs = [make_transfer(key, recipient) for _ in range(200)]
    assemble_ms, _ = bench(lambda: Block.create(config.dev, 1, b'\x00' * 32, 0,
                                                txs, recipient, None, None), 3)
    block = Block.create(config.dev, 1, b'\x00' * 32, 0, txs, recipient, None, None)
    results['block']['assemble_200_ml_dsa_44_ms'] = assemble_ms * 1e3
    results['block']['block_200_tx_bytes'] = block.size

    print('\nMerkle root over 10k hashes: %.1f ms' % (merkle_ms * 1e3))
    print('Empty block assembly:        %.1f ms' % (header_ms * 1e3))
    print('Block with 200 ML-DSA-44 txs: %.1f ms, %d B' % (assemble_ms * 1e3, block.size))

    print('\n%-22s %10s %10s %10s %10s %10s' %
          ('scheme', 'tx B', 'validate', 'TPS@8MiB', 'TPS@16MiB', 'verify TPS'))
    for row in results['transactions']:
        print('%-22s %10d %8.1fms %10.1f %10.1f %10.1f' %
              (row['scheme'], row['tx_bytes'], row['validate_ms'],
               row['tps_8mib'], row['tps_16mib'], row['verify_bound_tps']))

    if args.json:
        with open(args.json, 'w') as f:
            json.dump(results, f, indent=2)
        print('\nwrote', args.json)

    shutil.rmtree(qsc_dir, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description='Benchmark QSC blockchain performance.')
    parser.add_argument('--json', default=None, help='write raw results to this file')
    run(parser.parse_args())


if __name__ == '__main__':
    main()
