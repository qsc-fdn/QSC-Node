.. _scheme-adoption:

Adopting a new security primitive
=================================

When a better signature scheme, hash function or transport cipher appears, the
cost of adopting it depends on one thing only: **does it touch consensus state,
or only the signatures the chain verifies?** This page is the checklist for
answering that, and the file-by-file work for the common case.

The rule that keeps the cheap case cheap: an address is
``Keccak-512("QSC-ADDR-v1" ‖ public key)[-64:]`` with no descriptor byte, no
version byte and no scheme marker. The scheme is a property of the key, never of
the address, so a key under a new scheme is simply a new address.

Add now, fork later
-------------------

.. list-table::
   :header-rows: 1

   * - Change
     - Cost
     - What it needs
   * - New signature scheme
     - cheap
     - new scheme id + module; no genesis, no address change, no migration
   * - New hash for address derivation
     - chain-defining
     - new genesis (or every holder signing a migration); never a policy change
   * - New state-commitment hash or tree
     - fork + migration
     - activation height and a full state rebuild (``docs/state-commitment.rst``)
   * - New transaction hash / merkle hash
     - rebuild
     - ``txhash`` is committed in ``paginated_tx_hash``; history has to be rebuilt
   * - New transport cipher
     - non-consensus
     - versioned handshake and an overlap window (``docs/p2p-encryption.rst``)
   * - New manifest / release signing algorithm
     - non-consensus
     - rotate the keyring, ship a new manifest
   * - Retiring a scheme
     - policy
     - ``consensus.signature_schemes`` entry; no fork (``docs/finality.rst``)

The asymmetry is deliberate: **adding** an algorithm is a code change and a
chain that wants it later must fork for it, while **retiring** one is a 2/3
stake policy entry. That is why a plausible scheme should be added at genesis
rather than after launch — at height 0 the id is free and the size budget is
uncontested.

Adding a signature scheme
-------------------------

.. code-block:: text

   src/qsc/crypto/slhdsa.py            SCHEMES, SIGNATURE_TYPES (fresh id), MAX_SIGNATURE_SIZE,
                                       SUPPORTED_ALGORITHMS, SCHEME_ACTIVATION_HEIGHTS
   src/qsc/core/policy.py              SIGNATURE_SCHEME_KEYS (so it can be retired)
   src/qsc/core/pos.py                 _verify_signature allowlist (proposer, attestation)
   src/qsc/core/finality.py            _verify_one allowlist (votes, certificates)
   src/qsc/core/txs/RegisterValidatorTransaction.py   algorithm allowlist
   src/qsc/core/txs/SlashTransaction.py               evidence allowlist
   src/qsc/network_manifest.py         SIGNATURE_ALGORITHMS (release signing)
   tests/core/test_WireFormat.py       golden vectors
   tools/benchmark.py                  verify cost and signature size

Step by step:

#. **Register the module.** Add it to ``SCHEMES`` and take the lowest free id
   from ``slhdsa.RESERVED_SCHEME_IDS`` (``6``–``15``, reserved in
   ``docs/wire-format.rst``). An id is committed by the signature, so an id is
   never reused and a retired scheme's id stays burned even if the scheme
   returns. With ``pos.SCHEME_TAG_ACTIVATION_HEIGHT = 0`` every transaction
   carries the tag, so a public-key length that collides with an existing
   scheme (``PK_SIZE_TO_SCHEME``) is survivable here — it would not be on a
   chain with untagged history.
#. **Price the size.** ``SCHEMES[scheme].SIGNATURE_SIZE`` and any public-key
   growth above the legacy 67-byte descriptor feed
   ``Transaction._max_size_limit``; the largest signature, ``MAX_SIGNATURE_SIZE``,
   bounds the block-level allowance. A scheme with megabyte signatures is not
   "just another entry": it changes per-transaction and per-block capacity and
   therefore the fee market.
#. **Add it to ``SUPPORTED_ALGORITHMS``.** That tuple is the one list of what a
   node will verify; ``pos``, ``finality``, registration, slash evidence, the
   manifest and the wallet all read it, so a new scheme is one edit instead of
   five literals that can disagree. ``ed25519`` was exactly that bug: accepted
   as a validator key, absent from the policy key list, therefore impossible to
   retire. ``policy.SIGNATURE_SCHEME_KEYS`` still spells its names out (policy
   does not import the crypto modules) and a test asserts the two sets match.
#. **Add it to the policy keys.** Retirement has to be possible before anyone
   uses it, and the policy namespace only accepts the names it knows.
#. **Pin the bytes.** A scheme without a golden vector in
   ``tests/core/test_WireFormat.py`` is a scheme whose encoding will drift.
#. **Say which tier it serves.** Critical (premine, treasury, governance) or
   daily (spending); ``slhdsa.CRITICAL_SCHEME`` / ``DAILY_SCHEME`` and the
   wallet defaults decide who uses it. Consensus does not care.

Nothing else is needed: no genesis regeneration, no address migration, no state
version bump, and ``qsc.core.key_rotation`` already takes a ``KeyProfile`` and
never inspects an address.

Scheduling it instead of cutting over
-------------------------------------
A scheme can ship in a release long before it may be used. Put its first
height in ``slhdsa.SCHEME_ACTIVATION_HEIGHTS``; until then the transaction gate
(``Transaction._scheme_allowed``), registration and the consensus verifiers all
refuse it, even though the node can verify it. An empty map (the default) means
every supported algorithm is live from genesis, which is what a fresh chain
wants.

That is the answer to "adopt it later without an emergency": the verifier is in
the field for one or more releases, wallets can build keys and prove them
against testnet, and the switch is a height, not a release date. What it cannot
remove is the fork itself — a node without the verifier cannot follow a block
that uses the scheme — but it moves the risk out of the emergency and into a
planned height that is already tested.

Hybrid signatures
-----------------

The envelope carries exactly one public key and one signature, so "ML-DSA **and**
SLH-DSA" cannot be expressed by a new scheme id. A hybrid is a new **envelope
version**: ``Transaction._data.version`` is committed by the signature and
rejected when unknown, which is what makes that a clean cut rather than another
activation-height gate.

Changing a hash
---------------

* **Address derivation** re-derives every address. It is a new genesis (the
  ``QRL-ADDR-v1`` → ``QSC-ADDR-v1`` change was done that way), or every holder
  signing a migration under the old scheme. It can never be a policy change.
* **State commitment** changes the root, so it is an activation height plus a
  rebuild through ``StateMigration`` (``docs/upgrades.rst``).
* **Transaction hash** is committed in the paginated index, so a change is a
  history rebuild, not a patch.

Changing something outside consensus
------------------------------------

Transport encryption, the network manifest and release verification are
client-side rules: bump the handshake or keyring version, keep an overlap
window, and no fork is involved. Proposer, attestation and vote algorithms are
registry values, so a validator that upgrades rotates its own key and
re-registers.

Review questions
----------------

Before adopting any of these, answer:

#. Does it change what an **address** is, or only what a **signature** is?
#. Does it fit the existing size budget, and what does it cost per verification
   at the block rate?
#. Is it in every allowlist, and can it be retired through policy?
#. Is its encoding pinned by a vector, and does its id have no predecessor?
#. If it later proves weak, is the answer "disable through policy" — and if the
   answer is "we would have to fork", is that acceptable at this height?
