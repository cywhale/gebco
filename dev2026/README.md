# dev2026/ — GEBCO_2026 conversion + verification tooling

Offline tooling used to upgrade the production API from `GEBCO_2023_sub_ice_topo.zarr`
to `GEBCO_2026_sub_ice_topo.zarr`. Lives in its own `uv` project
(`dev2026/pyproject.toml` + `dev2026/uv.lock`, Python 3.13) so it never
touches the production runtime, which is the root `uv`-managed `.venv` on
Python 3.11 (`../pyproject.toml` + `../uv.lock`).

For the latest verification run with reproducible commands, see
[`TESTING.md`](./TESTING.md). For project-wide handover info aimed at AI
agents, see [`../AGENTS.md`](../AGENTS.md).

## Layout

```
dev2026/
├── pyproject.toml                 # uv project: Python 3.13, zarr<3, …
├── main.py                        # tiny entrypoint listing scripts
├── scripts/
│   ├── compare_structure.py       # diff GEBCO_2023.nc vs GEBCO_2026.nc
│   ├── convert_to_zarr.py         # one-shot NetCDF → Zarr (full grid)
│   ├── convert_incremental.py     # chunk-row incremental conversion (use this
│   │                              #   when each invocation has a wall-clock limit,
│   │                              #   e.g. inside the cowork sandbox)
│   ├── verify_zarr.py             # interactive sanity check of the Zarr
│   ├── verify_against_netcdf.py   # Zarr ↔ NetCDF byte-equal (used at 100k pts)
│   ├── verify_api_vs_netcdf.py    # gebco_app code path ↔ NetCDF byte-equal
│   ├── compare_old_new_api.py     # 2023 API vs 2026 API value diff distribution
│   └── benchmark_old_new_api.py   # 2023 API vs 2026 API per-point latency
│   ├── api_compare_v054_vs_v052.py
│   │                              # live public-endpoint A/B harness
│   ├── verify_polygon_meridian.py # polygon-MASK consistency + cross-meridian
│   │                              #   line tests (full resolution, no sample=5;
│   │                              #   polars-free, runnable in lean envs)
│   ├── verify_polyhandler_endpoint.py
│   │                              # polygon ENDPOINT regression — calls the
│   │                              #   real src.polyhandler.polyhandler() with
│   │                              #   sample=5
│   └── verify_geometry_v058.py    # geometry against an older revision (7b)
└── tests/
    └── test_zarr.py               # pytest sanity checks (skip if no Zarr yet)
```

## Expected data layout (in the repo root)

```
../data_src/
├── GEBCO_2023/
│   └── GEBCO_2023.nc                  # optional, only for schema diff
└── GEBCO_2026/
    └── GEBCO_2026_sub_ice.nc          # ← source for the conversion
../data/
├── GEBCO_2023_sub_ice_topo.zarr/      # current production Zarr (left untouched)
└── GEBCO_2026_sub_ice_topo.zarr/      # ← produced here; Blosc/lz4 clevel=5
```

## Setup

```bash
cd dev2026
uv sync --extra dev          # creates .venv with Python 3.13 + all deps
```

If Python 3.13 isn't on the machine, `uv` will fetch it (`uv python install 3.13`).

## Workflow

### 1. Optional — sanity-diff NetCDF structure

```bash
# Use whichever 2026 NetCDF you have to hand. The schema is identical between
# the two variants so cross-variant diffs are valid for structural checks.
uv run python scripts/compare_structure.py \
    ../data_src/GEBCO_2023/GEBCO_2023.nc \
    ../data_src/GEBCO_2026/GEBCO_2026_sub_ice.nc
```

Exits 0 if dims / coord names / data_var names / `elevation` dtype all match.
For 2023→2026 the schema is identical; you can skip this on minor releases.

### 2. Convert NetCDF → Zarr

Pick **one** of the two converters:

* **One-shot** (10–30 min on M1, requires unrestricted filesystem):

    ```bash
    uv run python scripts/convert_to_zarr.py \
        ../data_src/GEBCO_2026/GEBCO_2026_sub_ice.nc \
        ../data/GEBCO_2026_sub_ice_topo.zarr
    ```

* **Incremental** (split into ≤ 40 s passes; survives sandbox time limits;
  always picks up where the previous run left off):

    ```bash
    while ! uv run python scripts/convert_incremental.py \
        ../data_src/GEBCO_2026/GEBCO_2026_sub_ice.nc \
        ../data/GEBCO_2026_sub_ice_topo.zarr \
        --codec blosc --budget-seconds 38 ; do : ; done
    ```

  The `while` loop is only needed if your shell kills long-running jobs;
  otherwise the script returns 0 immediately when there's no work left.

> **Codec default.** ``convert_to_zarr.py`` defaults to ``--codec blosc``
> (matches the 2023 production Zarr → API read-speed parity). The
> ``convert_incremental.py`` default is still ``zlib`` for back-compat with
> the original 2022→2023 notebook; **always pass `--codec blosc` to it.** See
> `TESTING.md` Step 4 for the 2.66× slowdown measurement that motivated this.

Defaults match the 2023 production layout:
* chunks `{lat: 675, lon: 2700}` (smaller hits the 2 GiB-per-codec ceiling)
* `Blosc(cname="lz4", clevel=5, shuffle=1)` when `--codec blosc`
* `consolidated=True`, no Zarr group, `decode_cf=False`, zarr v2 layout

Output Zarr name: **`GEBCO_2026_sub_ice_topo.zarr`** (canonical, matches
`gebco_app.py:lifespan`). Don't shorten to `GEBCO_2026_sub_ice.zarr` — the
production API and the pytest defaults both look for the `_topo` suffix.

### 3. Verify the Zarr against the source NetCDF

```bash
# Quick interactive overview
uv run python scripts/verify_zarr.py \
    ../data/GEBCO_2026_sub_ice_topo.zarr \
    --reference ../data/GEBCO_2023_sub_ice_topo.zarr

# Strict byte-for-byte equality — 100k pts across 10 random rounds
uv run python scripts/verify_against_netcdf.py \
    ../data/GEBCO_2026_sub_ice_topo.zarr \
    ../data_src/GEBCO_2026/GEBCO_2026_sub_ice.nc \
    --rounds 10 --points-per-round 10000 --window 10 --tolerance 0

# pytest sanity checks
uv run pytest
```

`verify_against_netcdf.py` reports per-round `max|Δ|` and only prints mismatch
details when something goes wrong — safe to run with large N.

### 4. Verify the API code path against the NetCDF

```bash
uv run python scripts/verify_api_vs_netcdf.py \
    --zarr-path ../data/GEBCO_2026_sub_ice_topo.zarr \
    --nc-path   ../data_src/GEBCO_2026/GEBCO_2026_sub_ice.nc \
    --total-points 1000 --batch 200 --seed 2026
```

Exercises `src.zprofile.zprofile()` directly (the same function FastAPI calls)
and asserts every returned z matches the NetCDF cell. Single-point queries are
issued in a loop on purpose — see `AGENTS.md` gotcha #7.

### 5. Compare values 2023 vs 2026 (geophysical sanity)

Default uniform-global sampling — fine for an unbiased per-point picture:

```bash
uv run python scripts/compare_old_new_api.py \
    --total-points 1000 --seed 2026 \
    --pass-percentile 95 --pass-threshold 200
```

**Use `--strata risk`** to deliberately oversample Greenland and Antarctica
(25 % / 25 % / 50 % global) — uniform global sampling only hits ≈ 6 % ice-
sheet cells, too few to draw conclusions about BedMachine-updated regions.
The script prints a per-stratum breakdown when stratified:

```bash
uv run python scripts/compare_old_new_api.py \
    --total-points 1000 --seed 2026 --strata risk \
    --pass-percentile 95 --pass-threshold 200 --show-tail 15
```

Both modes print `|Δ|` percentiles (P50/P75/P90/P95/P99/max), counts within
several threshold bands, and the top outliers with coordinates. Pass criterion
is configurable.

### 6. Benchmark latency (2023 vs 2026)

```bash
uv run python scripts/benchmark_old_new_api.py \
    --zarr-old ../data/GEBCO_2023_sub_ice_topo.zarr \
    --zarr-new ../data/GEBCO_2026_sub_ice_topo.zarr \
    --n 400 --warmup 20 --tolerance 0.10
```

Warms up each store, then measures `--n` random queries with the OLD/NEW order
randomised per iteration. Pass criterion: NEW median latency ≤ OLD × (1+tol).

### 7. Polygon mode + cross-meridian lines (ancillary features)

Polygon mode (`jsonsrc`) and the cross-meridian polyline path are covered
by two complementary scripts:

```bash
# (a) Polygon MASK consistency at full resolution + cross-meridian lines.
#     Lean dependencies (shapely + xarray only) — runs anywhere.
uv run python scripts/verify_polygon_meridian.py \
    --pass-percentile 95 --pass-threshold 200

# (b) Polygon ENDPOINT regression with the production sample=5 default.
#     Imports the REAL src.polyhandler.polyhandler(); requires polars
#     (installed by `uv sync`).
uv run python scripts/verify_polyhandler_endpoint.py \
    --sample 5 --pass-percentile 95 --pass-threshold 200
```

(a) covers six fixed test cases (T1–T6):

* Polygon mode (`jsonsrc` GeoJSON, including FeatureCollection and a polygon
  that crosses the 180° meridian) — exercises the data flow that
  `src/polyhandler.py` implements. The script bypasses polyhandler itself
  (it imports polars; keeping the script polars-free makes it runnable in
  lean / sandboxed envs) and re-implements the data path with shapely 2.x.
  It runs at FULL grid resolution, so row counts here are ~25× larger than
  the public endpoint's at `sample=5`. The cell mask depends only on the
  grid + polygon, so this is a useful geophysical consistency test, but
  NOT an end-to-end endpoint regression.
* Cross-meridian polyline (`/gebco?lon=A,B,C&lat=...`) — calls
  `src.zprofile.zprofile()` directly, which is the exact function the
  FastAPI endpoint dispatches to. Exercises `src.xmeridian.crossBoundary`'s
  break-point insertion at 0° and 180°.

(b) is the public-endpoint regression. It calls the real polyhandler with
`poly_sample=5` — the same call `gebco_app.py:208-210` makes when a request
hits `/gebco?jsonsrc=...` — for T1 (Taiwan) and T4 (Fiji crossing 180°), so
reviewers can cross-reference mask-level and endpoint-level numbers.

For each case both scripts assert identical row count and identical cell
coordinates between 2023 and 2026 (the grid is unchanged), then report the
z-value `|Δ|` distribution and pass/fail at a configurable percentile/threshold.
See `TESTING.md` Phase C for the latest numbers — for v0.5.0, both layers
pass: mask-level T1 P95=154 m / T4 P95=196 m, endpoint-level (`sample=5`)
T1 2304 rows P95=155 m / T4 1152 rows P95=195 m.

> **polars in dev2026.** `polyhandler` requires polars; on a normal `uv sync`
> on macOS / Linux the polars wheel installs fine and (b) runs end-to-end.
> An earlier session reported a wrapper/binary mismatch inside a restricted
> sandbox; that is a sandbox-specific artefact, not a general project
> constraint. If you only have shapely available, (a) still gives you a
> meaningful consistency signal.
>
> **Shapely 2 in production code.** `src/polyhandler.py` now uses native
> Shapely 2 APIs, so polygon endpoint regression in (b) no longer depends on
> a `pygeos` shim. Keep production dependencies aligned with that design:
> `pygeos` should stay out of the runtime env.

### 7b. Geometry and compatibility against an older revision

`scripts/verify_geometry_v058.py` runs the same requests through two code
revisions on the same store: unchanged signed results, 0–360 longitudes
through the real `/gebco` endpoint, the polygon sampling lattice and
distances. Where 0–360 answers differ from the old revision, both are first
checked on their own (rows, cells, z from the store, distances); the difference
is then counted by cause, and one without a known cause fails. Speed and memory are printed but do not affect the result.
`--repo-root` selects the revision under test. The judges are tested by
`tests/test_verify_geometry_script.py`. The script uses the **root**
environment and is run from the repository root:

```bash
mkdir -p /tmp/gebco_v057 && git archive de5abd5 | tar -x -C /tmp/gebco_v057
uv run python dev2026/scripts/verify_geometry_v058.py --baseline /tmp/gebco_v057
```

### 8. Live public A/B (api.odb vs ecodata)

When you need to compare the deployed v0.5.4+ public site against the
older ecodata deployment, use:

```bash
cd ~/proj/gebco
uv run python dev2026/scripts/api_compare_v054_vs_v052.py
```

The filename is historical; the harness now acts as a **generic public
endpoint A/B smoke** between `api.odb.ntu.edu.tw` and
`ecodata.odb.ntu.edu.tw`. It keeps payloads intentionally small and
focuses on the cases that exercise H2 / H3 / H9 / W2-B / v0.5.5 line
sparse-read behaviour most directly.

## What stays out of scope (intentionally)

* `../Pipfile`, `../Pipfile.lock` and `../requirements.txt` are **archived,
  unsupported historical files** from the pre-v0.5.1 Pipenv/pip era. They are
  not maintained, synchronized or tested, and are already stale. The only
  supported production runtime is the root `uv`-managed `.venv` on Python
  3.11, built from `../pyproject.toml` + `../uv.lock`; never bootstrap a
  production env from them. The dev2026 venv exists so we can use Python
  3.13 + uv for writing without touching that runtime. See
  `../AGENTS.md` -> "Dependency workflow — uv only".
* The old `../dev/read_gebco_raw01.ipynb` is kept verbatim as the historical
  record of the 2022→2023 upgrade. New releases get a new directory (this
  one), not edits to the old one.
* `../README.md` is end-user facing and only gets touched once the release
  ships.

## Production deployment notes

The production source is **`main` after the merge**, deployed to VM37 first,
verified, then to VM34. `../AGENTS.md` -> "Current deploy reality" records what
is deployed; `TESTING.md` Phase O is a complete example.

### Deployment steps

On each VM, in the checkout `~/python/gebco`:

1. **Prepare.** `git fetch origin`; note the present commit (`git rev-parse
   HEAD`) as the rollback reference; confirm the target commit was reviewed.
2. **Dependencies.** Compare the running with the target revision:

   ```bash
   git diff HEAD <target> -- pyproject.toml uv.lock
   ```

   They are unchanged only if nothing but the version of `gebco-api` itself
   differs. **Do not run `uv sync` in the checkout yet**: it still holds the
   old `uv.lock`, and its `.venv` is the one production is running on.
3. **Try it beside production.** Export the target with `git archive` to a
   temporary directory and run it there on `127.0.0.1:18013`, with the VM's
   settings and the production Zarr store:

   | Dependencies | Environment for the trial |
   |---|---|
   | unchanged | the existing `.venv` of the checkout; do not run `uv sync` |
   | changed | a new `.venv` **inside the temporary directory**, built from the target's own `uv.lock`: "Build the environment", block A |

   Check it, then stop only this process and remove only this directory.
4. **Switch.** Touch only the PM2 application `gebco`; others run under the same
   PM2. Do not run `pm2 update` or `pm2 save`.

   * Dependencies unchanged: bring `main` to the target with `git merge
     --ff-only <target>`, then restart `gebco`.
   * Dependencies changed: plan an interruption. In this order: stop `gebco`;
     `git merge --ff-only <target>`; rebuild the `.venv` of the checkout
     ("Build the environment", block B); start `gebco`. If the build fails, do
     not start it: roll back.

   v0.5.8 changed no dependency, so the steps for changed dependencies have
   **not been exercised yet**.
5. **Verify** the commit (`git rev-parse HEAD`), the running process (cwd
   `~/python/gebco`, executable `./.venv/bin/gunicorn`) and the answers, first
   on `https://127.0.0.1:8013`, then through NGINX. Note the time at which the
   new version was confirmed.
6. **Purge old responses** if answers changed; see below. Verify again.

To roll back, check out the commit noted in step 1 and restart `gebco`. If
dependencies differ, use the order of step 4 instead: stop, check out, block B
with that commit as `TARGET`, start. Then verify, and purge again.

### Purge old GEBCO responses

NGINX keeps answers for 10 days in a directory shared with other APIs.
`../scripts/purge_gebco_cache.py` removes only those of the GEBCO endpoints
(`/gebco`, `/gebco/`, `/gebco/swagger`, `/gebco/openapi.json`, with any query)
on this VM's host, written before `--before`: the time noted in step 5, **per
VM**, always with its offset. If in doubt take a later time; a new answer that
is removed is only fetched again. Start with a dry run, the default:

```bash
cd ~/python/gebco &&
sudo -u nginx /usr/bin/python3 -I -B - \
  --target vm37 \
  --before '<time>' \
  < scripts/purge_gebco_cache.py
```

The script comes through standard input, because the user `nginx`, who owns the
cache, usually cannot read the checkout. Do not loosen permissions for this.
sudo asks for the password in the terminal; a person types it.

**Judge a run by the statistics it prints, not by the exit status alone.**
Without them, from `Target:` to `Errors:`, nothing was scanned. `Unreadable or
unrecognised` should be 0. Then remove:

```bash
cd ~/python/gebco &&
sudo -u nginx /usr/bin/python3 -I -B - \
  --target vm37 \
  --before '<time>' \
  --apply --confirm-host api.odb.ntu.edu.tw \
  < scripts/purge_gebco_cache.py
```

On VM34 use `--target vm34` and `--confirm-host ecodata.odb.ntu.edu.tw`.

If the deployed checkout does not contain the script yet, run it from a
reviewed commit without moving the checkout. In Bash:

```bash
REV='<full SHA of the reviewed commit>'

gebco_purge() (
  set -o pipefail
  cd "$HOME/python/gebco" &&
  [ -n "$REV" ] && [ "$(git rev-parse --verify "$REV^{commit}")" = "$REV" ] &&
  git cat-file -e "$REV:scripts/purge_gebco_cache.py" &&
  git show "$REV:scripts/purge_gebco_cache.py" |
    sudo -u nginx /usr/bin/python3 -I -B - "$@"
)
```

```bash
git -C "$HOME/python/gebco" fetch origin main
```

```bash
gebco_purge --target vm34 --before '<time>'
```

Only after the statistics of this dry run were checked, in the same shell:

```bash
gebco_purge --target vm34 --before '<time>' --apply --confirm-host ecodata.odb.ntu.edu.tw
```

* `git fetch` updates `origin/main` only; the deployed files do not change.
* Use the full SHA of a commit that was reviewed and contains the script, not
  `origin/main`, a branch or a short SHA: these are refused or can move. `REV`
  stays the same for the dry run and for `--apply`, so both run the same code.
* If the commit or the script is missing, the function returns a non-zero
  status before it calls sudo, and prints no statistics. A plain `git show ... | sudo ... python3 -` would not:
  Python gets an empty program, does nothing and reports success.

To verify, repeat the dry run, which should find 0 candidates, and compare the
content of a few answers through NGINX. A `HIT` alone proves nothing.

| Exit status | Meaning |
|---|---|
| 0 | the whole cache was scanned |
| 1 | a file system error: incomplete, old answers may remain |
| 2 | wrong arguments, or `--apply` on the wrong machine |
| 3 | finished, but files were kept that had changed or were not recognised |

Limits:

* It relies on `levels=1:2`, the key `$http_host$request_uri` and cache format
  version 5 (NGINX 1.11.10 and later, 64-bit). With another format it keeps
  the files and reports status 3. With another key it finds no candidates: a
  first dry run that finds nothing after a busy day is suspicious.
* Between the last check of a file and its removal NGINX may replace it. Then
  a new answer is lost and fetched again; other APIs are not affected.
* The key holds the address as the client wrote it, but NGINX normalises it
  before it chooses the API: `/gebco/../argo` is an answer of another API.
  Every path not written exactly like an endpoint, and every other port, is
  therefore kept. An old GEBCO answer under such an address (`//gebco`,
  `/%67ebco`) stays, but only requests written the same way get it.
* A new endpoint must be added to `PATHS` in the script; a test compares them
  with the routes of the API.
* With `proxy_cache_revalidate on`, NGINX renews the time of an old answer. If
  that is ever enabled, a cutoff by time is not enough.

### Build the environment

Needed only if dependencies changed. `uv sync` and
`install_polars_variant.sh` both work on the `.venv` of the **current
directory**, so there is one block for each place. Each runs in a subshell and
stops at the first error.

**A. For the trial**, in the temporary directory of step 3. Production is not
touched:

```bash
STAGE='<temporary directory with the exported target>'
(
  set -eu
  cd "${STAGE:?is empty}"
  [ "$(pwd -P)" != "$(cd "$HOME/python/gebco" && pwd -P)" ] || { echo "STAGE is the production checkout" >&2; exit 1; }
  [ -f pyproject.toml ] && [ -f uv.lock ] || { echo "no exported target in STAGE" >&2; exit 1; }
  unset UV_PROJECT_ENVIRONMENT TARGET_PYTHON
  "$HOME/.local/bin/uv" sync --frozen --python 3.11
  UV_BIN="$HOME/.local/bin/uv" ./scripts/install_polars_variant.sh auto
)
```

**B. For the switch**, in the production checkout. Only with `gebco` stopped and
the checkout already at the target:

```bash
TARGET='<full SHA of the target>'
(
  set -eu
  cd "$HOME/python/gebco"
  [ "$(git rev-parse HEAD)" = "${TARGET:?is empty}" ] || { echo "the checkout is not at TARGET" >&2; exit 1; }
  unset UV_PROJECT_ENVIRONMENT TARGET_PYTHON
  "$HOME/.local/bin/uv" sync --frozen --python 3.11
  UV_BIN="$HOME/.local/bin/uv" ./scripts/install_polars_variant.sh auto
)
```

> **Non-interactive SSH may not find `uv`.** `uv` lives in `~/.local/bin`,
> which a non-interactive `ssh host '<command>'` PATH often omits; the command
> then fails with `uv: command not found` even though it works in an
> interactive login shell. The blocks therefore call it by its absolute path
> and pass it on as `UV_BIN`.

Why the second step exists:

* `src/polyhandler.py` uses `polars` only in the polygon endpoint path.
* On older x86-64 CPUs, the normal `polars` wheel can warn about missing CPU
  features (`avx2`, `bmi1`, `bmi2`, `lzcnt`) and may be unsafe to run.
* `polars-lts-cpu` is the compatible fallback, but it cannot coexist with
  `polars` in the same venv because both provide the same `polars` module.

So the supported deployment pattern is:

1. Build the base `.venv` with `uv sync`, in the right directory (A or B).
2. Run `./scripts/install_polars_variant.sh auto` in the same directory.
3. Let that helper choose:
   * `polars==1.26.0` on modern CPUs
   * `polars-lts-cpu==1.26.0` on older CPUs

You can override the selection explicitly if needed. This also changes the
`.venv` of the current directory:

```bash
POLARS_PACKAGE=polars ./scripts/install_polars_variant.sh
POLARS_PACKAGE=polars-lts-cpu ./scripts/install_polars_variant.sh
POLARS_VERSION=1.26.0 ./scripts/install_polars_variant.sh auto
```

### Historical VM37 no-downtime staging recipe

To avoid touching the live `pm2` process (`gebco` on `127.0.0.1:8013`),
stage the upgrade in a separate checkout and run a loopback-only test port:

```bash
cd ~/python/gebco
./scripts/setup_vm37_stage.sh
```

That script will:

1. create or refresh `~/python/gebco/.stage_v051`
2. hard-reset it to `origin/gebco_2026_api`
3. run `uv sync --frozen --python 3.11`
4. install the correct Polars variant via `./scripts/install_polars_variant.sh auto`
5. verify that `data/GEBCO_2026_sub_ice_topo.zarr` exists in the staging checkout

By default it **does not** start gunicorn. To have it start the staging server
immediately on `127.0.0.1:18013`, run:

```bash
cd ~/python/gebco
START_STAGE=1 ./scripts/setup_vm37_stage.sh
```

Manual equivalent:

```bash
cd ~/python/gebco
git clone --branch gebco_2026_api --single-branch \
  https://github.com/cywhale/gebco.git .stage_v051

cd .stage_v051
uv sync --python 3.11
./scripts/install_polars_variant.sh auto

# copy or rsync the canonical Zarr into ./data first:
#   data/GEBCO_2026_sub_ice_topo.zarr

./.venv/bin/gunicorn gebco_app:app \
  -w 1 \
  -k uvicorn.workers.UvicornWorker \
  -b 127.0.0.1:18013
```

Then smoke-test locally on the VM, for example:

```bash
python - <<'PY'
import json, requests
base = "http://127.0.0.1:18013/gebco"
print(requests.get(base, params={"lon":"122.36","lat":"25.02","mode":"point"}).json())
print(requests.get(base, params={"lon":"179.5,-179.5","lat":"-17.25,-17.25","mode":"zonly"}).json()["z"][:3])
poly = {"type":"Polygon","coordinates":[[[121.5,23.0],[121.5,24.0],[122.5,24.0],[122.5,23.0],[121.5,23.0]]]}
print(len(requests.get(base, params={"jsonsrc": json.dumps(poly), "mode":"zonly"}).json()["longitude"]))
PY
```

VM37 staging was verified this way on `2026-05-26` without restarting `pm2`
or touching `127.0.0.1:8013`. This section is kept as the historical
cutover recipe; current production no longer serves from `.stage_v051`.

### Confirm which gebco pm2 is running

On VM37, the quickest check is:

```bash
"$HOME/.npm-global/lib/node_modules/pm2/bin/pm2" describe gebco | egrep 'exec cwd|script path|script args|revision|branch'
```

The non-interactive SSH shell may not include `uv` or `pm2` in `PATH`; use
the explicit paths shown here for remote commands.

For the current production runtime, expect:

* `exec cwd` under `~/python/gebco`
* `script args` containing `./.venv/bin/gunicorn`
* `branch = main`

> **Do not trust the `revision` field.** At the `2026-12-24` audit of VM34 it
> still showed `ad4179c` while `865a794` was running. Verify the revision from repo
> `HEAD` plus the process cwd/executable plus API behaviour instead. VM34 also runs PM2
> daemon `6.0.14` against CLI `5.3.0` and may print a "process list
> unsynchronized" warning; do **not** run `pm2 update` or `pm2 save` to clear
> it on a live VM. `AGENTS.md` -> "Current deploy reality" is the authority
> for deployed state.

If you instead see `.stage_v051`, `.stage_v054` (VM37) or `.stage_v055`
(VM34), you're looking at an unused historical staging checkout — none of
them is the serving cwd, and none is slated for deletion here. In either
case, seeing
`./.venv/bin/gunicorn` means `pm2` is serving the supported root-`uv`
runtime. A `/home/odbadmin/.pyenv/.../gunicorn` path is the opposite
signal — a stale legacy process left over from before v0.5.1, useful only
for *detecting* a bad deploy. It is not a supported runtime (and `pyenv`
itself, an unrelated Python interpreter manager, should be left installed).
