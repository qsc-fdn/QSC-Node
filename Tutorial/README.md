QSC tutorials
=============

Four Colab-ready notebooks that take a new user from "no node" to "earning from
stake", using the node in this repository.

| # | Notebook | What you do | Run time |
|---|----------|-------------|----------|
| 1 | `1-run-a-node.ipynb` | Generate a validator key, build a chain, run a node, read blocks/certificates/finality from the API, see the two kinds of signer, stop and restart it | ~1 min |
| 2 | `2-create-a-wallet.ipynb` | Create an ML-DSA wallet, back it up, restore it into a fresh wallet, receive and spend coins | ~1 min |
| 3 | `3-mining-without-staking.ipynb` | Mine with rewards paid to an unstaked account, watch the `pending_reward` pool grow, see it auto-stake at 1,000 QSC and become spendable | ~3 min |
| 4 | `4-stake-to-earn.ipynb` | Delegate 1,000 QSC to a validator and watch the delegation pay out | ~1 min |

## How a block gets attested

Finality is settled by votes. Two kinds of key sign the same vote message:

* a **bonded validator** votes with the weight of its stake, and that vote is
  what the two-thirds quorum is counted from;
* an **attester** is a registered key that holds less than `MIN_STAKE`, down to no
  coin at all. Its vote goes into the same certificate, carries zero weight, and
  is paid: 25% of the attester pool, that is 5% of the block reward, split over
  the attesters named in the certificate the block carries. On a fresh chain
  below block 1,460 (as in these notebooks) the pay goes to the key's
  `pending_reward` pool and at 1,000 QSC that pool auto-stakes, so the key
  becomes a bonded proposer. On the live chain from block 1,460 the pay goes to
  the key's spendable balance and never auto-stakes.

The attester tier exists for the start of a chain, when nobody holds coin and
nobody can post the bond. A key with no balance can register with
`tx_register_validator --attester` and earn from its first signed vote. It never
joins the quorum. Notebooks 3 and 4 describe the rule; `docs/attesters.rst`
gives the full one.

A registration may also claim the public IP of the node it runs on (`--ip`).
One IP backs one node, at either tier: a host that already holds an address
cannot register a second key on it. A voluntary exit frees the address. A node
behind NAT leaves the claim empty.

A free key joins on its own: no voucher, no deposit. The tier allows 1,000 such
keys and each epoch draws 64 of them. The IP rule stops one host from taking
them all on one address. On the live chain the tier needed 50 QSC of own stake
from block 1,460 to block 2,419; from block 2,420 it is free again. On mainnet,
`qsc-run-node --role attester --register` joins with one command.

`devnet.py` is the helper all four notebooks use. It writes a one-validator
chain into a directory: validator key, `genesis.yml`, finality keyring and
`config.yml`.

Why a devnet
------------

The packaged mainnet chain has exactly three registered validators
(`validator-a`, `validator-e`, `validator-f`), each bonded with 1,000 QSC, and
finality needs two of the three. Their signing keys are not in the repository,
so you cannot mine or stake on mainnet from a fresh checkout. Every tutorial
therefore runs a private chain that behaves exactly like mainnet - signed
headers, parent quorum certificates, two thirds stake finality, two-mode
rewards, bonded staking, delegation - with keys generated on the spot.

Coins on that chain have no value and cannot be moved to mainnet.

Running them
------------

**Colab.** Open the notebook (File → Open notebook → GitHub, or upload it) and
choose *Runtime → Run all*. The first cell clones the repository and installs
its dependencies, which takes a couple of minutes; the rest runs in seconds.
If the repository is private, set `QSC_REPO_URL` to a clone URL that includes
your token, or upload a checkout and start the notebook from its parent
directory.

**Locally.**

```sh
python -m pip install -r requirements.txt
python -m pip install --no-deps -e .
jupyter lab            # then open Tutorial/1-run-a-node.ipynb
```

The notebook cells are plain Python (no shell magics), so the same steps can be
pasted into a Python session started from the repository root, or replaced by
the `devnet.py` commands listed below.

Environment variables
---------------------

| Variable | Default | Purpose |
|----------|---------|---------|
| `QSC_DEVNET_DIR` | `/content/qsc-devnet` | Where the devnet data and keys live |
| `QSC_DEVNET_PORT` | `19501` | P2P port; the gRPC API uses the port 8 higher |
| `QSC_REPO_URL` | `https://github.com/jimheapps/QSC-Node.git` | Clone URL used when no checkout is present |
| `QSC_SKIP_INSTALL` | unset | `1` skips `pip install` in the setup cell |

Ports 19501/19509 are used so that an existing node on the default
19001/19009 (for example a local mainnet validator) is left alone. Change
`QSC_DEVNET_PORT` if the port is taken.

Roles on a running chain
------------------------

The notebooks build a private devnet, so `devnet.py` writes every file. On a
chain that already runs, one command names the role, writes the key,
`config.yml` and the P2P identity, then starts the node.

The mainnet commands match the QSC web site:

```sh
# follower: no key, no stake
qsc-run-node --role follower

# validator: send 1,000 QSC to the printed address between the two commands
qsc-run-node --role validator --no-start
qsc-run-node --role validator --register --force

# attester: one command, no QSC needed
qsc-run-node --role attester --register
```

The node registers the key with its own public address, syncs from the seeds
and starts. No other node needs an edit for a validator or attester, because
the seeds accept the node through its on-chain address claim. A follower adds
the printed identity to `p2p_pq_trusted_identities` on the peers.

A local devnet passes `--peer` and prints a fingerprint to add under
`p2p_pq_trusted_identities` on the peers. `docs/deployment.rst` gives the
details.

Keep the node online from block 1,200. From that height the chain removes keys
that stop working:

- a free attester that misses 90% of its drawn slots in a window;
- a validator whose bond a liveness charge burns below 1,000 QSC.

A removed key cannot come back. It needs a new key. Every node must run a binary
with this rule before block 1,200, or the chain splits. See
`docs/deployment.rst`, section "Eviction from block 1,200".

Later forks on the live chain:

- **block 1,460** - audit fixes: delegated stake counts once; fork choice reads
  the certificates in the blocks; the epoch seed and attester draw follow the
  parent branch; a free attester needs 50 QSC of its own stake; a liveness
  penalty pays a named reporter; a slash costs two signature checks;
- **block 2,420** - the 50 QSC attester stake rule ends, so a user with no QSC
  can join and be drawn again.

`docs/consensus-spec.rst` lists every activation height.

Command-line equivalents
-----------------------

Each notebook step is also a `devnet.py` subcommand, so the same flow can be
scripted:

```sh
python Tutorial/devnet.py init     --dir /content/qsc-devnet --block-interval 2
python Tutorial/devnet.py run      --dir /content/qsc-devnet --mining
python Tutorial/devnet.py status   --dir /content/qsc-devnet
python Tutorial/devnet.py addr     --dir /content/qsc-devnet --address <hex>
python Tutorial/devnet.py keygen   --out /content/qsc-devnet/staker.json
python Tutorial/devnet.py send     --dir /content/qsc-devnet --key <key> --to <addr> --amount 100
python Tutorial/devnet.py delegate --dir /content/qsc-devnet --key <key> --amount 1000
python Tutorial/devnet.py undelegate     --dir /content/qsc-devnet --key <key> --amount 1000
python Tutorial/devnet.py withdraw-stake --dir /content/qsc-devnet --key <key> --amount 1000
python Tutorial/devnet.py wallet-send --dir /content/qsc-devnet --wallet-dir <dir> --to <addr> --amount 25
```

`devnet.py` loads the devnet genesis before signing, which is why it is used for
transactions: `qsc-cli tx_transfer` derives the signing chain ID from the
packaged mainnet genesis and the node rejects such a signature on another chain.
`qsc-cli wallet_gen`, `wallet_ls`, `wallet_secret` and `wallet_recover` are used
as-is; they do not depend on a chain.

Troubleshooting
---------------

* `failed to connect to all addresses` — the node is not running yet; the
  notebooks wait for a height before querying the API.
* Port already in use — set `QSC_DEVNET_PORT` to a free port and rerun from the
  first cell; the devnet is recreated with that port.
* Node will not start — read `<devnet dir>/node.log`. A `pos_proposer_id` that
  does not match the registry, a missing finality key or a mismatched genesis
  state root all stop startup with a specific message.
* Reruns reuse an existing devnet (same chain, same validator key); the wallet
  steps recreate their own wallet, so a second run behaves like the first.
* Start over — delete the devnet directory; nothing outside it is touched.

Verifying the notebooks
-----------------------

Each notebook runs end to end in CI on every push, so a change that breaks a
step fails on the revision that broke it rather than in a reader's Colab
session. Locally (about four minutes, one devnet per notebook on its own port):

::

    PYTHONPATH=src pytest tests/tutorials -q -o addopts=""

`tests/tutorials/notebook_runner.py` executes one notebook's code cells in a
separate process; the cells assert the numbers they print, so the run also
checks the stake, delegation and unbonding behaviour the tutorials describe.

Going further
-------------

* `docs/deployment.rst`, `docs/pos-production.rst` — running a real node, the
  three-validator production topology, API exposure and the signed manifest.
* `docs/staking.rst`, `docs/governance.rst` — bonds, unbonding, slashing,
  delegation and policy changes.
* `docs/scheme-adoption.rst` — how a new signature scheme is added.
