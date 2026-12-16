.. _wire-format:

Wire format
===========

Every byte string the chain signs or identifies, in one place, with the golden
vectors that pin it in ``tests/core/test_WireFormat.py``. Each layout is fixed
width wherever it can be: a new field is appended, or a version number is
incremented, never inserted into the middle of a preimage.

Transaction envelope
--------------------

A protobuf ``qsc.Transaction`` with a version and a scheme id, both part of what
is signed:

* ``version`` — the envelope layout. Version ``1`` is the pre-fork SHA-256
  envelope; version ``2`` is the Keccak-512 envelope used from
  ``pos.KECCAK512_ACTIVATION_HEIGHT`` (block 3,100). A node rejects a transaction
  whose version does not match the height, instead of silently ignoring unknown
  fields.
* ``signature_scheme`` — the on-chain scheme id (``slh_dsa_sha2_256s`` = 2,
  ``ml_dsa_44/65/87`` = 3/4/5). It must agree with the public key, and it is
  signed, so a signature cannot be re-read under another scheme. Ids ``6``–``15``
  are reserved (``slhdsa.RESERVED_SCHEME_IDS``) for schemes adopted after
  genesis; a node that does not know an id rejects the transaction rather than
  guessing, and an id is never reassigned, so a retired scheme's number stays
  burned. Reserving the block means a later adoption is an assignment, not a
  format decision taken under pressure.
* ``master_addr`` is optional: when it is empty the sender is derived from the
  public key. The public key itself is required today.

The signed bytes are::

    "QSC-TX-V2" ‖ chain_id[32] ‖ type[1] ‖ version[4] ‖ nonce[8] ‖ payload hash[H] ‖ scheme[4]

The payload hash ``H`` and the digest algorithm switch at the fork: SHA-256
(32 bytes) below it, legacy Keccak-512 (64 bytes) at and above it. ``type`` is
the id in ``Transaction.CODEMAP``; ``chain_id`` comes from ``qsc.core.chainid``
(derived from the genesis header hash). The transaction hash is
``H(payload hash ‖ signature ‖ public key ‖ nonce ‖ scheme ‖ version)`` — it
commits the signature, so a signed transaction cannot be mutated into a
different id.

Because the nonce is inside the signed bytes, a client sets it before signing
and the miner never rewrites it.

Block header
------------

``HEADERHASH_DOMAIN`` is ``b"QSC-HEADER-V2"``. The header hash is::

    domain ‖ version[4] ‖ number[8] ‖ timestamp[8] ‖ prev hash[H]
           ‖ reward_block[8] ‖ fee_reward[8] ‖ merkle root[H] ‖ state root[H]
           ‖ base_fee[8] ‖ round[4] ‖ certificate digest[H]?

* ``version`` is ``1`` below the fork (SHA-256, ``H = 32``) and ``2`` at and
  above it (legacy Keccak-512, ``H = 64``); the header hash commits the version,
  so an old and new header can never be confused. A block at the fork boundary
  accepts the old 32-byte parent hash.
* ``round`` is the proposal round the block was signed in. It is in the preimage,
  which is what makes two proposals at one height two distinct blocks; the
  proposer's signature repeats it.
* ``certificate digest`` is present only when the block commits its parent's
  quorum certificate, and it is the last field, so it cannot collide with a
  payload that happens to end in the same bytes. The certificate bytes
  themselves live in the block body (``Block.pos_certificate``), never in the
  header.
* ``merkle root`` is the transaction tree below. ``state root`` is the sparse
  Merkle root over committed accounts and reserved leaves.

Transaction tree
----------------

Leaves are ``H("QSC-TX-LEAF" ‖ txhash)``, internal nodes
``H("QSC-TX-NODE" ‖ left ‖ right)``, and the root is::

    H("QSC-TX-ROOT" ‖ leaf count[4] ‖ top)

An odd node is duplicated at its own level, which is safe because the root
commits the leaf count: a list and the same list with its last entry repeated
have different roots. A one-transaction block's root is not its transaction
hash.

Quorum certificate
------------------

``FinalityCertificate`` protobuf behind ``b"QSC-FINALITY-CERT-V1"``:

* ``version`` (``1``), ``height``, ``headerhash``;
* one signer per entry, ``{key_id, signature}``, sorted by ``key_id`` and
  de-duplicated, so the encoding is a function of the certificate and nothing
  else;
* no algorithm per signer: it is the validator registry entry for ``key_id``.

Decoding accepts only the canonical encoding, so a certificate has exactly one
byte string and ``certificate_id`` digests the certificate rather than one of
its encodings. The header commits ``H(domain ‖ certificate)`` as its
``certificate_digest``: SHA-256 (32 bytes) below the fork, legacy Keccak-512
(64 bytes) at and above it. Vote and certificate hashes are 64 bytes at the
fork.

State leaves
------------

Accounts and reserved records share one sparse Merkle tree. Leaves are addressed
by ``address_key(key)``: a 32-byte SHA-256 tree key below the fork, and a
64-byte Keccak-512 tree key at and above it (the path uses the first 256 bits;
value, leaf, node and empty hashes are 64 bytes too):

* accounts — a 64-byte address, ``Keccak-512("QSC-ADDR-v1" ‖ public key)[-64:]``,
  and the only account form consensus accepts; the 39-byte multisig address
  (descriptor ``11 00 00``) is the one other valid recipient. Legacy 39- and
  71-byte descriptor addresses are refused, because no scheme on this chain can
  produce their signature and a payment to one could never be spent.
  committed as a ``QSC-ACCOUNT-V3`` value;
* validator registry, delegation book, policy — one reserved key each, holding
  one protobuf record;
* timelocks — one leaf per lock at ``H("QSC-TIMELOCK-KEY-V1" ‖ lock id)``,
  so creating or settling a lock rewrites one small leaf. The reserved registry,
  policy and delegation addresses also become 64 bytes at the fork.

The timelock set and the local row indexes are not committed; every root builder
(``state_root_from_state``, ``build_persistent_tree``, the container overlays used
for genesis) produces the same root from the same committed leaves, which is what
a restart and a snapshot import both rely on.
