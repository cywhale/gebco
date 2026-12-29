# TESTING.md — GEBCO_2026 upgrade verification log

Reproducible record of the verification that gated `gebco_2026_api` → `main`.
All commands assume `cwd = repo root` (`~/proj/gebco/`) and the dev2026 venv
synced (`cd dev2026 && uv sync --extra dev`).

| Test environment        | Value                                                       |
|-------------------------|-------------------------------------------------------------|
| Run date (UTC)          | 2026-05-22 → 2026-05-23                                     |
| Branch                  | `gebco_2026_api`                                            |
| Runner                  | cowork desktop sandbox (Linux aarch64, 4 vCPU, 3.8 GB RAM)  |
| Python (verification)   | 3.13.12 via `dev2026/.venv`                                 |
| Canonical pkg versions  | `zarr==2.18.7`, `numcodecs==0.15.1`, `xarray==2026.4.0`, `netCDF4==1.7.4`, `h5netcdf==1.8.1`, `dask==2026.3.0` — what `uv sync --extra dev` resolves from `pyproject.toml` (see `dev2026/uv.lock`). Production runtime reads with `zarr==2.18.6` / `numcodecs==0.15.1` (`../pyproject.toml` + `../uv.lock`), which is on-disk compatible. |
| Sandbox deviation       | The actual conversion run in this report was executed with `zarr==3.2.1` / `numcodecs==0.16.5` installed via `uv pip install --no-deps`, because Python 3.13 on this aarch64 sandbox can't build the `asciitree==0.3.3` sdist (uv's build isolation hits `RecursionError` inside `shutil.rmtree`). The script forces `zarr_format=2` regardless, so the produced store is bit-compatible with the canonical 2.18.x runtime — but if you reproduce on a clean Mac with `uv sync --extra dev`, expect the canonical versions and identical results. |
| Source NetCDF           | `data_src/GEBCO_2026/GEBCO_2026_sub_ice.nc` (7.5 GB, DOI 10.5285/4f68d5c7-…) |
| Produced Zarr           | `data/GEBCO_2026_sub_ice_topo.zarr` (Blosc/lz4 clevel=5 shuffle=1, 3.5 GB, 2048 chunks 675×2700) |

Wall-clock for the full suite below: **≈ 8 min on the sandbox** (most of that
is the conversion itself; verification is < 1 min).

---

## Phase A — Data layer (Zarr correctness)

### A1. Convert NetCDF → Zarr (Blosc/lz4)

```bash
cd dev2026
while ! uv run python scripts/convert_incremental.py \
    ../data_src/GEBCO_2026/GEBCO_2026_sub_ice.nc \
    ../data/GEBCO_2026_sub_ice_topo.zarr \
    --codec blosc --budget-seconds 38 ; do : ; done
```

**Result (2026-05-22 09:45–09:48):** 64 chunk-rows × 32 chunks each = 2048
chunks, 3.5 GB total. Final `.zarray.compressor`:

```json
{ "id": "blosc", "cname": "lz4", "clevel": 5, "shuffle": 1, "blocksize": 0 }
```

Identical to the 2023 production Zarr's compressor and chunk layout.

### A2. Strict byte-equality vs source NetCDF — 100 000 points

```bash
# 4 batches × different master seeds. Token-light output (1 line per round).
for seed in 2026 2027 2028 2029; do
  uv run python scripts/verify_against_netcdf.py \
      ../data/GEBCO_2026_sub_ice_topo.zarr \
      ../data_src/GEBCO_2026/GEBCO_2026_sub_ice.nc \
      --rounds 3 --points-per-round 10000 --window 10 --tolerance 0 \
      --seed $seed
done
# (final batch uses --rounds 1 to total 10 rounds = 100 000 points)
```

**Result (2026-05-22 09:54–09:57):**

| Metric                 | Value                                  |
|------------------------|----------------------------------------|
| Total points compared  | 100 000 (10 rounds × 10 000)           |
| Mismatches             | **0**                                  |
| Overall `max\|Δ\|`     | **0** (exact byte equality)            |
| Sampling window        | W=10 (100 tiles of 10×10 per round)    |

Sample line per passing round:

```
[ 1/3] seed=1829338324 K=10000 OK  max|Δ|=0  read_t(zarr/nc)=5.94/6.58s
```

→ Zarr is bit-for-bit identical to the source NetCDF.

---

## Phase B — API layer (Step 1–4 of the user spec)

### B1. (Step 1) API code change

`gebco_app.py` edits on branch `gebco_2026_api`:

* `lifespan` opens **`_APP_ROOT / "data" / "GEBCO_2026_sub_ice_topo.zarr"`**
  where `_APP_ROOT = Path(__file__).resolve().parent`. Anchoring to the script
  location (not cwd) lets `dev2026/.../verify_api_vs_netcdf.py --with-fastapi`
  start the app from inside `dev2026/` without `FileNotFoundError`. Production
  launchers (gunicorn / pm2 from the repo root) keep working unchanged.
* OpenAPI description references DOI `10.5285/4f68d5c7-…`
* Endpoint summary `"Get GEBCO(2023) bathymetry"` → `"Get GEBCO(2026) bathymetry"`

No behavioural changes elsewhere.

### B2. (Step 2) Direct-call API ↔ NetCDF byte-equal — 1 000 points

```bash
dev2026/.venv/bin/python -u dev2026/scripts/verify_api_vs_netcdf.py \
    --total-points 1000 --batch 200 --seed 2026
```

**Result (2026-05-23 02:37):**

```
TOTAL  points=1,000  bad=0  wall=14.9s
✓ API ↔ NetCDF: every sampled point matches exactly
```

The script calls `src.zprofile.zprofile()` directly (same code FastAPI invokes)
because the sandbox can't fit the production `multiprocessing.Pool(4)` in
3.8 GB RAM. An optional `--with-fastapi` smoke-checks one request via
`fastapi.testclient.TestClient` to confirm the HTTP layer works end-to-end.

### B3. (Step 3) Old vs New API value distribution

Two passes — first with uniform global sampling for an unbiased per-point
distribution, then with `--strata risk` to explicitly stress-test the high-
risk regions (Greenland, Antarctica) that uniform global sampling barely
touches.

#### B3.a — uniform global sampling, 1 000 points

```bash
uv run python scripts/compare_old_new_api.py \
    --total-points 1000 --seed 2026 \
    --strata global \
    --pass-percentile 95 --pass-threshold 200
```

**Result (2026-05-23 02:46, Blosc Zarr):**

| Band                        | Count        | Cumulative %  |
|-----------------------------|--------------|---------------|
| Exact match (`\|Δ\|`==0)    | 275          |  27.5 %       |
| `\|Δ\|` ≤   10 m            | 648          |  64.8 %       |
| `\|Δ\|` ≤   50 m            | 867          |  86.7 %       |
| `\|Δ\|` ≤  100 m            | 948          |  94.8 %       |
| `\|Δ\|` ≤  200 m            | 989          |  98.9 %       |
| `\|Δ\|` ≤  500 m            | 1000         | 100.0 %       |

```
Percentiles: P50=4 m  P75=22 m  P90=63 m  P95=102 m  P99=218 m  P100=339 m
Mean |Δ|=21.1 m   median=4 m   signed mean=-1.4 m (essentially unbiased)
```

**Verdict: ✓ PASS (P95 = 102 m, threshold 200 m).**

Top-10 outliers (this pass) are all deep-ocean abyssal points (−3000 to
−5500 m), explainable by GEBCO_2026's switch to SRTM15+ v2.8 (SWOT-derived
gravity + ML bathymetry). **Important caveat:** uniform global sampling puts
≈ 0.4 % of points on Greenland and ≈ 5.5 % on Antarctica — too few to draw any
conclusion about ice-sheet behaviour. That's what B3.b covers.

#### B3.b — stratified risk sampling (Greenland 25 % / Antarctica 25 % / global 50 %)

```bash
uv run python scripts/compare_old_new_api.py \
    --total-points 1000 --seed 2026 \
    --strata risk \
    --pass-percentile 95 --pass-threshold 200 --show-tail 15
```

**Result (2026-05-24 14:47, Blosc Zarr):**

Aggregate across all 1 000 stratified points:

| Band                        | Count        | Cumulative %  |
|-----------------------------|--------------|---------------|
| Exact match (`\|Δ\|`==0)    | 186          |  18.6 %       |
| `\|Δ\|` ≤   10 m            | 682          |  68.2 %       |
| `\|Δ\|` ≤   50 m            | 916          |  91.6 %       |
| `\|Δ\|` ≤  100 m            | 963          |  96.3 %       |
| `\|Δ\|` ≤  200 m            | 989          |  98.9 %       |
| `\|Δ\|` ≤  500 m            | 1000         | 100.0 %       |

```
Percentiles: P50=4 m  P75=15 m  P90=44 m  P95=76 m  P99=203 m  P100=363 m
Mean |Δ|=16.9 m   median=4 m   signed mean=+1.2 m (essentially unbiased)
```

Per-stratum breakdown (lower `exact` count for ice strata is expected — more
of those cells have been touched by BedMachine v6 / Antarctica v3):

| Stratum     | n   | mean | median | P95 | P99 | max | exact |
|-------------|-----|------|--------|-----|-----|-----|-------|
| antarctica  | 250 | 11.4 |   3    |  47 | 105 | 316 | 38/250 (15.2 %) |
| global      | 500 | 18.0 |   3    |  85 | 211 | 363 | 130/500 (26.0 %) |
| greenland   | 250 | 20.3 |   6    |  96 | 175 | 225 | 18/250 (7.2 %) |

Top ice-sheet outliers actually observed in this stratified pass:

```
[antarctica] lat=-64.22  lon= -77.52  old= -3699  new= -4015  Δ= -316 m
[antarctica] lat=-72.62  lon=+168.96  old= +1345  new= +1574  Δ= +229 m
[ greenland] lat=+80.90  lon= -63.84  old= +1085  new=  +860  Δ= -225 m
[ greenland] lat=+68.48  lon= -34.59  old= +1308  new= +1530  Δ= +222 m
[ greenland] lat=+77.18  lon= -70.07  old=  +859  new=  +679  Δ= -180 m
```

**Verdict: ✓ PASS (P95 = 76 m, threshold 200 m).**

The ice sheets *do* shift by up to ±225 m in Greenland and ±316 m in
Antarctica at individual cells — that's BedMachine v6/v3 doing its job and is
expected. What we tested for and verified is that *the aggregate distribution
stays well within the 200 m P95 envelope*, even when ice sheets are
deliberately over-represented (½ of all samples). The 2026 grid is safe to
serve from the production API at point-query precision.

### B4. (Step 4) Old vs New API latency

```bash
uv run python scripts/benchmark_old_new_api.py \
    --n 400 --warmup 20 --seed 42 --tolerance 0.10
```

**Result (2026-05-24 15:24, Blosc Zarr as canonical):**

| Store                | mean    | median  | P95     | P99     | max     |
|----------------------|---------|---------|---------|---------|---------|
| OLD (2023)           | 4.65 ms | 4.52 ms | 5.25 ms | 6.89 ms | 27.37 ms |
| NEW (2026, Blosc)    | 4.62 ms | 4.53 ms | 5.23 ms | 6.58 ms |  7.66 ms |

```
NEW / OLD ratio:  mean = 0.99×   median = 1.00×
✓ PASS  (well within 10% tolerance; new is essentially indistinguishable from old at the median)
```

**Path you must read carefully — the "canonical" artifact swap.**

The first GEBCO_2026 Zarr produced in this branch used `numcodecs.Zlib(level=1)`
(default of `convert_incremental.py`). On disk it lived at
`data/GEBCO_2026_sub_ice_topo.zarr`. Benchmark showed 13.4 ms median = **2.66×
slower than 2023** — FAIL.

The second pass produced a Blosc-encoded store at
`data/GEBCO_2026_sub_ice_topo_blosc.zarr` (3.5 GB, identical chunking to 2023).
A first attempt at Step 4 looked passing because the benchmark was given the
`_blosc.zarr` path explicitly via `--zarr-new`, but `gebco_app.py` was still
opening the Zlib store under the canonical name → real production would have
been slow.

The final fix swaps the on-disk names so the canonical path is now Blosc:

```bash
# Done once in the sandbox; user repeats on Mac if not already in this state.
mv data/GEBCO_2026_sub_ice_topo.zarr        data/GEBCO_2026_sub_ice_topo.zlib_quarantine.zarr
mv data/GEBCO_2026_sub_ice_topo_blosc.zarr  data/GEBCO_2026_sub_ice_topo.zarr
# Optional cleanup once you're confident:
rm -rf data/GEBCO_2026_sub_ice_topo.zlib_quarantine.zarr
```

The lesson is codified in `AGENTS.md` gotcha #1 and the default of
`convert_incremental.py --codec` (zlib for back-compat with the 2023 notebook,
but **always pass `blosc` for production**). `convert_to_zarr.py` already
defaults to blosc.

---

## Phase C — Ancillary API features (polygon mode + cross-meridian lines)

The /gebco endpoint has two non-trivial features beyond simple point/line
queries: polygon-mode via the `jsonsrc` GeoJSON parameter
(`src/polyhandler.py`), and automatic break-point insertion for polylines
crossing the 0° or 180° meridian (`src/xmeridian.py`). Both are exercised
against the 2026 Zarr and compared to the 2023 baseline.

### C1. Test layout

```bash
uv run python scripts/verify_polygon_meridian.py
# optional thresholds:
uv run python scripts/verify_polygon_meridian.py \
    --pass-percentile 95 --pass-threshold 200
```

Six cases (T1–T6). For each: same query against OLD and NEW Zarr, then assert
identical row count + identical cell coordinates (grid is unchanged) and
report the z-value diff distribution with a configurable pass band.

* T1 — Polygon, 1°×1° box NE of Taiwan
* T2 — Polygon, 2°×1° box over Greenland coast (BedMachine v6 region)
* T3 — FeatureCollection of two non-overlapping polygons in one request
* T4 — Polygon crossing the 180° meridian (Fiji, 1°×0.5°)
* T5 — Line crossing the 0° meridian (Gulf of Guinea, 4 endpoints)
* T6 — Line crossing the 180° meridian (mid-Pacific, 4 endpoints)

T5/T6 invoke `src.zprofile.zprofile()` directly (same function FastAPI calls
for `/gebco?lon=...&lat=...`); the cross-meridian breakpoint insertion in
`src.xmeridian.crossBoundary` runs as part of that.

For T1–T4, the test script bypasses `src.polyhandler.polyhandler()` and
replicates polyhandler's data-flow using shapely 2.x directly (bbox-subset
→ mesh-grid → `shapely.contains` mask → `elevation[mask]`). The data path
under test is identical to polyhandler's; the only thing skipped is the
polars-based DataFrame construction. We do this so the script can be run
in lean environments (e.g. a sandbox where the polars wheel installs
unreliably). Importantly, **this is a polygon MASK consistency test, not
a public-endpoint regression**: it runs at full grid resolution, while the
real `/gebco?jsonsrc=...` endpoint defaults to `sample=5` (a.k.a.
`poly_sample=5`) which downsamples every 5th cell to keep payloads small.

### C1b. Polygon endpoint regression with production `sample=5`

For the user-visible endpoint behavior, we have a companion script that
imports the REAL `src.polyhandler.polyhandler()` and calls it with
`poly_sample=5` — exactly as `gebco_app.py:208-210` does:

```bash
uv run python scripts/verify_polyhandler_endpoint.py \
    --sample 5 --pass-percentile 95 --pass-threshold 200
```

This requires polars to be installed in the dev2026 venv. In a normal
`uv sync` on macOS / Linux the polars wheel installs fine and the script
runs end-to-end. The script covers T1 (Taiwan) and T4 (Fiji crossing 180°)
— the two strongest cases from C1 — so reviewers can cross-reference the
mask-level and endpoint-level numbers (endpoint row counts are ≈ 1/25 of
mask row counts at `sample=5`, which is the expected downsampling ratio).

Expected row counts at `sample=5` (matches the reviewer's reproduction of
real `polyhandler()`):

| Case | C1 mask (full-res) | C1b endpoint (`sample=5`) |
|------|---------------------|----------------------------|
| T1   |      57 600         |          ~2 304            |
| T4   |      28 800         |          ~1 152            |

Run on the user's Mac (or any machine with a clean `uv sync` dev2026 env)
and paste the actual numbers into table C2b below before merging.

### C2. Result (2026-05-25 07:49, canonical Blosc Zarr)

| Case | Label                                       | n cells/pts | exact match | P50  | P95   | P99   | max   | verdict |
|------|---------------------------------------------|-------------|-------------|------|-------|-------|-------|---------|
| T1   | Polygon — NE of Taiwan                      |    57 600   |    2.8 %    |  22  |  154  |  287  | 1064  | ✓ PASS  |
| T2   | Polygon — Greenland coast                   |   115 200   |    1.6 %    |  18  |   84  |  183  |  325  | ✓ PASS  |
| T3   | FeatureCollection — two polys               |    28 800   |    9.9 %    |   5  |   44  |   93  |  419  | ✓ PASS  |
| T4   | Polygon crossing 180° (Fiji)                |    28 800   |    4.7 %    |  12  |  196  |  416  |  611  | ✓ PASS  |
| T5   | Line crossing 0° (Gulf of Guinea)           |     1 444   |    6.7 %    |   7  |   41  |   88  |  104  | ✓ PASS  |
| T6   | Line crossing 180° (mid-Pacific)            |     2 404   |    2.8 %    |  19  |  140  |  226  |  433  | ✓ PASS  |

(z-diff numbers are |Δ| in metres; pass band = P95 ≤ 200 m.)

All cases produced **identical row counts and identical (lat, lon) cell
coordinates** between 2023 and 2026 — confirming the polygon-mask logic and
the cross-meridian breakpoint logic are deterministic functions of the grid
(which hasn't changed) and the input geometry. Only z values differ, and
they stay within the same geophysical envelope established in Phase B3.

T4 is the closest to the threshold (P95=196 m). That's expected: a small box
straddling 180° in the Pacific abyssal lands mostly on −4000…−5000 m cells
where SRTM15+ v2.8 made the largest predicted-bathymetry revisions. Top
outliers in T1 (max 1064 m near Taiwan coast) are coastal-shelf transition
cells where shallow-water sources changed; they're known noise zones rather
than algorithmic regressions.

### C2b. Endpoint regression result with `sample=5` (real polyhandler)

Reproducer (any machine with a clean dev2026 `uv sync` env — polars 1.41+
and shapely 2.x both install cleanly from a stock macOS / Linux box):

```bash
cd ~/proj/gebco/dev2026
uv run python scripts/verify_polyhandler_endpoint.py \
    --sample 5 --pass-percentile 95 --pass-threshold 200
```

| Case | Label                                  | OLD rows | NEW rows | coords  | P95   | verdict |
|------|----------------------------------------|----------|----------|---------|-------|---------|
| T1   | Polygon — NE of Taiwan (sample=5)      |   2 304  |   2 304  | identical | 155 m | ✓ PASS  |
| T4   | Polygon crossing 180° (Fiji, sample=5) |   1 152  |   1 152  | identical | 195 m | ✓ PASS  |

Row counts are exactly 1/25 of the C2 mask-level numbers (T1: 57600/25=2304;
T4: 28800/25=1152) — confirming the `sample=5` down-sampling slice runs as
expected through `src.zprofile.zdata_bbox`. P95 z-deltas land within the
same 200 m band the geophysical comparison uses; T4 (Pacific abyssal,
crossing 180°) is again the closest to the threshold for the same SRTM15+
v2.8 reason called out in C2.

This is the source-of-truth endpoint regression for polygon mode. C1 / C2
above remain the full-resolution mask-level consistency check; both layers
pass for v0.5.0.

## Phase D. VM37 staging benchmark against current production

Purpose: compare the current production API (2023 data source) and the staged
2026 API on the **same VM** without touching the live `pm2` service.

Important detail: the live production bind on VM37 is **HTTPS on loopback**:
`https://127.0.0.1:8013/gebco` (gunicorn started with `--keyfile` /
`--certfile`). If you benchmark it as plain HTTP you will get a misleading
`RemoteDisconnected` failure. The staged app on `127.0.0.1:18013` is plain
HTTP unless you deliberately add TLS flags.

### D1. Reproducer (VM37, non-production port)

On VM37, from the staging checkout:

```bash
cd ~/python/gebco/.stage_v051

# ensure no stale listener is left on 18013
python3 - <<'PY'
import os, re, signal, subprocess
out = subprocess.check_output(["ss", "-ltnp"], text=True)
for line in out.splitlines():
    if ":18013" not in line:
        continue
    for pid in re.findall(r"pid=(\d+)", line):
        try:
            os.kill(int(pid), signal.SIGKILL)
        except ProcessLookupError:
            pass
PY

./.venv/bin/gunicorn gebco_app:app \
    -w 2 \
    -k uvicorn.workers.UvicornWorker \
    -b 127.0.0.1:18013 >/tmp/gebco_stage18013.out 2>/tmp/gebco_stage18013.err &
GPID=$!
sleep 6

./.venv/bin/python - <<'PY'
import gc, json, statistics, time, urllib3
import requests

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ~1,016,064 rows with polygon sample=5
poly = {
    "type": "Polygon",
    "coordinates": [[[140.0, 0.0], [140.0, 21.0],
                     [161.0, 21.0], [161.0, 0.0],
                     [140.0, 0.0]]],
}
params = {"jsonsrc": json.dumps(poly), "mode": "zonly"}

prod = "https://127.0.0.1:8013/gebco"   # current production (TLS on loopback)
stage = "http://127.0.0.1:18013/gebco"  # staging checkout

# small correctness smoke (point mode)
pt_params = {"lon": "122.36", "lat": "25.02", "mode": "point"}
pt_old = requests.get(prod, params=pt_params, timeout=60, verify=False).json()
pt_new = requests.get(stage, params=pt_params, timeout=60).json()
print("[POINT] old=", pt_old)
print("[POINT] new=", pt_new)
print("[POINT] exact_match=", pt_old == pt_new)

def run_once(url, verify):
    t0 = time.perf_counter()
    r = requests.get(url, params=params, timeout=300, verify=verify)
    elapsed = time.perf_counter() - t0
    r.raise_for_status()
    j = r.json()
    rows = len(j["longitude"])
    del j, r
    gc.collect()
    return elapsed, rows

results = {}
for label, url, verify in (("OLD", prod, False), ("NEW", stage, True)):
    warm, rows = run_once(url, verify)
    times = []
    for _ in range(2):
        t, rows2 = run_once(url, verify)
        assert rows2 == rows
        times.append(t)
    results[label] = {"rows": rows, "warmup": warm, "times": times}
    print(
        f"[{label}] rows={rows} warmup={warm:.3f}s "
        f"measured={times[0]:.3f}s,{times[1]:.3f}s "
        f"mean={statistics.mean(times):.3f}s median={statistics.median(times):.3f}s"
    )

old_mean = statistics.mean(results["OLD"]["times"])
new_mean = statistics.mean(results["NEW"]["times"])
print(f"[RATIO] NEW/OLD mean={new_mean / old_mean:.3f}x")
PY

kill $GPID
wait $GPID 2>/dev/null || true
```

### D2. Result (2026-05-26 08:47, VM37 local loopback)

Benchmark target:

* one polygon request
* `mode=zonly`
* approx `1,016,064` returned rows
* production = `https://127.0.0.1:8013/gebco`
* staging = `http://127.0.0.1:18013/gebco`
* both with gunicorn `-w 2`

Small correctness smoke:

| Case | OLD (2023 prod) | NEW (2026 stage) | verdict |
|------|------------------|------------------|---------|
| point `lon=122.36 lat=25.02` | `z=-1140` | `z=-1173` | expected different (different GEBCO release) |

Large payload speed result:

| Target | rows | warmup | measured 1 | measured 2 | mean | median |
|--------|------|--------|------------|------------|------|--------|
| OLD production (`8013`, HTTPS) | 1,016,064 | 1.317 s | 1.452 s | 1.250 s | 1.351 s | 1.351 s |
| NEW staging (`18013`, HTTP)    | 1,016,064 | 1.728 s | 1.396 s | 1.259 s | 1.327 s | 1.327 s |

Derived ratio:

* `NEW / OLD mean = 0.983x`

Interpretation:

* On a ~1M-row polygon payload, the staged 2026 API is effectively at parity
  with current production on the same VM.
* In this run the staged API is ~1.7% faster, which is comfortably within the
  "not slower than production" acceptance goal.
* The point-mode value mismatch is **not** a regression signal here — it is
  expected because OLD serves GEBCO_2023 and NEW serves GEBCO_2026.

### D3. VM37 production cutover result (2026-05-26 13:25 +08)

After the staging benchmark passed, production was switched to the staged
checkout by:

1. updating `conf/ecosystem.config.js` so `pm2` launches gunicorn through
   `/bin/bash -lc` (avoids Node trying to parse the Python entrypoint),
2. refreshing `~/python/gebco/.stage_v051` to the latest `gebco_2026_api`,
3. stopping the orphaned old pyenv/gunicorn listener on `127.0.0.1:8013`,
4. restarting `pm2` app `gebco`, which then bound `8013` from the staged
   checkout and served the GEBCO_2026 Zarr.

Verification after cutover:

| Check | Result |
|------|--------|
| `pm2 describe gebco` | `exec cwd=/home/odbadmin/python/gebco/.stage_v051`, `branch=gebco_2026_api`, `revision=573d8ac...` |
| VM37 loopback | `https://127.0.0.1:8013/gebco?lon=122.36&lat=25.02&mode=point` → `z=-1173` |
| Public endpoint | `https://api.odb.ntu.edu.tw/gebco?lon=122.36&lat=25.02&mode=point` → HTTP 200, `z=-1173` |
| Process persistence | `pm2 save` completed successfully |

This was the first production acceptance point for v0.5.1 on VM37: the new
GEBCO_2026 dataset was serving through the root-`uv` runtime and pm2-managed
gunicorn, but still from the temporary staging checkout.

### D4. VM37 post-merge normalisation (2026-05-27)

After `gebco_2026_api` was merged to `main`, VM37 production was moved from the
temporary staging checkout back to the root repo:

1. `~/python/gebco` was updated to `origin/main`
2. root `.venv` was synced again and `polars-lts-cpu` reinstalled via the
   helper
3. `pm2 gebco` was restarted from `~/python/gebco`
4. `.env` in the repo root was used to publish `API_SERVERS=https://api.odb.ntu.edu.tw`

Verification after the normalisation:

| Check | Result |
|------|--------|
| `pm2 describe gebco` | `exec cwd=/home/odbadmin/python/gebco`, `branch=main`, `revision=c530d01...` |
| VM37 loopback | `https://127.0.0.1:8013/gebco?lon=122.36&lat=25.02&mode=point` → `z=-1173` |
| Public endpoint | `https://api.odb.ntu.edu.tw/gebco?lon=122.36&lat=25.02&mode=point` → HTTP 200, `z=-1173` |
| Public OpenAPI server | `/gebco/openapi.json` contains `https://api.odb.ntu.edu.tw` |

This was the production state after the v0.5.2 merge on `2026-05-27`: VM37
served GEBCO_2026 from the root checkout on `main`, not from `.stage_v051`.
See Phase I below for the later v0.5.5 rollout state on both VMs.



For a future agent who wants a single command to repeat all of B2–B4:

```bash
cd ~/proj/gebco/dev2026
uv sync --extra dev    # one-time

# All three scripts auto-derive --repo-root from their own location and
# default --zarr-old / --zarr-new / --nc-path off it. Cwd doesn't matter.
uv run python scripts/verify_api_vs_netcdf.py \
    --total-points 1000 --batch 200 --seed 2026
uv run python scripts/compare_old_new_api.py \
    --total-points 1000 --seed 2026 --strata global \
    --pass-percentile 95 --pass-threshold 200
uv run python scripts/compare_old_new_api.py \
    --total-points 1000 --seed 2026 --strata risk \
    --pass-percentile 95 --pass-threshold 200
uv run python scripts/benchmark_old_new_api.py \
    --n 400 --warmup 20 --seed 42 --tolerance 0.10
uv run python scripts/verify_polygon_meridian.py \
    --pass-percentile 95 --pass-threshold 200
uv run python scripts/verify_polyhandler_endpoint.py \
    --sample 5 --pass-percentile 95 --pass-threshold 200
```

All scripts are idempotent and seed-controlled, so output should match this log
modulo machine-dependent timing. The A-phase (Zarr-correctness) commands
re-run the same way; see Phase A above.

## Known omissions / follow-ups

* The pytest suite (`uv run --extra dev pytest -q` in `dev2026/`) was
  re-run after the Blosc re-encode and the path correction in
  `tests/test_zarr.py` (`_sub_ice.zarr` → canonical `_sub_ice_topo.zarr`):
  **15 passed** (no longer silently skipping). Reproducer:

  ```bash
  cd dev2026
  uv run --extra dev pytest -q
  ```
* Polygon-mode (`/gebco?jsonsrc=...`) is covered at two levels and both pass:
    - **Mask consistency** (no downsampling) — covered by C1/C2 above via
      `verify_polygon_meridian.py`, runnable anywhere shapely is available.
    - **Endpoint regression** (production `sample=5`) — covered by C1b/C2b
      via `verify_polyhandler_endpoint.py`, which imports the REAL
      `src.polyhandler.polyhandler()`. Reviewer reproduced in a clean
      `uv sync` env: T1 / T4 both pass identical row count + identical
      coords + P95 within threshold.
    - Polars installs cleanly in a stock dev2026 `uv sync` env on
      macOS / Linux; the wrapper/binary mismatch reported in an earlier
      Linux sandbox session was sandbox-specific, not a project constraint.
    - As a final belt-and-suspenders, running a `curl` against a known
      polygon on the production runtime (the root `uv`-managed `.venv`)
      remains good practice before cutting the release.
* The reported sandbox versions (`zarr==3.2.1`, `numcodecs==0.16.5`) deviate
  from the canonical `uv sync` resolution (`zarr==2.18.7`, `numcodecs==0.15.1`).
  See the environment table above for the reason. Re-running the suite on a
  Mac with the canonical versions should reproduce identical numerical results
  (the Zarr was written with `zarr_format=2` and lossless codecs).

---

## v0.5.3 Hardening — Phase D / E / F

These three phases were added on the v0.5.3 hardening branch and stand
alongside the v0.5.0 phases. They cover bbox sizing, dask-pool ablation,
and the np.append → list speedup (deferred).

### Phase D — bbox sizing probe (informs `MAX_BBOX_CELLS_LINE` / `MAX_POLYGON_CELLS`)

**Reproducer (on Mac, canonical 2026 Zarr present):**

```bash
cd ~/proj/gebco/dev2026
uv sync --group dev   # idempotent
uv run python scripts/probe_bbox_limits.py
```

The script measures wall time + peak RSS delta for both the line/point
materialise path (`ds.sel(...).elevation.values`) and the polygon path
(`meshgrid → shapely.points → shapely.contains` mask + masked
`elevation`) at increasing bbox cell counts.

Mac run completed on the canonical 2026 Zarr. One important observation:
the polygon path crosses the heuristic threshold extremely early. By
`1e7` raw bbox cells it already exceeded both the `2.0 s` and `1200 MB`
polygon limits, and by `5e7` raw cells the probe hit ~10 GB RSS. That
means the heuristic in the spec is much stricter than the current
frontend "1M rows" expectation for thin polygons; treat the numbers
below as a risk signal, not as an automatic instruction to lower the
production cap to `1e7`.

Measured table:

| target raw cells | side (°) | line cells | line s | line RSS MB | poly cells | poly s | poly RSS MB |
|------------------|----------|------------|--------|-------------|------------|--------|-------------|
| 1e5              | 1.318    | 99,856     | 0.133  | 23.2        | 99,856     | 0.044  | 23.2        |
| 1e6              | 4.167    | 1,000,000  | 0.008  | 8.1         | 1,000,000  | 0.412  | 221.1       |
| 1e7              | 13.176   | 9,998,244  | 0.015  | 93.4        | 9,998,244  | 3.262  | 2,225.7     |
| 5e7              | 29.463   | 50,013,184 | 0.027  | 259.1       | 50,013,184 | 14.037 | 10,379.9    |
| 1e8              | 41.667   | 100,000,000| 0.160  | 494.2       | not run    | n/a    | n/a         |
| 2.5e8            | 65.881   | 238,476,584| 0.091  | 283.8       | not run    | n/a    | n/a         |
| 5e8              | 93.169   | 410,440,160| 0.145  | 349.8       | not run    | n/a    | n/a         |

Cap-picking heuristic (from `specs/v0.5.3_hardening_checklist_v2.md` §3):
* `MAX_BBOX_CELLS_LINE` = lowest cell count where line_s > 1.0 s OR line_RSS > 800 MB.
* `MAX_POLYGON_CELLS`   = lowest cell count where poly_s > 2.0 s OR poly_RSS > 1200 MB.

Observed from this run:
* The line-path heuristic was not hit even at the largest tested square
  bbox; current fallback `MAX_BBOX_CELLS_LINE=2e8` remains conservative.
* The polygon-path heuristic would point to `MAX_POLYGON_CELLS≈1e7`,
  but that directly conflicts with the spec's requirement to keep large
  thin frontend polygons working. Do not lower the polygon cap solely
  from this square-bbox probe; reconcile it against the real frontend
  archetypes before changing the production default.

### Phase D2 — polygon cap probe for frontend-like shapes

Phase D2 was added specifically because `frontend rows` and
`raw_bbox_cells` are different quantities. The script probes a few
frontend-like polygon archetypes and records only scalar metrics:
`raw_bbox_cells`, `mask_ratio`, estimated rows after `sample=5`,
wall-time, and RSS delta.

**Reproducer (on Mac, canonical 2026 Zarr present):**

```bash
cd ~/proj/gebco
./.venv/bin/python dev2026/scripts/probe_polygon_cap_shapes.py
```

Measured summary:

| shape | safe up to raw cells | first bad raw cells | mask ratio at knee | est. rows at knee (`sample=5`) | limiting factor |
|-------|----------------------|---------------------|--------------------|-------------------------------:|-----------------|
| dense_rect | 6,728,836 | 7,333,264 | 1.000 | 293,331 | rss/time |
| thin_rect (diagonal ribbon) | none | 1,052,676 | 0.048 | 2,041 | time |
| coastal (jagged) | none | 999,600 | 0.874 | 34,964 | time |
| cross180_thin | none | 46,497,188 | 0.071 | 131,965 | rss/time |

Key takeaway:

* `frontend rows` is **not** a safe proxy for backend polygon cost.
* The diagonal-ribbon thin polygon crossed the `2.0 s` threshold at only
  ~`1.05e6` raw bbox cells while estimating just ~`2k` returned rows
  after `sample=5`.
* The cross-180 thin case was much worse: ~`4.65e7` raw bbox cells,
  mask ratio only `0.071`, estimated rows only ~`132k`, yet the split +
  mask path took `112 s` and ~`8.3 GB` RSS.

Interpretation:

* The Phase D square-bbox result (`~1e7`) was **not** just pessimism.
* Large sparse polygons can still be backend-expensive because the
  current implementation allocates arrays over the full bbox before the
  mask eliminates most cells.
* Therefore the existing frontend "1M rows" expectation must **not** be
  used to justify a large `MAX_POLYGON_CELLS` default.

### Phase E — dask multiprocessing pool ablation (`GEBCO_DASK_POOL_SIZE`)

**v0.5.3 ships with the env knob only**; default `4` preserves v0.5.2
behaviour byte-for-byte. The flip to `0` (off) is a separate small
follow-up commit gated on these two stages.

#### Stage A — dev2026 micro-benchmark

```bash
cd ~/proj/gebco/dev2026
GEBCO_DASK_POOL_SIZE=4 uv run python scripts/benchmark_old_new_api.py --n 400 --warmup 20 --seed 42
GEBCO_DASK_POOL_SIZE=0 uv run python scripts/benchmark_old_new_api.py --n 400 --warmup 20 --seed 42
```

Mac micro-benchmark results:

* `GEBCO_DASK_POOL_SIZE=4`
  * OLD median `2.41 ms`, P95 `4.10 ms`
  * NEW median `2.40 ms`, P95 `4.11 ms`
* `GEBCO_DASK_POOL_SIZE=0`
  * OLD median `2.40 ms`, P95 `3.76 ms`
  * NEW median `2.38 ms`, P95 `3.48 ms`
* NEW median ratio `(off / on)` = `0.99×`
* NEW P95 delta `(off - on)` = `-0.63 ms`

Method caveat: `benchmark_old_new_api.py` measures the direct
`src.zprofile.zprofile()` point path, not the full FastAPI import path
that configures the dask pool in `gebco_app.py`. So Stage A is useful as
an upper-bound sanity check, but Stage B soak on VM37 remains the real
decision gate for changing the default.

#### Stage B — VM37 staging soak

Plan: run with `GEBCO_DASK_POOL_SIZE=4` for one week, capture PM2
latency + RSS baseline; switch to `GEBCO_DASK_POOL_SIZE=0` for one week
and compare. Decision rule: flip default to `0` if both stages within
5 % P95.

### Phase F — long-polyline benchmark (v0.5.4 W1 / H9)

H9 (`np.append` → list accumulation in `src/zprofile.py` +
`src/xmeridian.py`, ~70 call sites) lands in v0.5.4 PR1 together with
the H13 follow-up (`gebco_app.py` consumes a polars DataFrame from
zprofile in dataframe mode internally — no JSON round-trip for the
request log row count).

**Reproducer (run on Mac, canonical 2026 Zarr present):**

```bash
cd ~/proj/gebco

# Sparse mode — 2-vertex line spanning 20° (the asymptotic H9 regime).
# Exercises the inner cell-walk loop with ~4800 nested-loop iterations
# per segment; this is where the v0.5.3 np.append cost was O(n²).
uv run python dev2026/scripts/benchmark_long_polyline.py \
    --style sparse --span-deg 20 --warmup 2 --trials 5 --seed 2026

# Dense mode — 5000 input vertices over a small span. Every segment is
# sub-cell so the inner loop is skipped; H9 only affects segment-level
# appends. Expected speedup is modest (~1.2–1.5×) because numpy
# realloc on small growing arrays is well-amortised by the allocator.
uv run python dev2026/scripts/benchmark_long_polyline.py \
    --style dense --n 5000 --warmup 2 --trials 5 --seed 2026
```

Acceptance (v0.5.4 plan §8 / §12, final Mac run):

* **sparse-style total wall ≥ 3×** vs v0.5.3 baseline
* **dense-style total wall ≥ 3×** vs v0.5.3 baseline
* decomposition profile on the final branch should still show that the
  remaining wall is mostly Zarr/xarray rather than the H9 inner loop
* no regression on single-point latency
* `verify_polygon_meridian.py` T5/T6 numbers byte-equal across the
  H9 + pyproj swap (pyproj.Geod.inv numerical output matches geopy to
  3.6 pm — both use WGS84/Karney geographiclib internally)

Final decomposition snapshot (post-fix branch):

  `profile_sparse_polyline.py` on the final branch reports:
  `crossBoundary 0.02 ms`, `ds_sel 0.58 ms`, `values_materialise 13.98 ms`,
  `inner_walk 4.96 ms`, `buffers_to_array 0.98 ms` per call
  (timed total `20.52 ms`). So after H9 lands, the remaining wall is
  indeed mostly the Zarr materialisation stage. That decomposition is
  now a description of the *post-fix* bottleneck, not a reason to relax
  the total-wall target: the final Mac benchmark exceeds the original
  ≥3× goal by a large margin.

Reproducer for the decomposition (run on Mac, real Zarr):

```bash
cd ~/proj/gebco
uv run python dev2026/scripts/profile_sparse_polyline.py \
    --span-deg 20 --trials 5
```

| style  | param        | impl   | median ms | P95 ms | RSS Δ MB |
|--------|--------------|--------|-----------|--------|----------|
| sparse | span=20°     | v0.5.3 |   206.26  | 207.20 |   30.2   |
| sparse | span=20°     | v0.5.4 |    22.94  |  23.00 |   25.8   |
| dense  | n=5000       | v0.5.3 |   237.44  | 242.01 |    0.3   |
| dense  | n=5000       | v0.5.4 |    15.71  |  15.98 |    0.2   |

Derived total-wall speedups on Mac:

* sparse: `206.26 / 22.94 = 8.99×`
* dense:  `237.44 / 15.71 = 15.11×`

H13 follow-up check: `verify_polyhandler_endpoint.py` row counts
unchanged across the dataframe-mode switch in `gebco_app.py` (the
handler now reads `df.height` instead of decoding the response body).

### Phase G — polygon redesign benchmark (v0.5.4 W2-B)

W2-B redesigns `src.polyhandler.process_polygon_part`:

1. **Cell-budget batching** — `GEBCO_POLYGON_BATCH_CELLS` (default
   `1_000_000`) caps per-batch cells regardless of bbox aspect.
   `batch_lats = max(1, BATCH_CELLS // n_lons)`.
2. **`shapely.contains_xy`** instead of `shapely.points + shapely.contains`
   — vectorises into GEOS directly from numpy arrays without one Python
   `Point` object per cell. Round-3 sandbox measurement on a 1M-point
   batch: 29.5 ms vs 358.6 ms (~12× faster), byte-equal mask output,
   and ~10× less RSS per batch.
3. **`gc.collect()` per batch** — `del` alone doesn't always trigger
   immediate cycle collection on GEOS / numpy internals; forcing
   `gc.collect()` after each batch keeps peak RSS bounded to one
   batch's working set. Without this, ~24 batches' worth of shapely
   temporaries accumulated to ~2 GB on the D2 cross180_thin case
   (codex measured 2172 MB RSS pre-round-3).

> **Sample-aware reality check.** At the production endpoint default
> (`sample=5`) the strided bbox is 25× smaller than at `sample=1`, so
> the W2-B fragmentation often doesn't bite — small / coastal /
> dense-rect archetypes still fit in one batch and W2-B is effectively
> a no-op. The win is most pronounced for the D2 cross180_thin case at
> `sample=1` (raw bbox 46 M cells → ~24 batches per half instead of
> 1). That's why `benchmark_polygon_shapes.py` defaults to `--sample 1`
> — it measures the worst-case path the plan §12 acceptance numbers
> were derived from.

#### G.0 cProfile snapshot (pre-W2-B) — MUST land before PR2

The v0.5.4 plan §5 pre-work paragraph requires capturing where the v0.5.3
112 s for `cross180_thin` actually goes (shapely.points vs
shapely.contains vs meshgrid vs DataFrame build) before the redesign
ships. This sets the reviewer's expectation for whether W2-B should
improve wall time, RSS, or both.

```bash
# Run on Mac. Do NOT run inside the sandbox — 8 GB RSS will OOM.
cd ~/proj/gebco
uv run python dev2026/scripts/profile_cross180_thin.py \
    --width 25
```

| rank | function                                       | cum %  |
|------|------------------------------------------------|--------|
| 1    | `src.polyhandler.polyhandler`                  | ~100%  |
| 2    | `src.polyhandler.process_polygon`              | ~100%  |
| 3    | `src.polyhandler.process_polygon_part`         |  ~91%  |
| 4    | `xarray.DataArray.values` / `Variable.values`  |  ~73%  |
| 5    | `dask.array.__array__` / `dask.base.compute`   |  ~73%  |

Note: after fixing the profiling script to exclude import/open overhead,
the pre-W2-B `sample=5` snapshot is small enough that the hottest frames
are the actual polygon call stack plus xarray/dask materialisation. The
very large `sample=1` failure mode is quantified by Phase D2 and G.1.

#### G.1 P-Bench-2 archetype benchmark — before / after

```bash
cd ~/proj/gebco
uv run python dev2026/scripts/benchmark_polygon_shapes.py --trials 3
```

The script enforces the v0.5.4 plan §12 acceptance thresholds; if any
archetype median exceeds, the script returns non-zero and prints which.

| archetype     | impl       | rows | median s | P95 s | RSS Δ MB | verdict |
|---------------|------------|------|----------|-------|----------|---------|
| thin_ribbon   | v0.5.3     | 54358 |  2.988  | 2.988 |  180.3   | FAIL    |
| thin_ribbon   | v0.5.4 W2B | 54358 |  0.121  | 0.122 |    5.8   | PASS    |
| coastal       | v0.5.3     | 873191 | 3.288  | 3.288 |  204.9   | FAIL    |
| coastal       | v0.5.4 W2B | 873191 | 0.127  | 0.129 |   51.8   | PASS    |
| cross180_thin | v0.5.3     | 3299125 | 114.477 | 114.477 | 6304.0 | FAIL |
| cross180_thin | v0.5.4 W2B | 3299125 | 4.115 | 4.129 | 203.6 | PASS |

Acceptance (v0.5.4 plan §12):

* `thin_ribbon`   median ≤ 0.5 s
* `coastal`       median ≤ 1.5 s
* `cross180_thin` median ≤ 30 s AND RSS Δ ≤ 2000 MB

#### G.2 T7 cross-180 thin regression

```bash
uv run python dev2026/scripts/verify_polygon_meridian.py
```

T7 was added in v0.5.4 (covers the D2 cross180_thin geometry).
Acceptance: identical row count + identical cell coordinates between
2023 and 2026, z|Δ| P95 within the same band as T1–T6.

| Case | Label                                 | n cells | exact | P50 | P95 | P99 | max | verdict |
|------|---------------------------------------|---------|-------|-----|-----|-----|-----|---------|
| T7   | Polygon — cross-180 thin (D2 archetype) | 2880 | 407 | 3 | 16 | 33 | 88 | PASS |

### Phase H — `MAX_POLYGON_CELLS` revisit after PR2

Per v0.5.4 plan §6 PR3 derived target:

> if post-W2 `cross180_thin` at ~5e7 raw bbox cells is under
> `5.0 s / 1 GB RSS`, `MAX_POLYGON_CELLS` should be re-evaluated in the
> `5e7–1e8` range instead of left at `2e9`.

Decision (Mac final run):

* `cross180_thin` at the D2-sized benchmark now lands at `4.115 s /
  203.6 MB`, comfortably under the derived `5.0 s / 1 GB RSS` target.
* Therefore `GEBCO_MAX_POLYGON_CELLS` can be tightened from the
  provisional `2e9` to **`5e7`** by default.
* The env knob remains overrideable for operational tuning, but the
  default is now a real guard rather than a dormant placeholder.

---

## v0.5.3 Hardening — sandbox unit-test run (this branch)

Run on the Linux sandbox where polars-lts-cpu can't reliably install
(35 MB download keeps timing out). Excludes the four polars-dependent
test files; those run on a Mac.

```bash
.venv/bin/python -m pytest \
    tests/test_modes.py tests/test_validation.py tests/test_lon360_input.py \
    tests/test_jsonsrc.py tests/test_logger_lifecycle.py tests/test_xmeridian.py \
    -p no:cacheprovider --basetemp=/tmp/pytt
# 64 passed, 4 warnings in 0.15s
```

On Mac (with polars present), the full suite is:

```bash
cd ~/proj/gebco
uv run --group dev pytest tests/ -q
# expected: 100+ passed (modes / validation / lon360 / jsonsrc / logger /
#           xmeridian / zprofile / polyhandler / bbox_guard)
```

---

## Phase I — v0.5.5 line sparse-read rollout and public parity

> **Historical record of the v0.5.5 rollout (`2026-05-26` → `2026-05-31`).**
> "now", "current" and "final deployed state" below describe the state at
> that time, not today. Production has since moved on through v0.5.6 and
> v0.5.7 (`865a794`) to v0.5.8 (Phase O); `AGENTS.md` ->
> "Current deploy reality" is the authority for the deployed state. The
> measurements and revisions here are left exactly as recorded.

This phase covers the post-v0.5.4 line-path redesign (`gebco_2026_perf_v054`)
that changed the effective line cap behaviour. The important operational fact
is that **both public VMs now run the same v0.5.5 code path**:

* VM37 / `api.odb.ntu.edu.tw`
* VM34 / `ecodata.odb.ntu.edu.tw`

Both serve from the root checkout (`~/python/gebco`), branch
`gebco_2026_perf_v054`, revision `ad4179c`, via pm2 → root `.venv` gunicorn.

### I1. Production reality check that caught a real rollout hazard

The first VM34 cutover looked healthy for simple point smoke, but `Q4 lon360`
still returned `500`. Root cause was **not** the branch code. The VM was still
serving an old `pyenv`/gunicorn process on `127.0.0.1:8013`; pm2 metadata had
not actually taken over the listener yet. Once pm2 was restarted explicitly via
`conf/ecosystem.config.js`, loopback `Q4` immediately became `200`.

Practical lesson for future agents:

* do **not** trust git branch state or file contents alone after deployment
* always verify the live listener with both:
  * `pm2 describe gebco`
  * `ps -ef | grep gunicorn | grep 8013`
* if you still see `/home/odbadmin/.pyenv/.../gunicorn`, you are not testing
  the intended runtime even if the repo checkout is correct

### I2. Public A/B after VM34 cutover (v0.5.4 baseline vs v0.5.5 candidate)

Harness:

```bash
cd ~/proj/gebco
uv run python dev2026/scripts/api_compare_v054_vs_v052.py
```

At this moment the filename was historical. The actual comparison was:

* `api.odb` = v0.5.4 baseline
* `ecodata` = v0.5.5 candidate

Key result:

* `Q1–Q7` normal-success cases returned byte-identical bodies between the two
  public sites where behaviour was expected to match
* `Q5` large line and `Q6` large `MultiLineString` were dramatically faster on
  the v0.5.5 site
* `Q8` near-cap diagonal transect returned `200` on v0.5.5 while the v0.5.4
  site still returned `413`

This is the evidence that v0.5.5 is not merely "not slower"; it resolves a
practical breaking change introduced by the v0.5.4-era line bbox proxy.

### I3. VM34 stability soak before VM37 rollout

Loopback-only stability script (10 repeats each for Q1/Q4/Q5/Q6, then small
concurrency, then `pm2 restart gebco --update-env` and re-check):

| Case | repeated median | repeated P95 | bytes |
|------|------------------|--------------|-------|
| Q1 cross-0 line | 12.6 ms | 13.1 ms | 42,675 |
| Q4 lon360       | 15.6 ms | 72.8 ms | 62,895 |
| Q5 large line   | 90.4 ms | 95.3 ms | 647,512 |
| Q6 MultiLineString | 165.4 ms | 165.9 ms | 1,252,806 |

Small concurrency:

| Case | concurrency | ok | round wall | median req |
|------|-------------|----|------------|------------|
| Q5 | 4 | 4/4 | 210.1 ms | 202.9 ms |
| Q5 | 6 | 6/6 | 211.8 ms | 199.6 ms |
| Q6 | 4 | 4/4 | 365.2 ms | 358.7 ms |
| Q6 | 6 | 6/6 | 479.3 ms | 457.9 ms |

Restart safety (`pm2 restart gebco --update-env`):

| Case | status | wall |
|------|--------|------|
| Q1 | 200 | 208.8 ms |
| Q4 | 200 | 99.0 ms |
| Q5 | 200 | 101.9 ms |
| Q6 | 200 | 166.4 ms |

No new traceback appeared in `tmp/err.log`; only normal gunicorn shutdown /
startup lines were observed. VM34 staging listener `.stage_v055:18014` was
removed after the soak to avoid future confusion.

### I4. VM37 rollout to v0.5.5

VM37 was then updated to the same branch / revision and restarted through pm2.
The first smoke immediately confirmed:

* point mode `200`
* `Q1` cross-0 line `200`
* `Q4` lon360 `200`

The important follow-up was `Q8`. An early public check still saw `413`; after
completing the real pm2 cutover and confirming the root `.venv` gunicorn was
bound to `8013`, both loopback and public checks returned `200`.

This means the earlier `413` was a deployment-state artefact, not a remaining
code bug.

### I5. Final public parity (both VMs on v0.5.5)

Final direct public check for the original `Q8` near-cap transect:

```text
https://api.odb.ntu.edu.tw/gebco?...Q8...      -> 200, ~134.7 ms
https://ecodata.odb.ntu.edu.tw/gebco?...Q8...  -> 200, ~108.1 ms
```

So the final deployed state is:

* both public VMs are on v0.5.5
* `Q8` is accepted on both
* the practical v0.5.4 breaking change (reasonable long transect rejected by
  early bbox cap) is resolved in production

### I6. Temporary VM34 polygon-cap compatibility override

After both VMs were on v0.5.5, a separate frontend integration issue appeared:
the ODB map frontend behind `service.oc.ntu.edu.tw/data/gebco` did not handle
backend `413` gracefully for very large polygon requests. One real user query
returned:

* `413` with branch default `GEBCO_MAX_POLYGON_CELLS=5e7`
* `200` when the same code was run with `GEBCO_MAX_POLYGON_CELLS=2e9`

Measured on VM34 with the exact polygon payload in a temporary loopback probe:

| cap | status | wall | bytes | rows |
|-----|--------|------|-------|------|
| `5e7` | 413 | immediate | n/a | n/a |
| `2e9` | 200 | ~6.3 s | ~279 MB | 10,729,265 |

This is **not** a claim that the payload is frontend-safe — it is far beyond
the frontend's own 1M-point rendering limit. The temporary override exists
only so the frontend can receive data (or apply its own client-side cap path)
instead of crashing on an unhandled `413`.

Operational decision taken on `2026-05-31`:

* VM34 / `ecodata`: set `.env` `GEBCO_MAX_POLYGON_CELLS=2000000000`
* VM37 / `api.odb`: keep the branch default `5e7`

This is an intentionally asymmetric policy and should be revisited after the
frontend adds explicit `413` handling.

---

> **Phases J–N are the verification of v0.5.8 before its release.**
> "UNRELEASED" and "not run" describe the time of each phase, and the numbers
> are left as recorded. v0.5.8 was deployed later the same day: see Phase O.

## Phase J — v0.5.8 geometry correctness, Round 1 (2026-12-29, UNRELEASED)

Local macOS (arm64), root uv env, Python 3.11. Baseline: v0.5.7 (`de5abd5`).

### J1. Unit and endpoint tests against an independent oracle

```bash
uv run --group dev pytest tests/
```

`tests/oracle.py` uses no production transform and no shapely. It works on a
full-size synthetic grid in which z is computed from the cell indices.

| Test file | v0.5.8 | same tests on v0.5.7 code |
|---|---|---|
| `test_geometry_lines.py` | 477 passed | 241 failed, 236 passed |
| `test_geometry_polygons.py` | 310 passed | 133 failed, 177 passed |
| `test_input_validation.py` | 96 passed | 63 failed, 33 passed |
| earlier tests | 162 passed | 162 passed |

### J2. Rows returned from the real GEBCO_2026 store, before / after

| Request (latitude 9.002, or 9..9.05 for polygons at `sample=1`) | v0.5.7 | v0.5.8 |
|---|---|---|
| line 180 -> -179.95, `zonly` | 86,414 | 14 |
| line 180 -> -179.95, with distance | HTTP 500 | 14 |
| line -0.05 -> 0 -> 0.05 | 86,427 | 27 |
| line -180 -> 180 | HTTP 400 (NaN text) | 2 |
| polygon 179.95..180 | 1,036,656 | 144 |
| polygon -180.05..-179.95 | 144 | 288 |
| polygon -180..180, 0.01° high, `sample=5` | HTTP 500 | 17,280 |
| 24x24-cell square with a 12x12 hole, at 121° / 0° / 180° | see spec P3 | 432 / 432 / 432 |

### J3, J4. Comparison with v0.5.7 on the real store

Round 1 measured these with ad-hoc scripts that were not kept in the
repository: 2,244,639 rows from 400 lines and 240 polygons identical; 13 of
205 slanted polygons different by one cell, all 13 judged right. They are
replaced by the reproducible script in Phase K, which uses the same line set,
new polygon sets and further cases, so its totals differ.

### J5. Existing scripts

`verify_polyhandler_endpoint.py` (T1, T4) and `verify_polygon_meridian.py`
(T1–T7), run from `dev2026/`: all OK. `uv lock --check` is clean in both
projects. These compare data versions and do not prove location; J1 does.

Not run: VM or production requests, multi-worker load, NetCDF
re-verification (the store and the conversion are unchanged).

---

## Phase K — v0.5.8 Round 2: aliases, distance, 180° edges (2026-12-29, UNRELEASED)

macOS arm64, root uv env: Python 3.11, numpy / pyproj / shapely as in
`uv.lock`, `data/GEBCO_2026_sub_ice_topo.zarr`. Decisions D1–D5 are in the spec.

### K1. Unit and endpoint tests

```bash
uv run --group dev pytest tests/
```

1,282 passed, with the local Polars 1.41.2 and again with 1.26.0, the version
on the VMs (`uv run --no-sync --with polars==1.26.0 pytest tests/`; the
project environment is not changed). Two warnings remain, both the known `example` deprecation in
`gebco_app.py`. The 36 pyproj warnings of Round 1 came from `tests/oracle.py`
(`Geod.inv` on one-element arrays) and are gone; production uses
`Geod.line_lengths`, which does not take that path.

| New test file | Round 2 | same tests on Round 1 code |
|---|---|---|
| `test_longitude_policy.py` (R1, R3) | 180 passed | 97 failed, 83 passed |
| `test_distance.py` (R2) | 48 passed | 11 failed, 37 passed |
| `test_openapi.py` (R4, OpenAPI) | 9 passed | 7 failed, 2 passed |

`tests/oracle.py` no longer allows 0.36 km at a seam: every step must match
WGS84 within 1e-9 km, and so must the sum.

### K2. Reported cases, before and after (real store, latitude 9.002)

| Case | Round 1 | Round 2 |
|---|---|---|
| point -0.025 / 359.975, z | 193 / 186 | 193 / 193 |
| line to 0.025 from -0.025 / 359.975, rows | 14 / 13 | 14 / 14 |
| lines ending on grid lines whose z differ by spelling (own sample) | 22 of 60 | 0 of 60 |
| rectangle through cell centres, signed / 0–360, cells | 84 / 96 | 84 / 84 |
| 180 → 360, line / polygon | E / W | W / W |
| -180 → -360, line / polygon | W / E | E / E |
| `distance` sum, -0.05 → 0.05 | 10.99573663 (-0.11453892) | 11.11027556 (0) |
| `distance` sum, 0.05 → -0.05 | 10.99573663 (+0.11453892) | 10.88119771 (0) |
| `distance` sum, [-0.001, 0.05] x 5 | 48.98142514 (-0.57269462) | 49.55411975 (0) |
| `distance` sum, [179.999, -179.95] x 5 | 52.64667068 (-0.57269462) | 53.21936530 (0) |

In brackets: error against the WGS84 length of the rows returned, km.

### K3. Reproducible comparison with v0.5.7

```bash
mkdir -p /tmp/gebco_v057 && git archive de5abd5 | tar -x -C /tmp/gebco_v057
uv run python dev2026/scripts/verify_geometry_v058.py --baseline /tmp/gebco_v057
```

(The script was made stricter afterwards, see Phase L. These are the Round 2
results.) Fixed seeds, summary output only, about 30 seconds. It fails (exit 1) when a
signed request changes in any way that is not judged correct, when two
spellings differ, or when a distance is off by 1e-8 km. Result: **PASS**.

* 1,186 signed requests that v0.5.7 handled, 2,854,534 rows. They include
  points and lines at multiples of 1, 0.5, 0.1, 0.05 and 0.01 degrees, dense
  and sparse reads, all output modes, and polygons at strides 1/5/9.
  Coordinates, z, order, row count and dtype are identical for every point
  and line, and for 379 of 393 polygons.
* 8 horizontal lines across a seam differ in `distance` only. Largest error:
  v0.5.7 0.116 km, v0.5.8 5e-12 km.
* 14 slanted polygons across 180° differ, by 17 cells, all within 0.007 cell
  of an edge. Exact rational arithmetic: v0.5.8 is right in all 17.
* 240 GeoJSON shapes in signed and 0–360 spelling: identical.
* The effect of a uniform grid-line rule (decision D5): table in the spec.

### K4. Speed and memory (same script, medians in ms)

| Case | rows | v0.5.7 | v0.5.8 |
|---|---|---|---|
| polygon 1°x1°, `sample=1` | 57,600 | 11.2 | 11.2 |
| ribbon 60°x0.02°, `sample=1` | 72,000 | 14.1 | 15.4 |
| polygon with 2,000 vertices | 180,960 | 27.2 | 27.3 |
| polygon 20°x5° across 180°, `sample=1` | 5,760,000 | 737 | 748 |
| line 0.1°, distance / `zonly` | 26 | 2.7 / 2.7 | 2.6 / 2.6 |
| line 20° across 180°, distance / `zonly` | 4,802 | 10.5 / 10.2 | 11.2 / 10.1 |
| line with 2,000 vertices, distance / `zonly` | 6,440 | 18.0 / 17.7 | 19.4 / 17.8 |
| Pacific transect, distance / `zonly` | 15,126 | 42.3 / 40.5 | 43.8 / 40.8 |
| peak RSS, MB | | 655 | 649 |

Runs vary by about 10 %.

### K5. Existing scripts, and what was not run

* `verify_polyhandler_endpoint.py` (T1, T4), `verify_polygon_meridian.py`
  (T1–T7): all OK.
* `verify_api_vs_netcdf.py --total-points 1000`: every point matches the
  source NetCDF.
* `prototype_sparse_line_read.py`, `investigate_line_path_caps.py`,
  `benchmark_long_polyline.py`, `profile_sparse_polyline.py`: run without
  errors. The last one needed an import changed after the refactoring.

Not run: VM or production requests, multi-worker load, import into APIverse.

---

## Phase L — v0.5.8 Round 3: sampling lattice, stricter verification (2026-12-29, UNRELEASED)

Same machine, environment and store as Phase K. Causes and fixes are in the
spec, "Round 3".

### L1. Unit and endpoint tests

```bash
uv run --group dev pytest tests/
uv run --no-sync --with polars==1.26.0 pytest tests/   # Polars of the VMs
```

1,460 passed with both; the two known FastAPI warnings. All 1,282 tests of
Round 2 are kept; one of them, forward/reverse, was corrected.

| New tests | Round 3 | on Round 2 code |
|---|---|---|
| `test_sampling_lattice.py` | 139 passed | 29 failed, 110 passed |
| `test_point_truncate.py` | 16 passed | 14 failed, 2 passed |
| `test_verify_geometry_script.py` | 22 passed | not applicable: `judge` is new |
| forward/reverse, seven edges | 7 passed | 7 passed: only the test was wrong |

The lattice oracle uses integer indices and exact rationals. It compares
longitude, latitude, z and order for four spellings, at `sample` 1/5/9, on
rectangles, concave shapes and holes, near 121°, -61°, 0°, 180° and 270°, with
edges on grid lines, on centres, a quarter cell off, and 1e-9° to either side.
On Round 2 code only edges exactly a quarter cell past a centre failed.

### L2. Comparison with v0.5.7 on the real store

```bash
mkdir -p /tmp/gebco_v057 && git archive de5abd5 | tar -x -C /tmp/gebco_v057
uv run python dev2026/scripts/verify_geometry_v058.py --baseline /tmp/gebco_v057
```

About a minute. **CORRECTNESS: PASS.**

*Correction (Phase M): at this point the script wrapped `lon360` longitudes
itself, so its 200 `lon360` lines did not show the new endpoint's answers.*

* `same`: 1,434 requests, 2,916,163 rows: the 1,186 of Phase K, 48
  overlapping MultiPolygons / FeatureCollections and 200 single truncated
  points. All identical but for the accepted changes: 14 slanted polygons (17
  cells, all right) and 8 lines (one distance step each).
* Every polygon elevation, 393 polygons and 48 collections, was read again
  from the store by index: no difference, no repeated cell.
* `alias`: 240 of 240 identical. Largest distance error 8.8e-12 km.
* `lattice`: 360 rectangles against the integer oracle:

| Edges | cases | v0.5.7 right, signed / 0–360 | v0.5.8 right | signed answers changed |
|---|---|---|---|---|
| ordinary | 44 | 44 / 44 | 44 / 44 | 0 |
| a quarter cell past a centre | 111 | 51 / 60 | 111 / 111 | 60 |
| through cell centres | 115 | 75 / 71 | 115 / 115 | 40 |
| at or across 180° | 90 | 70 / 0 | 90 / 90 | 20 |

These edges were chosen to be critical; the shares say nothing about ordinary
use. With `--repo-root` set to the Round 2 code the script reports FAIL
(lattice and truncated points).

### L3. Speed and memory

Medians in ms. Printed by the script for information; no limit is applied.
v0.5.7 and Round 3 come from one run, Round 2 from another.

| Case | v0.5.7 | Round 2 | Round 3 |
|---|---|---|---|
| polygon 0.05°x0.05° | 2.9 | 3.3 | 3.1 |
| polygon 1°x1°, `sample=1` | 10.6 | 11.4 | 11.4 |
| ribbon 60°x0.02°, `sample=1` | 13.9 | 15.3 | 15.3 |
| polygon with 2,000 vertices | 26.9 | 27.5 | 27.1 |
| polygon 20°x5° across 180° (5.76 M rows) | 713 | 752 | 715 |
| line 20° across 180°, distance / `zonly` | 10.5 / 10.1 | 11.3 / 10.6 | 11.0 / 10.0 |
| line with 2,000 vertices, distance / `zonly` | 17.9 / 17.2 | 18.7 / 17.4 | 18.5 / 17.2 |
| Pacific transect, distance / `zonly` | 40.9 / 39.6 | 42.0 / 40.2 | 43.1 / 39.7 |
| peak RSS, MB | 644 | 651 | 650 |

### L4. Other scripts, and what was not run

`verify_polyhandler_endpoint.py`, `verify_polygon_meridian.py`: all OK.
`verify_api_vs_netcdf.py --total-points 1000`: every point matches. Not run:
VM or production requests, multi-worker load, import into APIverse.

---

## Phase M — v0.5.8 Round 3.1: 0–360 input through the endpoint (2026-12-29, UNRELEASED)

Same machine and store as Phase K. No production code changed since Phase L,
so its benchmark stands. The baseline is a fresh `git archive` of `de5abd5`.

### M1. Tests

```bash
uv run --group dev pytest tests/
uv run --no-sync --with polars==1.26.0 pytest tests/
```

1,494 passed and 2 xfailed, with both Polars versions; the two known FastAPI
warnings. The 1,460 tests of Phase L are kept. New:

* `test_verify_geometry_script.py`, 18 tests: 11 `lon360` lines through
  `/gebco` and through the script, longitudes handed on as written, and
  negative tests of the new judges. With the Round 3 script, all 11 lines
  and the hand-over test fail.
* `test_sampling_lattice.py`: the five-decimal polygon of M3, 15 tests of the
  steep seam edge with 12 to 3 decimals, and 2 `xfail` with 13 decimals
  (known limit, accepted; spec, Round 3.1, P2).

### M2. Comparison with v0.5.7 on the real store

```bash
mkdir -p /tmp/gebco_v057 && git archive de5abd5 | tar -x -C /tmp/gebco_v057
uv run python dev2026/scripts/verify_geometry_v058.py --baseline /tmp/gebco_v057
```

About a minute. **CORRECTNESS: PASS.**

* `same`, signed longitudes only: 1,434 requests, 2,916,166 rows. As in Phase
  L, 14 polygons (17 cells, all right) and 8 distances are accepted changes;
  the rest is identical.
* `unsigned`: the 200 `lon360` lines, sent to each revision's `/gebco` as
  0–360 and as signed:

| | lines |
|---|---|
| new: 0–360 differs from signed (cells, position, z, distance, order, length) | 0 |
| old: 0–360 differs from signed | 11 |
| 0–360, new against old: different cells / different z | 11 / 10 |
| 0–360, new against old, by cause: same | 181 |
| ... distance across a seam only (R2) | 8 |
| ... a sampled position exactly on a grid line (R1) | 5 |
| ... a vertex exactly on a grid line (R1) | 4 |
| ... an edge of exactly 45° (R1) | 2 |
| ... unexplained | 0 |

  *Correction (Phase N): by cause it is 3 sampled positions and 6 vertices.*

  Example, `lon=359.8,0.9&lat=32.1,31.0&mode=lon360`: v0.5.7 267 rows, first z
  856; v0.5.8 266 rows, 858; signed, both versions: 266 rows, 858.
* `parity`, `/gebco` through `TestClient` against the functions the script
  calls, exactly equal in all: 578 signed lines; the 200 lines as 0–360 with
  `lon360` alone and with `zonly`, `truncate` and `row`; the same as inline
  arrays and as GeoJSON in both spellings; 66 polygons; 200 single points.
* `alias` 240 of 240, `lattice` 360 of 360, `distance` as in Phase L.

### M3. Special polygons (real store)

| Polygon | `sample` | result |
|---|---|---|
| south edge (179.95, 9.00625) to (-179.95, 9), north 9.2 | 1 / 5 / 9 | v0.5.7 1136 / 59 / 23 cells, v0.5.8 1136 / 56 / 21 |
| steep seam edge, 13 decimals, signed and 0–360 | 5 | 96 and 96 cells, 68 in common (known limit) |
| the same | 9 | 18 and 18 cells, 14 in common (known limit) |
| the same with 12, 11, 9, 6, 3 decimals | 1, 5, 9 | equal |

### M4. Other checks, and what was not run

`verify_polygon_meridian.py`, `verify_polyhandler_endpoint.py`, `uv lock
--check` for both projects and `git diff --check`: OK. Not run: new
benchmarks, API against NetCDF (Phase L), VM or production requests,
multi-worker load, import into APIverse.

---

## Phase N — v0.5.8 release candidate: stricter classifier (2026-12-29, UNRELEASED)

Codex found that `judge_unsigned` could accept corrupt answers as a known
change. Verification tool, tests, documents and the package version (0.5.8)
changed; production code did not, so the benchmarks of Phase L stand.

### N1. Mutations

Of the 19 lines whose 0–360 answers differ, the 15 with up to 600 rows: every
interior row of the old answer (real store, 4,267 rows) was corrupted, one at a
time. Accepted by the judge:

| Mutation | Round 3.1 | now |
|---|---|---|
| row dropped | 3,216 | 0 |
| row repeated | 553 | 0 |
| distance + 99 km | 4,267 | 0 |
| z + 99 m, same cell | 566 | 0 |
| latitude + 1e-6° | 2,389 | 0 |
| distance + 1e-6 km | 4,267 | 4, on the seam step of R2 lines |
| dropped, distances recomputed | 3,216 | 1, at 45° |
| next row of cells | 1,590 | 146, on a grid line and with the same z: right |

The rest is explained in the spec, "Final review". The mutations are
also in `tests/test_verify_geometry_script.py`, on synthetic elevations; 9 of
its 53 tests fail with the Round 3.1 script.

### N2. Results

* `pytest`: 1,507 passed, 2 xfailed (the accepted limit of Phase M), 2 known
  warnings; the same with Polars 1.41.2 and 1.26.0.
* `verify_geometry_v058.py`, commands as in Phase M: **CORRECTNESS: PASS**, 1,434
  signed requests, 2,916,166 rows. `unsigned`: new 0–360 equals signed in 200 of
  200; against v0.5.7, 181 are the same and 19 have a known cause: 8 a distance
  across a seam, 6 a vertex on a grid line, 3 a sampled position on a grid
  line, 2 an edge of exactly 45°. `parity` 2,244 of 2,244, `alias` 240 of 240,
  `lattice` 360 of 360.
* `verify_polygon_meridian.py`, `verify_polyhandler_endpoint.py`, `uv lock
  --check` for both projects, `git diff --check`: OK.
* Not run: new benchmarks, API against NetCDF, VM or production requests,
  multi-worker load, import into APIverse.

---

## Phase O — v0.5.8 production deployment and verification

`2026-12-29`, times in Asia/Taipei (UTC+8). O1–O3 were carried out and reported
by Codex over SSH; the cache removal in O4 was run and confirmed by the
operator. This file only records them. O5 is about a tool written afterwards.

### O1. Deployment

| | VM37 | VM34 |
|---|---|---|
| Host | `api.odb.ntu.edu.tw` | `ecodata.odb.ntu.edu.tw` |
| Access | public | NGINX allowlist |
| Before (**rollback reference**) | `gebco_2026_perf_v054`, `865a794` | the same |
| After | `main`, `c18c6e9` (merge of PR #7) | the same |
| Python | 3.11.14 | 3.11.15 |
| Polars / Shapely | 1.26.0 / 2.0.7 | 1.26.0 / 2.0.7 |
| PM2 process `gebco` | online, 2 workers, no unexpected restart | the same |

The tree of `c18c6e9` is the tree of the reviewed PR head `484818c`. Steps, VM37
first and VM34 only after VM37 was verified:

1. Compared dependencies: only the version of the project itself differs
   between `865a794` and `c18c6e9`. `uv sync` was therefore **not** run and the
   existing `.venv` kept. This is an exception, not the rule.
2. Exported the target commit with `git archive` to a temporary directory and
   ran it with two workers on `127.0.0.1:18013`, using the existing `.venv`,
   settings and Zarr store. Checked it (O2), then stopped and removed it.
3. Fast-forwarded `main` in the checkout to `c18c6e9`; restarted only `gebco`.
4. Checked Gunicorn on `127.0.0.1:8013`, then NGINX, then the cache.

`pm2 update` and `pm2 save` were not run. NGINX was not reconfigured or
restarted.

### O2. Checks

15 of 15 passed on each VM in the isolated process, on Gunicorn directly and
through NGINX: 12 answers with HTTP 200, 2 with 400, 1 with 413.

| Case | Verified result |
|---|---|
| OpenAPI | version 1.1.0, host of the VM, `operationId`, geometry texts, 413 |
| point 122.36, 25.02 | z = -1173 |
| line `359.8,0.9` (0–360) | 266 rows, first z = 858 |
| the same line, signed | same z sequence |
| 179 to -180 | short line, not around the globe |
| 179 to 180 | short line |
| 180 to -179.95, latitude 9.002 | 14 rows |
| -0.05 to 0.05, latitude 9.002 | 11.11027556 km in total |
| GeoJSON LineString, 0–360 | same as signed |
| inline longitude / latitude arrays | z = -1173 |
| polygon across 180° with a hole | 432 cells |
| polygon on a critical sampling limit | 56 cells |
| self-intersecting polygon | HTTP 400 |
| polygon over the cap | HTTP 413, `kind=polygon_cells` |
| remote `jsonsrc` URL | HTTP 400, remote retrieval disabled |

Apart from OpenAPI, whose host differs, the 14 answers have the same canonical
JSON digest on both VMs.

### O3. From where

VM37 was also checked from a Mac through the public host. VM34 was checked on
the VM itself, through its NGINX with the real host name and SNI; its allowlist
was not changed and it was **not** tested from the public network.

### O4. Old responses in the NGINX cache

The deployment checks were first refreshed with `Cache-Control: no-cache`; the
12 answers with HTTP 200 were then a `HIT` with the new content. After that the
operator removed all GEBCO responses older than the switch:

| | VM37 | VM34 |
|---|---|---|
| Cutoff | 2026-12-29T14:13:37+08:00 | 2026-12-29T14:29:51+08:00 |
| Old GEBCO files removed | 342 | 26 |
| New GEBCO files kept | 20 | 14 |
| Skipped | 0 | 0 |
| Checks repeated afterwards | 15 of 15 | 15 of 15 |

The numbers are a record of that day, not values to expect again.

SSH key authentication was used. Privileged cache maintenance was performed
interactively by the operator. Plaintext credentials must not be stored in the
project.

### O5. The cache tool (written after the deployment, not used in it)

`scripts/purge_gebco_cache.py` makes O4 repeatable. It has **not** been run on
a VM.

```bash
uv run --frozen --group dev pytest tests/test_purge_gebco_cache.py
uv run --frozen --group dev pytest tests/
```

187 and 1,694 passed; 2 xfailed (known, Phase M) and 2 known FastAPI warnings.
The other 1,507 are the tests of Phase N, unchanged. All cache tests use
synthetic files in a temporary directory: dry run, confirmation, machine and
time checks, other hosts and paths, misleading or damaged headers, links and
special files, files that change or vanish, permission failures, a second run,
and the script on standard input. No query is printed.

* The file layout was taken from the NGINX source (`ngx_http_cache.h` in
  1.14.1, 1.20.1, 1.26.2 and master, all format version 5) and the offsets
  confirmed by compiling the structure.
* 30 safety rules in the script were broken one at a time: the tests caught 27.
  The other 3 have a second check behind them (`O_NONBLOCK` after a file type
  check, a lower limit of the key length, the name of the first directory
  level).
* It also ran on Python 3.9 of macOS.

**Files written by a real NGINX.** Codex reviewed the first version (`06b052c`)
with NGINX 1.30.9 in an isolated container, with the key and `levels=1:2` of
production. All 11 headers were read correctly, `Vary`, dry run, cutoff and a
second run were right, but **2 of the 7 files it removed belonged to another
API**: `/gebco/../argo` and `/gebco/%2e%2e/argo`. The key holds the address as
sent, while NGINX normalises it before it chooses the API, and the script
accepted anything below `/gebco/`.

It now accepts only the four endpoints, written exactly so. Checked again on
macOS with the same NGINX version, without network, on 25 new cache files (22
addresses, 3 of one `Vary` address and a query of 27,000 characters):

| | `06b052c` | fixed |
|---|---|---|
| headers read | 25 of 25 | 25 of 25 |
| removed | 18 | 12 |
| of these, answered by another API | **5** | **0** |
| removed by a second run | 0 | 0 |

The 5 were `/gebco/../argo`, `/gebco/%2E%2E/argo`, `/gebco/..%2Fargo`,
`/gebco/./../argo` and `/gebco/swagger/../../argo?x=1`. The sixth file now kept
is `/gebco/other`, which is not an endpoint. These paths are regression tests;
46 of the 187 tests fail with the first version.

### O6. Not done

Import into APIverse, load tests with several workers in production, tests with
real client applications, VM34 from the public network.
