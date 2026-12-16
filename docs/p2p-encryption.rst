.. _p2p-encryption:

P2P encryption
==============

QSC peers can negotiate an authenticated, post-quantum encrypted transport on
the normal P2P port. The design uses:

* **Falcon-1024** as the node's long-term identity signature.
* **ML-KEM-1024** for an ephemeral key encapsulation per connection.
* **HKDF-SHA256** to derive directional AES-256-GCM keys; the handshake
transcript hash and the user-facing identity fingerprint use legacy Keccak-512
(64 bytes, 128 hex characters). Existing 64-character SHA-256 fingerprints are
still accepted in ``p2p_pq_trusted_identities``.

Handshake
---------

Every node keeps a Falcon-1024 identity in
``<qsc_dir>/p2p_identity.json`` (mode ``0600``, created on the first P2P connection). On a
new connection both sides send a ``PQH`` hello containing their Falcon public
key, a fresh ML-KEM public key, a 16-byte nonce and a Falcon signature. The
side with the lower nonce is the client; the responder encapsulates a shared
secret to the client's ML-KEM key and returns a signed ``PQHA`` acknowledgement.
Both sides derive two AES-256-GCM keys from the shared secret and the canonical
transcript.

After the handshake, all normal P2P messages are encrypted and authenticated
frame-by-frame. The handshake itself is public-key data and is therefore sent
unencrypted.

Compatibility and downgrade
---------------------------

The handshake is opportunistic by default. If the peer does not answer with a
PQ handshake within ``p2p_pq_handshake_timeout`` seconds, the peer is
disconnected. Required mode is the default, so an active attacker cannot force
a downgrade by blocking or stripping the handshake.

For a mixed-version rollout, set::

    p2p_pq_required: false

to fall back to the plaintext protocol for peers without PQ support. That is a
compatibility mode, not a secure default, and ``qsc.core.security`` warns when
it is enabled.

Peer identity pins
------------------

Encryption alone does not prove who the peer is. To bind a remote IP to a
known Falcon identity, add its public key::

    p2p_pq_pins:
      203.0.113.10: "<falcon-public-key-hex>"

The public key is stored in the remote node's ``p2p_identity.json``; print it
with::

    python3 -c "import json; print(json.load(open('p2p_identity.json'))['public_key'])"

If the configured pin does not match the key presented in the handshake, the
connection is rejected. Without a pin, the transport is authenticated only to
the ephemeral peer key presented during that handshake.

Trusted identities and registry claims
--------------------------------------

A node can keep a list of accepted Falcon identity fingerprints (128 hex
characters, or the legacy 64-character SHA-256 form) under
``p2p_pq_trusted_identities`` and drop every other peer with
``p2p_pq_require_trusted: true``. The fingerprint of a node is printed by
``qsc-run-node`` and logged at startup.

A registered node may also claim the public address it serves on. With
``p2p_pq_trust_registry_claims: true`` a peer that passes the handshake from an
address an active registry entry claims is accepted even when its fingerprint is
not listed. A slashed or exited entry does not count. The claim authenticates
the connection only: a vote still counts by stake, so a free attester still
carries zero weight. A node behind NAT claims no address and still needs a
listed fingerprint. ``qsc-run-node`` writes ``p2p_pq_trust_registry_claims:
true`` in every config it makes; for a mainnet join it also writes the seed
fingerprints and ``p2p_pq_require_trusted: true``. A new validator or attester
therefore needs no edit on the peers that already run.

Configuration
-------------

.. list-table::
   :header-rows: 1

   * - Setting
     - Default
     - Meaning
   * - ``p2p_pq_enabled``
     - ``true``
     - Attempt the Falcon/ML-KEM handshake.
   * - ``p2p_pq_required``
     - ``true``
     - Disconnect peers that do not negotiate PQ transport.
   * - ``p2p_pq_handshake_timeout``
     - ``2.0``
     - Seconds before falling back to plaintext.
   * - ``p2p_pq_identity_path``
     - ``<qsc_dir>/p2p_identity.json``
     - Long-term Falcon identity file.
   * - ``p2p_pq_pins``
     - ``{}``
     - Optional ``ip: falcon-public-key-hex`` pins.
   * - ``p2p_pq_trusted_identities``
     - ``[]``
     - Falcon identity fingerprints accepted as authenticated.
   * - ``p2p_pq_require_trusted``
     - ``false``
     - Drop a peer whose fingerprint is not trusted. Needs a non-empty
       ``p2p_pq_trusted_identities`` list.
   * - ``p2p_pq_trust_registry_claims``
     - ``false``
     - With ``p2p_pq_require_trusted``, accept a peer whose source address an
       active registry entry claims.

Requirements
------------

The transport requires a ``pqcrypto`` build that exposes ``falcon_1024`` and
``ml_kem_1024`` (pinned to ``0.3.4`` here). If Falcon is unavailable, the node
logs the error and, only when ``p2p_pq_required`` is explicitly disabled,
continues with plaintext.

Local smoke test
----------------

``tools/p2p_smoke_test.py`` starts two nodes on free local ports and checks the
transport:

::

    PYTHONPATH=src python tools/p2p_smoke_test.py --mode secure
    PYTHONPATH=src python tools/p2p_smoke_test.py --mode fallback
    PYTHONPATH=src python tools/p2p_smoke_test.py --mode required
    PYTHONPATH=src python tools/p2p_smoke_test.py --mode pin

``secure`` verifies the Falcon/ML-KEM handshake, ``fallback`` verifies a
PQ-disabled peer, ``required`` verifies refusal of that peer, and ``pin``
verifies a configured-key mismatch is rejected. Use ``--keep`` to retain the
temporary node directories and logs.

Limitations
-----------

* The fallback is a deliberate compatibility feature and is downgradeable
  unless required mode is enabled.
* The Falcon identity is not a financial key. Back it up only if you rely on
  peer pins for identity continuity.
* Traffic analysis can still observe connection timing and approximate frame
  sizes.
