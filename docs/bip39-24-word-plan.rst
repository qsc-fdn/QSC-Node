BIP39 24-Word Recovery Plan
===========================

Status: plan only. No code is changed yet.

Goal
----

Let the wallet create and recover addresses from a standard BIP39 24-word
English phrase. Keep random key generation and hexseed recovery as they are.
This is a wallet feature only. It needs no consensus change and no node fork.

Limit
-----

BIP39 defines how to encode 256 random bits as 24 words and how to turn the
words into a 64-byte seed. It does not define how to turn that seed into an
SLH-DSA or ML-DSA key. There is no standard BIP32 path for these schemes.

QSC must define its own key derivation rule. A phrase made by QSC will
recover the same QSC address only in a wallet that uses the same rule. It will
not match a BIP39 wallet for Bitcoin or another chain.

QRL 2.0 Wallet Design Reference
-------------------------------

The QRL 2.0 wallet design was checked in the public QRL repositories
(``theQRL/go-qrllib`` wallet packages and ``theQRL/qrl-web3-wallet``). Use
its security rules where they fit QSC.

* QRL 2.0 makes one 48-byte common seed from the operating system random
  source. It derives the key seed for each scheme from that common seed:
  SHA-256 for ML-DSA-87, and SHAKE-256 for SPHINCS+-256s.
* QRL 2.0 puts a 3-byte descriptor in the extended seed and in the address,
  so a seed is tied to one wallet type. It also binds each signature to that
  descriptor with a fixed signing context.
* The QRL 2.0 phrase is not BIP39. It is a custom 34-word phrase that
  encodes the descriptor and the 48-byte seed. QSC keeps the requested
  BIP39 24-word phrase, so a QSC phrase will not restore a QRL 2.0 wallet.
* QRL 2.0 uses strict length checks, a valid system random source, key
  zeroization where the language allows it, weak-key checks, canonical
  signatures, and an encrypted keystore with lock and unlock.

QSC applies these rules in this plan: one 48-byte QSC seed per index, a
separate hash step for each scheme, the scheme id in the input, strict
checks on every input, required wallet encryption for phrase-backed keys,
and tests that check no phrase or seed leaks into logs or plain files.

Sources checked:

* https://github.com/theQRL/go-qrllib/tree/main/wallet/common
  (``doc.go``, ``seed.go``, ``extendedseed.go``)
* https://github.com/theQRL/go-qrllib/tree/main/wallet/ml_dsa_87
* https://github.com/theQRL/go-qrllib/tree/main/wallet/sphincsplus_256s
* https://github.com/theQRL/go-qrllib/tree/main/wallet/misc (mnemonic code)
* https://github.com/theQRL/qrl-web3-wallet (wallet storage and lock state)

Derivation Options Considered
-----------------------------

Four options were compared. The first is chosen.

1. Two-layer seed derivation like QRL 2.0 (chosen).
   First make one 48-byte QSC seed from the BIP39 seed and the key index.
   Then make the scheme seed with a fixed tag, the scheme id, and the
   QSC seed: SHA-256 for ML-DSA and SHAKE256 for SLH-DSA. This follows the
   QRL 2.0 wallet design, where one common seed serves different schemes
   through a scheme-specific hash. The scheme id in the second step keeps
   ML-DSA-44, ML-DSA-65, and ML-DSA-87 apart. Both hash functions are
   standard and need no new library.

2. HKDF-SHA256 from the BIP39 seed.
   This is also safe and the project already uses HKDF for transport keys.
   It can make the same two-layer seeds. SHAKE256 is chosen because it is
   simple and QRL 2.0 already uses SHAKE-256 for its hash-based wallet seed.

3. BIP32 or SLIP-0010 style hardened path.
   This would give a familiar form such as ``m/44'/coin'/scheme'/index'``.
   It is not chosen. Non-hardened path steps need public-key child
   derivation, which has no definition for SLH-DSA or ML-DSA. A hardened
   path adds HMAC-SHA512 chain codes and path parsing but no extra security
   here. It could also make users think the phrase works in standard BIP32
   wallets, which it does not.

4. Raw slice of the BIP39 seed, or one PBKDF2 run for each key.
   This is not chosen. A raw slice has no domain separation between
   schemes, so the same bytes could become keys for two different
   algorithms. A new PBKDF2 run for each index is slow and makes recovery
   harder, with no gain because the 64-byte seed already has enough
   entropy for many independent child keys.

Do not use ``m/...`` path notation in the wallet or docs. It would suggest
BIP32 compatibility that does not exist.

Fixed Derivation Rule
---------------------

Use this rule exactly in the wallet, the CLI, the daemon API, and the tests.
Write it in the user docs so other wallets can copy it.

1. Phrase input
   * Accept 24 words only in step one. Reject other counts with a clear error.
   * Use the BIP39 English word list of 2048 words, bundled in the source.
   * Check that every word is in the list and that the 8-bit checksum is valid.
   * Decode the phrase to its 256-bit entropy.
   * Accept an optional BIP39 passphrase. The default passphrase is empty.
     Apply Unicode NFKD normalization to the phrase and to the passphrase.
   * Compute the 64-byte BIP39 seed with PBKDF2-HMAC-SHA512:
     password = normalized phrase, salt = ``"mnemonic"`` + normalized
     passphrase, 2048 rounds, 64 bytes.

2. QSC wallet seed
   Build this byte string:

   ``"QSC-BIP39-SEED-V1"``
   + four-byte big-endian key index
   + the 64-byte BIP39 seed

   Hash it with SHAKE256 and take the first 48 bytes. This is the QSC
   wallet seed for that index. The index is an unsigned 32-bit number from
   0 to 4294967295. Reject larger values. All fields have a fixed size, so
   the input has only one byte form.

3. Scheme seed
   Scheme ids are the existing on-chain ids: 2 for ``slh_dsa_sha2_256s``,
   3 for ``ml_dsa_44``, 4 for ``ml_dsa_65``, 5 for ``ml_dsa_87``.
   Build the input with a fixed tag, the one-byte scheme id, and the
   48-byte QSC wallet seed:
   * ML-DSA: SHA-256 of ``"QSC-BIP39-ML-DSA-V1"`` + scheme id + QSC wallet
     seed, 32 bytes, used as the FIPS 204 key generation seed ``xi``.
   * SLH-DSA: SHAKE256 of ``"QSC-BIP39-SLH-DSA-V1"`` + scheme id + QSC
     wallet seed, first 96 bytes, used as SK.seed || SK.prf || PK.seed.
     FIPS 205 uses n = 32 bytes for SLH-DSA-SHA2-256s, so the seed is
     3n = 96 bytes, not 48.

   The tags and the 48-byte QSC wallet seed size are fixed. Scheme seed
   lengths come from FIPS 204 and FIPS 205: 32 bytes for ML-DSA and 96
   bytes for SLH-DSA-SHA2-256s. If the rule must change later, use a new
   tag (for example ``V2``) and keep ``V1`` the same for old addresses.

4. Key pair and address
   * Make the key pair from that scheme seed with the FIPS 205 or FIPS 204
     key generation step. Use the result with the existing signing and
     address code. Do not change address derivation.
   * The same phrase, scheme, index, and passphrase must always give the
     same key pair and the same address.
   * A different scheme, index, or passphrase must give a different address.
   * One phrase can make several addresses by using index 0, 1, 2, and so on.
     The wallet must record the scheme and index for each address.
   * The scheme id appears on chain: ``SCHEME_TAG_ACTIVATION_HEIGHT = 0``,
     so every transaction carries the scheme id today. The index does not
     appear on chain. If the wallet file is lost, the user must still know
     the index to restore an address. Recovery must accept both the scheme
     and the index, and default to ``ml_dsa_44`` and index 0. Tell users to
     back up the phrase, the scheme names, and the index list. An optional
     scan of several indices can be added later; it is not needed for the
     first release.

Key Generation Gap
------------------

The current ``pqcrypto==0.3.4`` package has no seeded key generation call in
its Python API for either scheme. Check this first before writing wallet code.

* SLH-DSA: the bundled PQClean library exports
  ``PQCLEAN_SPHINCSSHA2256SSIMPLE_CLEAN_crypto_sign_seed_keypair``. A small
  adapter can call it with a 96-byte seed. This was tried on this Mac with a
  96-byte seed; it gave a stable key pair that ``pqcrypto`` can sign and
  verify with. Do not pass 48 bytes: the C call reads 3n bytes, so a 48-byte
  buffer left PK.seed as zero bytes on this Mac. Check the seed length
  before the call and check that the symbol exists in the Linux and macOS
  release builds. If a target hides the symbol, add a pure-Python FIPS 205
  key generation fallback.
* ML-DSA: the bundled PQClean library exports only the random
  ``crypto_sign_keypair``. It has no seeded key generation symbol. Add a
  small FIPS 204 key generation module for ML-DSA-44/65/87 that takes the
  32-byte seed and returns the standard public and secret key bytes. Signing
  and checking still use ``pqcrypto``. This is the main work item and the
  main risk. Test it against published FIPS 204 key generation vectors and
  check that ``pqcrypto`` signs and verifies with the keys it makes.

Wallet Changes
--------------

* Add a phrase source to new address creation:
  * create a new random 24-word phrase from 256 random bits when the user
    asks for a phrase-backed address;
  * import an existing phrase, then derive the key at the chosen scheme and
    index.
* Store the phrase in the existing ``mnemonic`` field, and store the scheme
  and index in the existing ``hashFunction`` and ``index`` fields. Also keep
  the secret key and public key as today, so signing stays fast.
* Encrypt the ``mnemonic`` field with the existing wallet encryption path.
  It must not appear in logs or in plain text in an encrypted wallet.
* Change ``wallet_recover`` to accept ``--seed-type mnemonic``. Add
  ``--hash_function`` and ``--index`` options. The defaults are
  ``ml_dsa_44`` and index 0. Print the recovered address and ask before
  saving, as the hexseed path does today. ``wallet_recover`` currently
  uses a visible ``click.prompt`` (``cli.py:436``). Change it to
  ``hide_input=True`` so the phrase is not shown. Reject a phrase from
  a command-line option, environment variable, or file argument.
* Let ``wallet_secret`` show the phrase when it exists. Keep the existing
  hexseed and public key output.
* Enable the existing disabled seed-import methods only for explicit
  mnemonic or hexseed input. Add the scheme and index fields to the wallet
  API request if the gRPC path is enabled. Keep old request fields working.
* Keep the wallet file version at 1. Let old wallets keep their random keys
  and keep every existing ``mnemonic`` value as it is. No address changes and no forced migration. See Compatibility With
  Previous Wallets below.

Compatibility With Previous Wallets
-----------------------------------

The new phrase feature must not break wallets and software from before this
change.

* Keep the same version 1 JSON file shape. Use only the existing address
  fields: ``address``, ``pk``, ``hexseed``, ``mnemonic``, ``height``,
  ``hashFunction``, ``signatureType``, ``index``, and the top-level
  ``addresses``, ``encrypted``, and ``version`` fields. Do not add a new
  required field and do not raise the file version.
* For a phrase-backed address, store the derived secret key in ``hexseed``
  and the public key in ``pk`` as today. A previous wallet release can then
  load that wallet file, show the address, and sign with it. The previous
  release cannot create or recover from the phrase itself. Recovery from the
  phrase needs the new release.
* Leave every existing random address item as it is. Do not convert old
  random keys to phrase keys, do not change any existing ``mnemonic``
  value, and do not change their keys, addresses, scheme, or index. A wallet can hold old random addresses
  and new phrase-backed addresses together.
* Keep the load paths for wallet file version 0 and version 1, and the
  read paths for old encrypted payloads (QSCW2 and legacy AES-CTR). The
  current code writes QSCW3 and reads QSCW3, QSCW2, and legacy AES-CTR.
  Do not change the encryption format in this work.
* Keep the hexseed recovery path and the old ``wallet_secret`` output for
  items with no phrase.
* Add a previous-generation wallet fixture with random ML-DSA and SLH-DSA
  items. Test that the new code loads the fixture, keeps every old item
  the same, adds a phrase-backed item, saves, and loads again. Before
  release, open that saved file with the previous release and sign with
  the old and new addresses.

Random Numbers
--------------

* Make a new phrase from exactly 32 bytes from ``secrets.token_bytes(32)``.
  This uses the operating system secure random source. Do not use Python
  ``random``, time, process ids, or a hash of low-entropy data for this.
* Do not pick 24 random words from the list. That can make a bad checksum
  and is not the BIP39 method. Encode the 32 random bytes with the BIP39
  rule: 256 entropy bits plus an 8-bit checksum split into 24 groups of
  11 bits. There is no modulo step and no bias.
* If the operating system random source fails, stop with an error. Never
  fall back to a weaker source.
* Seeded key generation must be fully deterministic. The only input is the
  phrase, passphrase, scheme, and index. It must not add a random value.
* The current random keys come from the PQClean code inside ``pqcrypto``.
  On macOS it calls ``arc4random_buf``. On Linux, check that the release
  build calls the operating system source (``getrandom`` or
  ``/dev/urandom``) before release. Keep that path. Do not replace it with a
  Python random generator.
* Add tests that patch ``secrets.token_bytes`` with fixed 32 bytes and
  check the exact 24-word phrase. Check that two normal calls give
  different phrases. Check that the phrase generation code does not import
  Python ``random``.

Security Rules
--------------

* A 24-word phrase is as sensitive as the secret key. Show it only when the
  user asks, warn the user to store it offline, and never write it to logs.
* A lost phrase or a forgotten passphrase cannot be recovered. Say this in
  the docs and in the prompt.
* Keep random key generation as the default. Phrase-backed keys are optional.
* A leaked phrase lets an attacker make every key at every index for every
  scheme. Warn the user before they reuse one phrase for many addresses.
* Like QRL 2.0, require an encrypted wallet for a phrase-backed address. If
  the wallet is not encrypted, ask the user to set a password and encrypt
  the wallet first. Do not write the phrase to disk in plain text. If the
  user says no, keep the phrase in memory only and do not save the address.
* Read a phrase only from a hidden prompt or protected input. Never take it
  from a command-line option, environment variable, or file argument, so it
  does not enter shell history or process lists. Never print it in an
  error, debug message, or log.
* Check the BIP39 word list and checksum before key derivation. Before save,
  encode the same entropy back to 24 words and check that it matches the
  input. A typo must fail, not make a different wallet.
* After key derivation, overwrite temporary seed bytearrays in a best-effort
  way and do not keep the phrase or seeds in long-lived key objects. Python
  can copy bytes in memory, so do not claim a hard zeroization guarantee.
* Keep the scheme id in the derivation and in the stored item. QSC already
  has scheme ids in transaction signing and its own address rules. Check
  that a key for one scheme cannot be used as a key for another, as the QRL
  2.0 descriptor binding does. Do not change QSC consensus or address rules.
* Check the generated key pair before save: the public key must match the
  secret key, and a test message must sign and verify with the current code.

Post-Quantum and AI Considerations
----------------------------------

Post-quantum:

* The phrase has 256 random bits. Known quantum search only halves that
  to about 128 bits, which is still strong. The scheme sets the real
  security level, not the phrase length. The default ML-DSA-44 is NIST
  category 2, not level 5. Tell users to pick ML-DSA-87 or
  SLH-DSA-SHA2-256s for high-value addresses.
* The BIP39 key step is PBKDF2-HMAC-SHA512 with 2048 rounds. It is fast
  and not memory-hard. A random 24-word phrase is strong against guessing,
  but a weak optional passphrase can be guessed offline. Tell users to use
  a strong, unique passphrase or none, and never treat the passphrase as a
  backup for a weak or leaked phrase.
* The BIP39 checksum is only 8 bits. It catches most typos, not all: about
  1 in 256 wrong phrases can still pass the checksum and give a different
  wallet. Always show the derived address and ask the user to compare it
  with the backup.
* The phrase alone is not a full backup. Store the phrase with the scheme,
  index, passphrase (if used), and address. Keep it offline. A digital copy
  in cloud storage can be copied now and attacked later. If a passphrase is
  stored with the phrase, it gives no extra protection.
* Keep the fixed ``V1`` tags, the 48-byte QSC wallet seed, and the scheme
  id. A new scheme or rule needs a new tag or scheme id, never a change to
  ``V1``. Scheme separation helps if one algorithm breaks, but a leaked
  phrase loses every scheme and index.
* Keep the existing PQClean signing path and check that its random source
  is the operating system source on every release platform. Do not add a
  weak fallback. Do not cache scheme seeds; derive a key only when needed.
* SLH-DSA key generation and index scans are slow. Cap any scan range and
  reject large ranges from untrusted API input.
* A local attacker or malware can read memory, swap, core dumps, clipboard,
  and screenshots. Best-effort byte zeroization is not a hard guarantee.
  Require an encrypted wallet and tell users to keep the phrase offline.

AI:

* AI tools are not a random source. They can repeat memorized text and
  cannot prove randomness. Never accept a phrase made by an AI tool.
  A valid checksum does not prove a phrase is secret. Make phrases only
  from ``secrets.token_bytes(32)``.
* AI makes phishing, fake wallet builds, fake support, and voice or video
  clones cheap. No legitimate support asks for a phrase. Tell users to
  verify release hashes and signatures from a known channel and never
  share the phrase, passphrase, wallet file, or password with any person,
  website, or AI service.
* Do not paste the phrase or part of a phrase into an AI chat, translator,
  note, code tool, or screenshot. A partial phrase lowers the search space.
  Do not copy the phrase to the clipboard. Read it only from a hidden
  prompt, and use an offline machine for backup.
* AI malware can scan files, logs, browser data, clipboard, screenshots,
  and memory. The API and daemon must never return a phrase or a scheme
  seed. Do not give AI agents or automation access to an unlocked wallet.
  Keep import, recovery, and signing behind local user confirmation.
* AI-written crypto code can look correct and be wrong. Use only official
  BIP39, FIPS 204, and FIPS 205 test vectors, check the word list hash and
  count, and get human review before release. Do not trust AI-generated
  test vectors or new crypto dependencies.
* Many addresses from one phrase are not linked by the derivation itself,
  but on-chain analysis and AI clustering can still link them by use and
  network data. Do not promise privacy from one phrase.

Work Plan
---------

1. BIP39 module
   * Add ``src/qsc/crypto/bip39.py`` and the English word list file.
   * Implement 24-word encode, decode, checksum check, and seed derivation.
   * Make new phrases with 32 bytes from ``secrets.token_bytes(32)`` only.
   * Test with official BIP39 24-word vectors, with and without a passphrase.
     Test bad word count, bad word, and bad checksum. Check that the bundled
     English word list has 2048 unique words and the expected file hash.
   * Test the random phrase source as listed in the Random Numbers section.

2. Derivation module
   * Add the two-layer rule above: 48-byte QSC wallet seed, then the
     per-scheme hash and length.
   * Test fixed inputs and outputs, and check that scheme, index, and
     passphrase change the result. Check that the index limit is enforced
     and that the rule has no path-like parsing. Check that the ML-DSA
     seed is 32 bytes and the SLH-DSA seed is 96 bytes, and reject other
     lengths.
   * Test that the same index gives the same QSC wallet seed for every
     scheme, and different scheme seeds after the second step.
   * Store fixed test vectors in the repository for each scheme and index
     so future changes cannot silently move user funds. Never change the
     ``V1`` tags or the 48-byte seed size.

3. Seeded key generation
   * Add the SLH-DSA seed adapter and test it on every release platform.
   * Add the FIPS 204 ML-DSA key generation module and vector tests.
   * Test that keys from both paths sign and verify with the current code,
     and that repeated calls give the same keys.

4. Wallet, CLI, and API
   * Add phrase-based address creation and import.
   * Update ``wallet_add``, ``wallet_recover``, and ``wallet_secret``.
   * Update the wallet daemon and gRPC service if the feature is exposed
     there.
   * Test save, load, encrypt, decrypt, recovery in a clean wallet, and
     recovery with a wrong index or scheme.
   * Test that phrase-backed keys are refused in an unencrypted wallet and
     that encrypted phrase data is never written in plain text.
   * Test that the phrase is accepted only from hidden or protected input,
     not from a command-line option or environment variable.
   * Test that generated keys sign and verify, and that the encoded phrase
     round-trips to the same entropy.
   * Test the previous-generation wallet fixture and the old wallet file
     versions as listed in the compatibility section.

5. Docs and release
   * Write the exact derivation rule, the recovery steps, and the warnings
     in the user docs. Update two stale lines in ``docs/usage.rst``:
     line 115 (``wallet-add`` says "from a seed") and line 116
     (``wallet-recover``).
   * Ship as a normal wallet release. Nodes do not need to upgrade for this
     feature. Tell users that only a QSC wallet with this rule can restore
     the phrase.

Acceptance Checks
-----------------

* A valid 24-word phrase makes the same address on two clean wallets.
* The address can sign a transaction and the node accepts it.
* Recovery gives the same address and can sign after the wallet is encrypted
  and reopened.
* Scheme, index, and passphrase changes give different addresses as defined.
* Old random wallets, old wallet files, old encrypted wallet payloads, and
  hexseed recovery still work with the same addresses.
* A saved wallet with a phrase-backed address still opens and signs in the
  previous release.
* No test or log output contains a phrase or seed unless the test checks
  it on purpose.
* A phrase-backed key cannot be saved in an unencrypted wallet.
