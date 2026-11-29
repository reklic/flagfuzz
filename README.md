# FlagFuzz

**Find the feature-flag combinations that break your app, on a live self-hosted Flagsmith.**

Every flag is tested on and off. Almost nobody tests them *together*. Ten flags have
1,024 possible states, and the bug is usually hiding in one specific pair: the new cart
works, express checkout works, and turning both on takes payments down.

FlagFuzz reads your flags from Flagsmith, flips them in an isolated environment, runs
your test suite on every combination, and shows a heat matrix that names the exact pair
that breaks.

**[Watch the 2-minute demo video](https://youtu.be/Ext-1V4hvzs)**

![FlagFuzz dashboard](docs/dashboard.png)

Built for Track 03, *Build on Open Source Flagsmith*, of the Toggle Wars hackathon.

## Quick start

You need Docker. Nothing else.

```bash
git clone https://github.com/reklic/flagfuzz.git
cd flagfuzz
docker compose up -d --build
```

The first start downloads Flagsmith and takes a few minutes. Then open:

| URL | What |
| --- | --- |
| http://localhost:8088 | FlagFuzz dashboard |
| http://localhost:5001 | Demo shop, the app under test |
| http://localhost:8000 | Self-hosted Flagsmith |

Press **Run fuzz**. In under a minute FlagFuzz runs 16 test passes against the demo shop
and reports two flag interactions that were planted in it.

To watch the flags flip in Flagsmith while it runs, log in to http://localhost:8000 with
the demo account `admin@example.com` / `fuzz-the-flags-2026` and open the **FlagFuzz**
environment. This account is created automatically on your local instance and is meant
for the local demo only.

## What it finds

![Findings](docs/findings.png)

The demo shop has five flags. Each one passes the whole test suite when flipped alone.
Two pairs do not:

| Pair | What goes wrong |
| --- | --- |
| `new_cart` + `express_checkout` | The new cart returns totals as `total_cents`. Express checkout was written against the old cart and reads `total`. Together: HTTP 500 on every payment. |
| `promo_codes` + `free_shipping` | Free shipping is checked against the price before the discount. Together: a customer who pays $45.90 gets the free shipping meant for orders of $50 or more. |

Neither bug is visible when you test one flag at a time, which is how flags are normally
rolled out.

## How it works

For N flags, with everything else held at the baseline, FlagFuzz runs:

1. **1 baseline run**: every flag as it is in your baseline environment (for example Production).
2. **N single-flip runs**: one flag flipped.
3. **N x (N - 1) / 2 pair-flip runs**: two flags flipped together.

Together these cover all four on/off states of every pair of flags. A test that fails in
a pair run, but not in the baseline and not when either flag is flipped alone, is an
**interaction failure**. That is the number in each cell of the matrix. The diagonal shows
flags that break on their own.

Five flags take 16 runs. Ten flags take 56.

## How Flagsmith is used

Flagsmith is the system under test and the control plane. FlagFuzz does nothing without it.

- **Self-hosted Flagsmith** runs from the official Docker Compose file, unchanged, in the
  same `docker-compose.yml`.
- **Admin API**: FlagFuzz lists the project's features, reads feature states of the
  baseline environment, creates an isolated environment, and flips feature states in it
  for every combination.
- **Environments as a safety boundary**: flags are only ever written in a dedicated
  `FlagFuzz` environment. The baseline environment is read, never changed. After a run,
  the fuzz environment is restored to the baseline.
- **SDK API**: before each test run FlagFuzz waits until the SDK endpoint actually serves
  the new states, so tests never race a flag change.
- **Flagsmith Python SDK**: the demo shop evaluates its flags through the official SDK on
  every request, pointed at the self-hosted instance.

There is no flag list to maintain by hand. Add a flag in Flagsmith and it is in the next run.

## Use it on your own project

1. Copy `.env.example` to `.env` and set your Flagsmith login or API token, your project
   name, and the baseline environment. Set `FLAGFUZZ_DEMO=0`.
2. Point a test instance of your app at the `FlagFuzz` environment. Its environment key
   is shown in Flagsmith, and passed to your tests as `FLAGSMITH_ENVIRONMENT_KEY`.
3. Set `FLAGFUZZ_TEST_CMD` to your test command. `{junit}` is replaced with a path where
   FlagFuzz expects a JUnit XML report, which most test runners can write. Without a
   report, the exit code is used as a single pass or fail.

Your tests must be valid in every flag state. The practical way is to assert invariants
("checkout charges exactly the cart total") rather than one hard-coded variant. The
current states are also passed to the tests as JSON in `FLAGFUZZ_FLAGS`. See
[`demo-shop/tests/test_shop.py`](demo-shop/tests/test_shop.py) for the pattern.

### Command line and CI

The same engine runs without the dashboard and exits non-zero when a flag or a pair
breaks the tests:

```bash
docker compose exec flagfuzz python -m flagfuzz run --output /tmp/report.json
```

```
  [ok  ] express_checkout + free_shipping         0 failed  (0.36s)
  [FAIL] express_checkout + new_cart              4 failed  (0.35s)

- Breaks when express_checkout = on, new_cart = on
    test_shop::test_checkout_charges_cart_total
```

Outside Docker: `pip install -r flagfuzz/requirements.txt`, then from the `flagfuzz`
directory run `python -m flagfuzz run --test-cmd "pytest --junitxml={junit}"` with
`FLAGSMITH_URL` and credentials in the environment.

### Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `FLAGSMITH_URL` | `http://flagsmith:8000` | Your Flagsmith instance |
| `FLAGSMITH_EMAIL`, `FLAGSMITH_PASSWORD` | demo account | Login used for the Admin API |
| `FLAGSMITH_API_TOKEN` | | Alternative to email and password |
| `FLAGSMITH_PROJECT` | `FlagFuzz Demo` | Project name or id |
| `FLAGFUZZ_BASELINE_ENV` | `Production` | Environment whose states are the baseline |
| `FLAGFUZZ_ENV` | `FlagFuzz` | Isolated environment to flip flags in, created if missing |
| `FLAGFUZZ_TEST_CMD` | demo tests | Command run for every combination |
| `FLAGFUZZ_ONLY_FLAGS`, `FLAGFUZZ_SKIP_FLAGS` | | Comma-separated flag names to include or leave out |
| `FLAGFUZZ_MAX_FLAGS` | `12` | Safety limit on the number of flags in one run |
| `FLAGFUZZ_DEMO` | `1` | Create the demo account, project and flags |

## Limitations

- Only the on/off state of a flag is fuzzed. Flag values, multivariate variants, segment
  overrides and identity overrides are left as they are.
- Pairs are tested with all other flags at the baseline. A bug that needs three flags in
  a specific state, or a pair plus a non-baseline third flag, is not found.
- The number of runs grows with the square of the number of flags. Use
  `FLAGFUZZ_ONLY_FLAGS` on large projects.
- Environments with v2 feature versioning are not supported yet.
- FlagFuzz is only as good as the tests it runs. No tests around a feature means no
  signal about it.

## Prior art

Pairwise testing of flags is an established idea, and tools like Microsoft PICT generate
the combinations. What existed around it was guidance and in-memory test harnesses that
need a hand-written flag list. FlagFuzz is a ready-to-run tool that takes the flags from
a live Flagsmith, exercises the real instance, and isolates the culprit pair.

## Project layout

```
docker-compose.yml   Flagsmith (official file) + FlagFuzz + demo shop
flagfuzz/            The tool: Admin API client, engine, dashboard, CLI
demo-shop/           Demo app using the Flagsmith Python SDK, and its tests
```

## License

MIT
