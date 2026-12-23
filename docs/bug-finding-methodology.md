# Bug-finding and bug-fixing methodology

This is the working method to use in the next session. Follow the steps in order.

## Rule 0: separate hypotheses from proven bugs

- Reading code gives a **hypothesis**. Do not call it a bug until a test fails.
- When the user says "the tests pass, there is no such issue", stop and re-check. Do not defend an unproven claim.
- Keep two lists in the answer: **confirmed** and **hypothesis / not reproduced**.
- Report only what you saw. Do not say a test passed if you did not read the result.

## Step 1: state each hypothesis clearly

For each suspected issue, write:
- the exact file and function,
- the input or timing that triggers it,
- the wrong result,
- the correct result.

Example from this session:
> `P2PFactory.compare_and_sync` gets headers that start at the local tip height. For a fork below the tip, the loop cannot find the common ancestor. The rollback target becomes local block H-2 instead of the fork point.

## Step 2: reproduce before fixing

Do not change product code until a test fails.

1. Prefer a **devnet-style test with real chain objects**, not only mocks:
   - two real `ChainManager` + `State` instances in two temp `set_qsc_dir('no_data')` folders,
   - the same real `GenesisBlock`,
   - real blocks from `Block.create` + `add_block(..., check_admission=False)`,
   - real `NodeHeaderHash` built by `chain_b.get_headerhashes(...)`,
   - call the real function (for example `P2PFactory.compare_and_sync`).
2. Also follow the **whole call path**, including callers. A handler can be correct while the caller passes the wrong input (the header start height bug was in the caller's value, found only by tracing the path).
3. Run the new test and save the failure output. If it passes, the hypothesis is not reproduced. Say so and move on.
4. Do not weaken assertions to make a test pass. Do not delete a failing test.

Useful command shape:
```sh
.venv/Scripts/python.exe -m pytest <test_file> -q --no-cov -p no:cacheprovider
```

## Step 3: fix the root cause

- Change the smallest place that removes the wrong behavior.
- Do not change consensus rules unless the user asks. Before adding an activation height, ask whether the change is consensus.
- If old tests assert the old behavior, update them on purpose and explain why.
- Watch for existing uncommitted work. Do not overwrite or reset it.
- Keep commit/push for explicit user request only.

## Step 4: test again

1. Rerun the reproduction test. It must pass now.
2. Rerun the related suites (for sync: `tests/core/p2p`, `test_qscnode.py`, `test_ForkRollback.py`, `test_AuditPass12.py`).
3. Run the full suite at milestones or when asked for a full test.
4. Run the changed tests on Linux with the Docker recipe if the code is cross-platform:
   - build `python:3.11-slim` with `build-essential pkg-config libleveldb-dev libssl-dev`,
   - install `requirements.txt`, `pytest`, `hypothesis`,
   - copy the repo with `tar --exclude=./.venv --exclude=./.git --exclude='__pycache__' --exclude=.pytest_cache`,
   - run `PYTHONPATH=/work/src python -m pytest -o addopts="" ... -p no:cacheprovider`,
   - remove the temporary image and logs.
5. Read the final summary line before reporting counts. If you deleted the log, say you only know the exit code.

## Step 5: close the loop

- Report confirmed fixes, tests run, and exact results.
- Report hypotheses that were not reproduced and why (for example: "the MR handler rejects the block before this code path").
- State clearly what was not tested.
- Leave a regression test in the repository for each confirmed bug.

## Lessons from this session

- Bug 1: `ChainManager.revert_state_changes` left a new account leaf after rollback. Test with a real reorg to a block where the account did not exist.
- Bug 2: `Miner.create_block` crashed at height 1 because `get_block_size_limit` returned `None`. Test mining with a real chain at height 1 and a pending tx.
- Bug 3: deep-fork sync requested headers from the local tip, so it could not find the fork point. Test the caller-to-handler path with two real chains.
- Attesters must stay free: no balance, no stake, no bond.
- Do not add an activation height when the user says the change is not consensus.
- Registry pruning must keep `key_id` unique, must not mutate on a rejected add, and must restore exact bytes on revert.
- A devnet-style test with real objects is fast and strong. Prefer it over mocks for sync and state bugs.
