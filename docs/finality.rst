.. _finality:

Finality
========

QSC has two finality paths: threshold-signed network-manifest checkpoints
(operator cadence) and, as a phase-1 step toward bonded finality, signed
attestation votes from the manifest keyring.

What "final" means here
------------------------

Finality in this phase is an attestation by a **trusted key set**, not an
economic guarantee. Read the limits before you rely on it:

* The keys that decide finality come from the network manifest keyring. They
  are not required to hold stake, and they are not slashed by the staking
  code. The set that decides finality and the set that loses money when it
  misbehaves are therefore not the same set.
* The proposer set and the finality set also differ. A party can influence
  block production without holding a finality key, and a finality key can
  sign without proposing. Bribing one set does not automatically pay the
  other, and an observer must watch both.
* Equivocation is attributable: two votes for one height, or two headers from
  one proposer, are evidence anyone can verify. Since block 1,200 the
  reporter of valid evidence is paid a capped share of the burned stake
  (``pos.SLASH_REPORTER_REWARD_BPS``), so publishing it is not pure altruism.
  A key that is slashed cannot rejoin the registry.
* Bonded finality is the target, not the current state: the attester tier
  signs with zero weight, and stake-weighted finality waits for the election
  phases described in :doc:`attesters`. Treat a phase-1 "final" block as a
  promise by the operators whose keys are in your manifest. Choose those
  operators, and the manifest file, with that in mind.

Attestation votes (phase 1)
---------------------------
* The validator set is the manifest keyring (``--manifest-keyring``); the quorum
  is ``ceil(2N/3)`` distinct valid keys.
* A validator node runs with ``--finality-key key.json`` (``key_id``,
  ``algorithm``, ``secret_key``, and ``public_key`` for ML-DSA); the key must
  match the keyring and the file must be mode ``0600``.
* Each vote signs
  ``QSC-FINALITY-VOTE-V1 || chain_id || height || headerhash``, where the chain
  ID is derived from the genesis block (see :ref:`chain-id`). Binding it
  prevents replaying votes on another chain. Nodes without a signing key still
  collect votes.
* A height becomes final only when the matching mainchain block has quorum; the
  certificate is persisted in ``<qsc_dir>/finality.json`` and
  ``ChainManager.set_finalized`` refuses conflicting or unknown blocks.
* Stake weights are read from the **state root of the voted block**, not the
  current tip, so later unstaking cannot change an earlier block's quorum.
* Equivocating keys are excluded immediately and persisted in the finality
  file; a restart cannot put them back into the quorum.
* Pending-vote and stake-weight caches are bounded, malformed hashes are
  rejected, and vote history older than the finalized height (or the 100-block
  window) is pruned.
* Signed equivocation evidence is persisted with the finality state and
  resubmitted automatically after a restart if the stake has not been slashed
  yet. Repeated votes are deduplicated before signature verification, and
  malformed vote messages add peer misbehavior points.
* Votes for heights more than 100 ahead of the local tip are ignored, and votes
  at/below the current finalized height are dropped.
* Finality uses a prevote and a precommit. A validator may prevote another
  block at the same height in a later round, so a 2-2 split can recover. It
  precommits only after seeing two thirds of the stake prevote that block, and
  then locks on it. A higher-round two-thirds prevote quorum unlocks it. Two
  different precommits at the same height are still equivocation and are
  slashable; prevotes are not slash evidence. The rule starts at
  ``pos.VOTE_ROUNDS_ACTIVATION_HEIGHT``, which is ``7150`` for the current
  live chain.
* Fork recovery refuses to roll back through a finalized height, so a reorg
  cannot undo an attested checkpoint or quorum vote.

Signed-checkpoint finality
--------------------------

* A checkpoint binds a height to a block header hash and is signed by the
  manifest threshold keys.
* ``ChainManager.finalized_height()`` returns the highest checkpoint height
  that is present on the local mainchain with the matching hash.
* ``ChainManager.add_block`` rejects a block at/below a finalized height that
  conflicts with the finalized block; ``verify_checkpoints`` rejects a
  mainchain that disagrees with a checkpoint.
* ``NodeInfo.finalized_height`` exposes it through ``GetNodeState``.
* ``PublicAPI.GetFinalityCertificate`` returns the finalized height, header
  hash and state root, optionally for a historical finalized height.

Quorum certificates
-------------------
``FinalityManager.certificate(height)`` assembles the votes collected for a
finalized height into a canonical quorum certificate with
``qsc.core.finality.build_certificate``:

* signers are de-duplicated by ``key_id`` and sorted, so the encoding is
  deterministic;
* the wire form is a ``FinalityCertificate`` protobuf (``version``, ``height``,
  ``headerhash``, then one ``{key_id, signature}`` per signer) behind the
  ``QSC-FINALITY-CERT-V1`` domain tag. The signer's algorithm is not carried: it
  is the validator registry entry for ``key_id``, which a verifier reads anyway
  to get the public key;
* ``certificate_bytes`` / ``certificate_size`` / ``certificate_id`` give that
  encoding, its wire size and a stable digest over it, and decoding accepts only
  the canonical encoding, so a certificate has exactly one byte string;
* ``verify_certificate(..., early_exit=True)`` stops as soon as a count or
  stake quorum is reached instead of checking every signature;
* every entry still carries one post-quantum signature. Aggregating them into a
  single succinct proof (EIP-8292-style aggregators, Aerie lattice SNARKs) is
  roadmap item 7; this encoding is the input that aggregation consumes and it
  does not change consensus rules.

Retiring a signature scheme
---------------------------
The ``consensus.signature_schemes`` policy namespace retires an algorithm for
the consensus roles, not only for transactions. The gate sits in the verifiers
themselves (``pos.verify_header``, ``pos.verify_attestation``,
``finality.verify_vote_signature`` / ``verify_certificate``), so from the
entry's ``effective_height`` a validator whose key uses the retired scheme can
no longer propose, attest or have its votes counted in a certificate. Block
validity reads the record from the state root it is already checking against
(the parent's), which is why validating a block never needs a second state
lookup; a node without that record retires nothing rather than halting.

A retirement is not final, but reversing it is deliberately slow: re-enabling a
retired scheme waits ``policy.POLICY_REENABLE_MIN_DELAY`` (40,000 blocks, four
weeks at the 60-second target) rather than the ordinary 10,000, so a retirement
cannot be promised and then undone inside the window holders were given, and a
key that leaked while the scheme was out of service does not become spendable
again without a month of notice. A planned sunset needs no extra field: schedule
``disabled`` at the intended height and wallets read that ``effective_height``
from the scheduled entry to warn early.

The scheme keys cover the four post-quantum algorithms and ``ed25519``, which is
accepted as a validator key and would otherwise be unretirable.
``RegisterValidatorTransaction`` refuses a retired algorithm from the entry's
height on, because such a key could take a registry slot and a bond and then
never sign a proposal: a retire-then-register spam would otherwise wedge
proposer selection. Retiring a scheme does not remove validators registered
before it or rescue their funds; their entries stay in the registry and their
accounts stay frozen until a key under a live scheme takes over, so a retirement
is normally paired with deregistration.

Where the certificate is stored
-------------------------------
A certificate is one signature per signer, so it grows with the signer count:
about 10 kB at a six-validator keyring and about 243 kB at a full 100-signer
ML-DSA-44 committee (398,754 B with 64 ML-DSA-44 attesters). A header commits the certificate for its parent by hashing
``H('QSC-POS-CERT-V1' || certificate)`` into the header hash, where ``H`` is
SHA-256 before block 3,100 and legacy Keccak-512 (64 bytes) from block 3,100;
carrying the
bytes themselves would mean 243 kB of signatures in every header a node stores
forever, which is why the header has no field for them.

Certificates and the digest split start at the same height
(``pos.CERTIFICATE_ACTIVATION_HEIGHT`` = ``pos.CERTIFICATE_DIGEST_ACTIVATION_HEIGHT``
= 2), so no chain writes them into a header: the header carries only the
32-byte digest (``certificate_digest``) and the certificate itself rides in the
block body (``Block.pos_certificate``). The header has no field for the bytes at
all, so each block has exactly one encoding and dropping the body certificate
later cannot change a header hash, a proposer signature or the chain identity.

Certificates start at block 2, not block 1, and that is not arbitrary: a
certificate attests that its own height was finalised, and genesis is never
voted on, so ``FinalityManager.certificate`` returns nothing for height 0. Block
1 is the first block that can certify a parent. From there every block needs a
quorum for its parent before a proposer can build on it, so the chain depends on
two thirds of bonded stake being online from the start.

The point is retention: because the header hash does not need the bytes, a node
can drop old certificates while keeping every header, transaction and state root.

What a node keeps is decided by the **lowest signed checkpoint**, not by a local
window. A checkpoint pins the header hash at its height and a header hash commits
every ancestor, so all blocks below it are fixed by a hash the network signed;
their quorum certificates prove nothing the checkpoint does not, and
``ChainManager.validate_pos_certificate`` stops requiring them there
(``checkpoints.certificate_verification_floor``). The checkpoint block itself is
exempt for the same reason: its hash is pinned, and a node that fast-synced its
state has no earlier state to check its certificate against, so the floor test
is ``<=``, not ``<``. Pruning therefore drops exactly
the certificates no node still reads, and a peer below the checkpoint still
accepts the history without them. ``certificate_retention_blocks`` overrides the
cutoff for a node that wants a larger window regardless; ``0`` means "follow the
checkpoint".

With no checkpoint configured nothing is pruned and every certificate is still
checked, so a node that has never been given a manifest behaves exactly as
before. Because the trusted floor only ever comes from a checkpoint, a node that
falls more than ``fast_sync_threshold_blocks`` behind bootstraps from that
checkpoint instead of replaying history (``fast_sync_enabled``, on by default)
— replaying it would stall on blocks whose certificates peers have dropped. A
node also starts fast sync at once when a peer's announced chain state shows a
large gap. Fast sync fetches the checkpoint block, its state snapshot and one
epoch plus the seed delay of prior headers in parallel, so the seed walk for
the next block can reach its anchor.

Limitations
-----------

* Attestation finality uses a static, permissioned keyring and has no bonds or
  slashing; a compromised quorum can finalize a conflicting chain. Checkpoint
  finality remains the fail-stop rule.
* A node with no checkpoint and no quorum votes has finalized height 0.

Bonded phase 2
--------------
``StakeTransaction``/``UnstakeTransaction``/``WithdrawStakeTransaction`` and
100% equivocation ``SlashTransaction`` add bonded stake, a 14-day unbonding
period and a height-aware minimum (1,000 QSC below height 4,800, 100,000 QSC
from height 4,800). When eligible bonded stake exists, the finality
quorum is two thirds of that stake; otherwise the phase-1 keyring count quorum
is used. See :ref:`staking`.

Offline validators
------------------

A validator whose machine is down cannot sign, so counting its bond forever
would leave the running validators short of two thirds for no reason. From
height 3500 (``pos.LIVE_SET_ACTIVATION_HEIGHT``) the quorum denominator is the
set of bonded validators that produced a block inside the last
``pos.LIVE_WINDOW_BLOCKS`` (288) heights. Liveness is read from the header
chain -- every node sees the proposer of every block, so every node computes the
same set -- and a validator that misses the whole window simply stops counting
until it proposes again.

The full bonded set is still used whenever the live set cannot be trusted: below
the activation height, when the window is short of blocks, and when fewer than
two bonded validators are live. So a chain that stalls completely keeps its
original denominator and resumes normally when the machines come back, and a
single surviving validator cannot finalize on its own.

The rule buys liveness, not safety under a partition: if the set splits into two
groups that both keep running and cannot see each other, each side counts only
its own members and both can finalize a chain. Keep the validator set on one
network, or accept that a network split is a governance event rather than
something the protocol resolves.
