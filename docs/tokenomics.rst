.. _tokenomics:

Tokenomics
==========

QSC has a fixed **100,000,000 QRL** maximum supply (1 QRL = 10⁹ shor).

.. list-table::
   :header-rows: 1

   * - Bucket
     - Amount
     - Source
     - Notes
   * - Founders / investors
     - **30,000,000 QRL**
     - Genesis premine
     - 10 addresses, 3,000,000 QRL each; vesting/lockups advised
   * - Foundation / treasury
     - **10,000,000 QRL**
     - Genesis premine
     - Held by the treasury key; multisig advised
   * - Miners
     - **60,000,000 QRL**
     - Emission over 200 years
     - Block rewards (+ transaction fees)
   * - **Total**
     - **100,000,000 QRL**
     - | 

Genesis allocation
------------------

* The genesis coinbase pays **40,000,000 QRL** to the treasury address.
* The treasury immediately transfers **30,000,000 QRL** to the 10 founder
  addresses (3,000,000 each) and keeps **10,000,000 QRL**.
* The 32-byte zero account (``genesisBalance``) holds the **100,000,000 QRL**
  maximum-supply account before the genesis coinbase. After the genesis
  coinbase it holds the **60,000,000 QRL emission reserve**, which normal
  coinbases draw down block by block.
* Total spendable at genesis: **40,000,000 QRL**; tracked supply:
  **40,000,000 QRL**.

Emission schedule
-----------------

* Emission pool: **60,000,000 QRL**, exponential decay over **200 years**
  (60 s blocks, ~105,189,120 blocks).
* Block rewards go **entirely to miners** (plus fees). There is no foundation
  share of emission in this fork; the 0.4 reduction used by older QRL code has
  been removed.
* The last block leaves under 1 QRL of the pool unemitted.

.. list-table::
   :header-rows: 1

   * - Time
     - Block reward
     - Remaining emission
   * - block 1
     - 10.2158 QRL
     - ~60.0M QRL
   * - year 1
     - ~9.34 QRL
     - ~54.86M QRL
   * - year 5
     - ~6.53 QRL
     - ~38.34M QRL
   * - year 10
     - ~4.17 QRL
     - ~24.50M QRL
   * - year 20
     - ~1.70 QRL
     - ~10.01M QRL
   * - year 50
     - ~0.116 QRL
     - ~0.68M QRL
   * - year 100
     - ~0.0013 QRL
     - ~7,746 QRL
   * - year 200
     - ~0
     - ~1 QRL

The node enforces ``total_coin_supply <= max_coin_supply`` on every block, and
verifies the genesis invariants at startup (tracked supply 40M and the
maximum-supply account 60M after the genesis coinbase).

Fees and tokens
---------------

* The minimum transaction fee is 0; fees are paid to the miner through the
  coinbase (they redistribute existing coins and do not change the supply).
* QSC also supports user-created tokens (``TokenTransaction``). Token supplies
  are separate from QRL and do not affect QRL's 100M cap.

Key custody and regeneration
----------------------------

``tools/create_genesis.py`` writes the secret keys to
``~/.qsc/genesis_keys.json`` (mode ``0600``):

* ``treasury`` - controls the 10M treasury and signed the founders' transfer.
* ``founders`` - the 10 premine keys (3M each) and their amounts.
* ``allocation`` - the human-readable supply split.

Back this file up: without the treasury key the 10M treasury is unspendable,
and without the founder keys the 30M premine is unspendable. Regenerating the
genesis changes the genesis hash and therefore the chain identity.

Using external founder/treasury keys
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For mainnet, founders/investors should generate their own keys and provide only
an address (or public key); the genesis tool never needs their secret keys.
The treasury key must be supplied as a full stateless PQ key file because it
signs the 30M transfer.

.. code-block:: console

    # founders.txt - one address per line, optional amount in QRL
    Q...
    pk:<hex> 3000000
    ...

    # or founders.json
    {"founders": [{"pk": "<hex>"}, {"address": "Q...", "amount": 3000000}]}

    qsc-config keygen --algorithm slh_dsa_sha2_256s --key-id treasury \
        --out treasury.json
    PYTHONPATH=src python tools/create_genesis.py \
        --founders-file founders.txt --treasury-key treasury.json --force

* Default: **10 founders**, 30M split equally (3M each). ``--founders-count``
  changes the expected count; the 30M is still split equally.
* Amounts are in **QRL**. If an amount is given for one entry, give one for
  every entry and make them total 30M.
* A 128-hex value is treated as an address; use ``pk:<hex>`` or
  ``{"pk": "<hex>"}`` for a 64-byte SLH-DSA public key.
* Imported keys are recorded as ``imported`` and their secret keys are **not**
  copied into the output file.
* On mainnet the treasury scheme must be ``slh_dsa_sha2_256s``; testnet accepts
  its daily scheme (``ml_dsa_44``).

The genesis transfer is signed by one treasury key. If the foundation wants a
multisig treasury, move the 10M treasury into the multisig immediately after
genesis (that movement is an ordinary on-chain transaction).

Testnet uses the same 40M/60M split (treasury-only genesis, no founder
transfer) with the daily ML-DSA-44 scheme; mainnet uses the critical
SLH-DSA-SHA2-256s tier.

.. warning::

   Changing the genesis allocation or the emission curve is a new chain /
   hard fork. It cannot be applied by a remote configuration update.
