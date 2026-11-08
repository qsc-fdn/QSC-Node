# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from hypothesis import given, settings, strategies as st

from qsc.core.state_snapshot import decode_snapshot, encode_snapshot
from qsc.core.state_tree import SparseMerkleTree, address_key

JSON_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers(min_value=-10**12, max_value=10**12) |
    st.text(max_size=20),
    lambda children: st.lists(children, max_size=5) |
    st.dictionaries(st.text(max_size=10), children, max_size=5),
    max_leaves=20,
)


@settings(max_examples=30, deadline=None)
@given(st.dictionaries(st.binary(min_size=1, max_size=64),
                       st.binary(min_size=0, max_size=64), max_size=20))
def test_smt_root_is_order_independent_and_proofs_verify(items):
    forward = SparseMerkleTree()
    reverse = SparseMerkleTree()
    for address, value in items.items():
        forward.update(address_key(address), value)
    for address, value in reversed(list(items.items())):
        reverse.update(address_key(address), value)
    assert forward.root == reverse.root

    for address, value in items.items():
        proof = forward.prove(address_key(address))
        assert proof['value'] == value
        assert SparseMerkleTree.verify_proof(
            proof['key'], proof['value'], proof['siblings'], forward.root)


@settings(max_examples=20, deadline=None)
@given(st.binary(min_size=1, max_size=64))
def test_smt_non_inclusion_proof(address):
    tree = SparseMerkleTree()
    tree.update(address_key(b'present'), b'value')
    key = address_key(b'absent-' + address)
    proof = tree.prove(key)
    assert proof['value'] is None
    assert SparseMerkleTree.verify_proof(
        proof['key'], None, proof['siblings'], tree.root)


@settings(max_examples=50, deadline=None)
@given(JSON_VALUES)
def test_snapshot_codec_round_trip(value):
    for compress in (False, True):
        assert decode_snapshot(encode_snapshot(value, compress=compress)) == value
