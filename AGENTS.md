# AGENTS.md — handover notes for AI coding agents

This file is the single source of truth for any AI agent (Claude Code, Cursor,
Cody, …) picking up this repo. It complements `README.md` (which is for human
end-users of the API) by covering everything an agent needs to maintain and
extend the project safely.

If you only have time to read one section, read **Project map** and **Critical
gotchas**.

---

## Project map

```
gebco/
├── gebco_app.py          # FastAPI app. Opens a Zarr in lifespan, exposes /gebco.
├── src/
│   ├── config.py         # Module-global `ds` (xarray Dataset) + grid constants
│   ├── zprofile.py       # Core elevation/distance lookup for point & line modes
│   ├── polyhandler.py    # GeoJSON -> rows; polygon masks (native Shapely 2 APIs)
│   ├── geojson_input.py  # Structure/value checks for inline input (v0.5.8)
│   ├── lonframe.py       # Continuous longitude frame + topology for polygons (v0.5.8)
│   ├── lonmath.py        # Longitude wrapping, tolerance, which way an edge goes (v0.5.8)
│   ├── api_docs.py       # Texts of the OpenAPI document (imported into APIverse)
│   └── xmeridian.py      # 180°/0° meridian crossing helpers
├── data/                 # Zarr stores (NOT committed, see "Data sources")
├── data_src/             # Source NetCDF files (NOT committed)
├── dev/                  # Historical: 2022→2023 conversion notebook
├── dev2026/              # Current: 2023→2026 conversion + verification tooling
│   ├── README.md         # How to run the dev2026 scripts
│   ├── TESTING.md        # Latest verification run (reproducible)
│   ├── pyproject.toml    # Separate uv venv: Python 3.13, zarr>=2.18,<3 …
│   ├── scripts/          # convert / verify / compare / benchmark
│   └── tests/            # pytest sanity checks
├── conf/                 # gunicorn/pm2 config
├── scripts/              # deployment/runtime helper scripts
│   └── purge_gebco_cache.py  # remove old GEBCO responses from the shared NGINX
│                             # cache of a VM; dry run by default
├── simu/                 # legacy experiment scripts (ignore unless asked)
├── pyproject.toml / uv.lock  # AUTHORITATIVE production dependency manifest.
│                             # VM34 and VM37 both build their .venv with
│                             # `uv sync`. New production deps go HERE only.
├── Pipfile / Pipfile.lock  # ARCHIVED pre-v0.5.1 Pipenv runtime — historical
├── requirements.txt        # ARCHIVED pre-v0.5.1 pip mirror — historical
│                           # Neither is maintained, synchronized or tested.
│                           # See "Dependency workflow — uv only".
├── change_log.md
└── README.md             # End-user facing
```

## Branch model

* **main** — the stable code baseline and, since v0.5.8 (`2026-12-29`), **the
  branch both VMs are deployed from**. It took in v0.5.3–v0.5.7 through PR #5
  (`7a29412`) and v0.5.8 through PR #7 (`c18c6e9`).
  **Three things can differ; never infer one from another:** the deployed
  commit ("Current deploy reality"), the head of `main` (documents and tools
  may be merged without a deployment), and the newest release tag (`git tag`).
  For performance comparisons against the pre-v0.5.4 code, **check out the
  revision `1cb09e2` explicitly** — e.g. `git worktree add --detach <path>
  1cb09e2`. Do not rely on the `gebco_main_bench` worktree to be that
  baseline: it has the `main` *branch* checked out, not a pinned commit, so
  any `git pull` or fast-forward there silently moves it off `1cb09e2`.
* **gebco_2026_api** — historical upgrade branch used to develop and stage the
  GEBCO_2026 rollout before merge. Keep it until at least one full GEBCO
  release cycle because it captures the conversion/review history in a linear
  branch.
* **gebco_2026_perf_v054** — the production branch until `2026-12-29`; the VMs
  ran it at `865a794` (v0.5.7). Now history and the rollback reference, not a
  deployment source. Contains v0.5.4 polygon performance hardening, v0.5.5
  line / MultiLineString sparse-read redesign, the v0.5.6 cross-180 fix, and
  the v0.5.7 S1 `jsonsrc` SSRF error-oracle remediation (PR #2 merged as
  `05b77a4`, PR #3 as `865a794`). Its head `c96e5ea` was never deployed.
* **security/jsonsrc-error-oracle-20260922** — merged into
  `gebco_2026_perf_v054` via PR #2 and PR #3; its work is live. Kept as
  review history, not as a deployment source.
* **docs/v057-deployment-state-alignment** — merged into
  `gebco_2026_perf_v054` via PR #4 (`c96e5ea`). Docs and package metadata
  only; no runtime change and no redeploy.
* **fix/v058-geometry-correctness** — v0.5.8 (geometry, longitude, sampling
  and distance corrections), merged into `main` via PR #7 and deployed.
  Decisions and known limits: gotchas 18–28 and
  `specs/v0.5.8_geometry_correctness_plan.md`.
* **Tags and releases.** `v0.5.5` (`1cbbabc`), `v0.5.6` (`a5d2a97`) and
  `v0.5.7` (`de5abd5`) are tagged; v0.5.7 also has a GitHub release. Tags mark
  reviewed code, not deployments: `v0.5.7` is on `main`, while the VMs ran the
  same runtime as `865a794`. Tagging and publishing are the owner's decision,
  not something an agent should do unasked.
* Historical: `dev/` keeps the 2022→2023 Jupyter record as-is. Don't port it
  forward; mirror the pattern in `dev2026/` (new dir per data-version bump).

## Two parallel Python environments — keep them straight

| Concern           | Production (`./`)                                  | Tooling (`./dev2026/`)                       |
|-------------------|----------------------------------------------------|----------------------------------------------|
| Manager           | uv (`pyproject.toml`) for v0.5.1+ deployment       | uv (`pyproject.toml`)                        |
| Python            | 3.11 for current staging/deploy plan               | 3.13                                         |
| zarr              | 2.18.6                                             | 2.18 ≤ x < 3 (or 3.x writing v2 layout)      |
| numcodecs         | 0.15.1 (see gotcha)                                | ≥ 0.15.1 (Blosc/Zlib codecs are stable)      |
| Used by           | gunicorn/uvicorn FastAPI runtime on VMs            | offline conversion + offline verification    |

The production app reads the Zarr; the dev2026 tooling writes it. As long as
the on-disk Zarr is **v2 layout** with a codec the production env has
(`Blosc/lz4` works in both), versions on either side can drift independently.

OpenAPI/public-doc metadata is now environment-driven in production:

* `API_VERSION` — defaults to `1.1.0`
* `API_SERVERS` — comma-separated public base URLs, e.g.
  `https://api.odb.ntu.edu.tw,https://eco.odb.ntu.edu.tw`
* `GEBCO_DATASET_LABEL` — defaults to `GEBCO_2026 Grid`
* `GEBCO_DATASET_ATTRIBUTION` — defaults to the official GEBCO_2026 citation

`HOST` is still used elsewhere in the app, but **Swagger/OpenAPI servers no
longer fall back to localhost**. If `API_SERVERS` is unset, the generated
OpenAPI omits the `servers` section instead of advertising a local URL.

## Dependency workflow — uv only

v0.5.1 moved the production runtime from Pipenv to uv
(`specs/v0.5.1_migration_plan.md`). There are exactly **two** supported
dependency projects, each with its own lockfile:

| Scope | Manifest | Lockfile | Used by |
|-------|----------|----------|---------|
| Production runtime | root `pyproject.toml` | root `uv.lock` | gunicorn/uvicorn on VM34 + VM37 (`./.venv/bin/gunicorn`), and `uv run --group dev pytest tests/` |
| Conversion / verification tooling | `dev2026/pyproject.toml` | `dev2026/uv.lock` | offline GEBCO conversion + verification only |

**Adding a dependency:** add it to the applicable uv project and refresh
*that* project's lockfile (`uv lock`). Nothing else — there is no third
manifest to keep in step. A module imported directly by `src/` or
`gebco_app.py` must be declared in the root `pyproject.toml` even when it
already arrives transitively. `idna` (v0.5.7 S1) is the worked example:
`src/jsonsrc.py` imports it directly and must not depend on `requests`
continuing to pull it in.

**`Pipfile`, `Pipfile.lock` and `requirements.txt` are archived.** They
describe the pre-v0.5.1 Pipenv/pip runtime and are retained for
historical reference only. They are **not** maintained, synchronized or
tested, and they are already stale — `pyproj` has been a direct
dependency since v0.5.4 and was never added to them. Do not update
them, do not regenerate `Pipfile.lock`, and do not treat a difference
between them and `uv.lock` as a bug.

Pipenv is no longer a supported GEBCO runtime. **`pyenv` is a different
tool** — a Python *interpreter* manager, unrelated to package management,
and it is not to be removed from any VM. A
`/home/odbadmin/.pyenv/.../gunicorn` process is a **stale-runtime
detection signal**, never a supported deployment; see "Current deploy
reality".

## Data sources

The repo ignores `data/` and `data_src/`. Each new GEBCO release goes through:

```
data_src/GEBCO_YYYY/<file>.nc   ← downloaded NetCDF (~7 GB unzipped)
data/GEBCO_YYYY_sub_ice_topo.zarr  ← converted, served by gebco_app.py
```

For GEBCO_2026 the canonical files are:

* Source: `data_src/GEBCO_2026/GEBCO_2026_sub_ice.nc`
  (from https://dap.ceda.ac.uk/bodc/gebco/global/gebco_2026/sub_ice_topography_bathymetry/netcdf/GEBCO_2026_sub_ice.zip)
* Served: `data/GEBCO_2026_sub_ice_topo.zarr`
  (Blosc/lz4 clevel=5 shuffle=1, chunks 675×2700, zarr v2)
* DOI: `10.5285/4f68d5c7-45eb-f999-e063-7086abc036fa`

**Variants matter**: GEBCO publishes `ice_surface_elevation` and
`sub_ice_topography_bathymetry`. The production API serves the **sub_ice**
variant. They have identical shape/dtype/dim-names; only pixel values over
Greenland/Antarctica differ. Always download the sub_ice variant for the
production Zarr; the ice_surface variant is only useful for schema checks.

## Critical gotchas (read before touching anything)

1. **Zarr compressor must be Blosc/lz4, not Zlib.**
   `numcodecs.Zlib(level=1)` decompresses ~2.5× slower than `Blosc(cname="lz4",
   clevel=5, shuffle=1)` for this workload. The 2023 production Zarr uses
   Blosc; the 2026 Zarr must too. See `dev2026/TESTING.md` Step 4 for measured
   numbers (2.66× slowdown if you forget; 1.01× if you don't).
   *Asymmetric defaults to watch:* `convert_to_zarr.py` defaults to
   `--codec blosc` (correct for production). `convert_incremental.py`
   still defaults to `--codec zlib` for back-compat with the 2022→2023
   notebook — **always pass `--codec blosc` to the incremental script.**

2. **2 GiB-per-buffer ceiling on numcodecs codecs.**
   A single uncompressed chunk going through a codec must be < 2 GiB. The
   pixel grid is 43200×86400 int16 (~7 GiB) — chunks **must** be subdivided.
   Default `{lat: 675, lon: 2700}` (3.6 MiB/chunk → 2048 chunks) is the
   battle-tested value carried over from the 2023 upgrade.

3. **Source NetCDF has no internal chunking.**
   `xr.open_dataset(..., chunks={})` will treat the entire 7 GiB grid as one
   dask chunk and OOM on any machine with less than 8 GB RAM. **Always pass
   `chunks={"lat": 675, "lon": 2700}` (or similar) at open time.**

4. **numcodecs 0.16+ broke Blosc Zarr reads under numcodecs 0.15.1.**
   The error is `cannot import name cbuffer_sizes from numcodecs.blosc`. The
   root uv project (`pyproject.toml` / `uv.lock`) pins 0.15.1. The dev2026 venv uses 0.16+ because cp313
   has no 0.15.x aarch64 wheels — and that's fine: dev2026 is write-only,
   production reads with 0.15.1. Don't unify these without testing.

5. **`pygeos` is dead** (last release 0.14, no cp312/3.13 wheels). This branch
   has already ported `src/polyhandler.py` to native Shapely 2 APIs, so
   production no longer depends on `pygeos`. Keep it that way: do not
   reintroduce `pygeos` in production dependencies. `polars` remains in the
   data path and is not considered a blocker — the reviewer confirmed it
   installs cleanly in dev2026's `uv sync` envs on macOS/Linux.

6. **Production Polars wheel must be chosen per VM CPU capability.**
   On older x86-64 hosts, the normal `polars` wheel warns about missing CPU
   features (`avx2`, `bmi1`, `bmi2`, `lzcnt`) and may crash. The supported
   deployment pattern is:
   * run root `uv sync` first (base env does **not** include polars)
   * then run `./scripts/install_polars_variant.sh auto`
   * the helper installs `polars==1.26.0` on modern CPUs, otherwise
     `polars-lts-cpu==1.26.0`
   Do **not** install both in one venv; they expose the same `polars` module
   and conflict. If a VM needs an override, use `POLARS_PACKAGE=polars` or
   `POLARS_PACKAGE=polars-lts-cpu` explicitly.

7. **`config.ds` is a module-level global** mutated by `lifespan`. Any unit
   test that bypasses FastAPI must set `src.config.ds`, `.arc`, `.basex`,
   `.basey` manually. See `dev2026/scripts/verify_api_vs_netcdf.py` for the
   minimal setup recipe.

8. **`mode=point` still calls `zdata_bbox()`** which slices a single bbox
   covering all input points. Querying many globally-scattered points in one
   call can trigger a near-full-grid materialise → OOM. For verification
   workloads, prefer single-point queries in a loop (see the same script).

9. **Cowork desktop sandbox specific** (only relevant if you're running there):
   the virtiofs mount disallows `unlink` and `rmdir` on user files. `zarr`'s
   `LocalStore` and `xarray`'s `to_zarr(mode="w")` both internally call
   `shutil.rmtree`, which fails. `dev2026/scripts/convert_to_zarr.py` and
   `convert_incremental.py` install a compatibility shim
   (`os.unlink`/`os.rmdir`/`shutil.rmtree` → no-op on `PermissionError`).
   Final cleanup of leftover `.partial` files happens on the user's Mac side.

10. **Data paths in `gebco_app.py` are anchored to `__file__`, not cwd.**
   Production gunicorn/pm2 always launches from repo root so a bare
   `"data/GEBCO_2026_sub_ice_topo.zarr"` would have worked; but `dev2026`
   verification scripts run from inside `dev2026/` and need
   `_APP_ROOT / "data" / "..."`. Don't revert to a bare relative path. If you
   add new on-disk artefacts (e.g. logs, caches), anchor those to `__file__`
   too for the same reason.

11. **`data/GEBCO_2026_sub_ice_topo.zlib_quarantine.zarr` may still exist on
    disk** as a leftover from the rename-swap that promoted Blosc to canonical
    inside the cowork sandbox (which forbids `rm`). It's safe to ignore — the
    app only reads the canonical name — but you can `rm -rf` it on a normal
    filesystem to reclaim ~3.8 GB.

12. **v0.5.3 runtime knobs (all env-controlled, defaults preserve v0.5.2
    behaviour where applicable):**

    | Knob | Default | Effect |
    |---|---|---|
    | `GEBCO_JSONSRC_ALLOW_REMOTE` | `false` | set explicit `true` to opt in to remote URL fetches; inline JSON/GeoJSON is unaffected |
    | `GEBCO_JSONSRC_MAX_BYTES` | `2000000` | streamed response size cap (bytes) |
    | `GEBCO_JSONSRC_CONNECT_TIMEOUT_S` | `2` | URL connect timeout |
    | `GEBCO_JSONSRC_READ_TIMEOUT_S` | `5` | URL read timeout |
    | `GEBCO_MAX_BBOX_CELLS_LINE` | `200000000` (2e8) | line/point path bbox cap; raises 413 above |
    | `GEBCO_MAX_LINE_CHUNKS` (v0.5.5) | `64` | sparse `mode=zonly` line / MultiLineString chunk-budget guard; raises 413 above |
    | `GEBCO_LINE_SPARSE_MIN_CELLS` (v0.5.5) | `1000000` (1e6) | below this bbox-subset size, keep the legacy direct bbox materialise path for short lines |
    | `GEBCO_MAX_POLYGON_CELLS` | `50000000` (5e7) | polygon path raw-bbox cap; raises 413 above |
    | `GEBCO_DASK_POOL_SIZE` | `4` | dask multiprocessing pool; set `0`/`1` to disable |
    | `GEBCO_LOG_LEVEL` | `WARNING` | structured app log level |
    | `GEBCO_LOG_SAMPLE_RATE` | `1.0` | INFO-level sampling rate (future use) |
    | `GEBCO_SLOW_REQUEST_MS` | `1000` | requests slower than this escalate to WARNING |
    | `GEBCO_POLYGON_BATCH_CELLS` (v0.5.4) | `1000000` | per-batch cell budget for `polyhandler.process_polygon_part`; batch height auto-derives as `max(1, BATCH_CELLS // n_lons)` so thin polygons still get fragmented; `0` disables batching (one giant meshgrid like v0.5.3); renamed from the earlier `GEBCO_POLYGON_ROW_BATCH` because a fixed row-count knob was moot for thin polygons at production `sample=5` (the whole polygon already fitted in one batch) |

    See `specs/v0.5.3_hardening_checklist_v2.md` for the rationale behind
    each knob and how the cap defaults were chosen. `dev2026/scripts/probe_bbox_limits.py`
    is the spike script for tuning the cap defaults against a real Zarr.

    **Important follow-up from Phase D2:** do NOT treat frontend
    "returned rows" as a proxy for polygon safety. The current polygon
    implementation allocates over the full bbox before masking, so sparse
    / ribbon / cross-180 polygons can be slow or memory-heavy even when
    the final `sample=5` output would be tiny. See
    `dev2026/scripts/probe_polygon_cap_shapes.py` and
    `dev2026/TESTING.md` Phase D2 before changing
    `GEBCO_MAX_POLYGON_CELLS`.

    **v0.5.4 status:** the polygon redesign is now validated on Mac. The
    row-batch redesign in
    `src/polyhandler.process_polygon_part` (W2-B, round-3) combines
    three optimisations: (a) `GEBCO_POLYGON_BATCH_CELLS` (default 1e6)
    cell-budget batching with `batch_lats = max(1, BATCH_CELLS // n_lons)`,
    (b) `shapely.contains_xy` instead of `shapely.points + shapely.contains`
    (avoids per-cell Point objects, ~12× faster + much less RSS), and
    (c) `gc.collect()` per batch to force shapely cycle reclaim. Round 4
    additionally prepares the polygon geometry once per request-half
    before `contains_xy`, which is what pushed `thin_ribbon` over the
    final gate. Mac Phase G results:
    `thin_ribbon 0.121 s / 5.8 MB`, `coastal 0.127 s / 51.8 MB`,
    `cross180_thin 4.115 s / 203.6 MB`. Because the D2-sized
    `cross180_thin` now lands under the derived `5.0 s / 1 GB` target,
    `GEBCO_MAX_POLYGON_CELLS` default was tightened from provisional
    `2e9` to `5e7`.

    **v0.5.4 H9 status:** the np.append → list refactor in
    `src/zprofile.py` + `src/xmeridian.py` is the *asymptotic* fix
    (O(n²) → O(n) on the inner cell-walk loop), but profiling showed
    `geopy.distance.geodesic` was the wall-time bottleneck on the
    benchmark, not the np.append cost. The round-3 swap to
    `pyproj.Geod.inv` (via `src.zprofile._seg_km`) is byte-equal to
    geopy (both use WGS84/Karney geographiclib, max delta 3.6 pm) but
    ~74× faster per call because pyproj wraps PROJ's C implementation
    instead of geopy's pure-Python stack. Final Mac benchmark against
    `main`: sparse `206.26 ms → 22.94 ms` (`8.99×`), dense
    `237.44 ms → 15.71 ms` (`15.11×`). Adds `pyproj` to root
    `pyproject.toml` runtime deps.

    **v0.5.5 status:** line / `MultiLineString` requests in `mode=zonly`
    now have a sparse, chunk-aware read path. This is the key fix for the
    v0.5.4-era `Q8` regression where scientifically reasonable long
    transects were rejected solely by the early bbox proxy. Important
    details:
    * `sample` is intentionally a **polygon-only** control. For point/line/
      `MultiLineString`, the production API still behaves as `sample=1`.
    * The sparse path originally applied only to `mode=zonly` line-like
      requests. **Post-bug-fix (2026-06-23, O-3): the distance/`truncate`
      (non-`zonly`) line path now shares the same touched-chunk read**
      (since v0.5.8 one path for all modes: `_read_sparse_line_values`),
      so cross-180° lines are no longer over-materialised or prematurely
      `413`-ed. Lines with bbox ≥ `LINE_SPARSE_MIN_CELLS` read touched
      chunks (guarded by `MAX_LINE_CHUNKS`); smaller lines keep the dense
      read (guarded by `MAX_BBOX_CELLS_LINE`). The chunk gather is
      byte-identical to the dense `ds_s1.values[idx]` read. See
      `specs/bug_report_20260603.md`.
    * The real bottleneck was not `ds.sel(...)` itself; it was
      `ds_s1["elevation"].values`, which materialised the full bbox subset
      before gathering touched cells. v0.5.5 replaces that with
      planner-driven chunk reads against a cached raw Zarr handle
      (`config.elev_zarr`) when the request is large enough to benefit.
    * First-pass line guard is now two-layered: the old
      `GEBCO_MAX_BBOX_CELLS_LINE` remains as the legacy / non-sparse guard,
      while sparse `zonly` lines are primarily limited by
      `GEBCO_MAX_LINE_CHUNKS`.
    * Observability is part of the design. `zprofile(..., stats_out=...)`
      and `polyhandler(..., stats_out=...)` emit per-request line stats
      (bbox subset cells, touched chunks, projected bytes, output rows,
      aggregate MultiLineString summaries) when sampling is enabled.
      Production currently sets `GEBCO_LOG_SAMPLE_RATE=0` on both VMs to
      avoid extra logging overhead on the hot path; raise it temporarily
      during investigation windows.
    * Verified deploy result on both public VMs (`api.odb`, `ecodata`) at
      `ad4179c`: the former near-cap `Q8` diagonal transect now returns
      `200` on both loopback and public endpoints rather than the
      v0.5.4-era premature `413`. (`ad4179c` was the v0.5.5-era revision; for
      the present one see "Current deploy reality".)

13. **mode tokens are now a set, not a substring search** (v0.5.3 H4).
    `src/modes.py` exposes `parse_modes(mode_str) -> frozenset[str]` and
    a `KNOWN_MODES` allowlist. Unknown tokens are warning-only — never
    reject — so that future / typo / third-party tokens don't break
    backward compatibility. When adding a new mode, update `KNOWN_MODES`
    and the OpenAPI `mode` description string.

14. **jsonsrc 7-layer defence lives in `src/jsonsrc.py`** (v0.5.3 H1).
    Inline JSON dispatch is decided by the FIRST non-whitespace char
    (`{` or `[`); anything else is treated as a URL. URLs go through
    scheme allowlist → host normalise → host resolve → private-IP block
    (incl. IPv4-mapped IPv6) → no-redirect → streamed size cap → JSON
    parse. **Residual risk:** DNS rebinding is NOT mitigated (host
    resolves "safely" during allowlist check but to a private address at
    connect time); spec §6.5 documents this acceptance.

15. **`jsonsrc` errors have a two-channel contract** (v0.5.7 S1, see
    `specs/security/2026-09-22_jsonsrc_error_oracle_remediation.md`).
    `JsonSrcError` carries a client-facing `public_message` and internal
    `reason` / `host` / `detail`. Response handlers MUST use
    `exc.public_message` — never `str(exc)`, and never a wrapped socket /
    parser / `requests` exception — and pass `exc.log_fields()` to
    `_error_response(..., log_extra=)`. Every failure on the remote path
    raises `RemoteJsonSrcError`, so the public body is always the fixed
    42-byte `{"Error":"jsonsrc could not be retrieved"}`; only the log
    distinguishes DNS failure from an SSRF block. Inline-JSON errors keep
    their descriptive text (no remote-host oracle). When adding a new
    remote failure path, add a `reason`, not a new public message.

16. **Host normalisation must agree with `requests`** (v0.5.7 S1).
    `_normalize_host()` mirrors
    `requests.PreparedRequest.prepare_url`: ASCII hosts lowercased and
    passed through, non-ASCII hosts via `idna.encode(host, uts46=True)`
    — the `idna` package, NOT the stdlib `"idna"` codec, and never
    `str.casefold()`. Both of those are IDNA 2003 and fold `straße` to
    `strasse` while `requests` dials `xn--strae-oqa`, so the guard would
    validate a different host from the one connected to.
    `tests/test_jsonsrc.py::test_guard_host_matches_requests_prepared_host`
    pins the agreement against a real prepared URL; keep it passing if
    `requests` is upgraded.

17. **Cell-index buffers MUST be a 64-bit dtype — never `int16`.** Grid
    columns reach 86399 and rows 43199. For a line crossing 180°,
    `xmeridian.crossBoundary` inserts break-points at both ±180, so the bbox
    spans the full grid width, `mlonbase`≈0, and bbox-relative column indices
    become the absolute columns (~86399). `np.int16` (max 32767) silently
    **wraps** those (`np.int16(86159)==20623`), so the read lands in the wrong
    ocean (~lon −94) with no error — a silent wrong-depth bug that only shows
    on cross-180 lines (cross-0 keeps indices small). This was the v0.5.4 H9
    regression: it replaced `np.append` (which auto-promotes the array to
    int64) with `np.asarray(idx1_buf, dtype=np.int16)`, copying the int16 from
    the old empty-array initialiser. Fixed in `src/zprofile.py` (use
    `np.int64`); regression test
    `tests/test_zprofile.py::test_cross_180_line_matches_equivalent_noncrossing_line`.
    **Lesson for perf refactors:** `np.append(int16_arr, python_ints)` returns
    int64 — a `dtype=` on the replacement is NOT byte-equal. Always verify a
    cross-180 line, not just cross-0, after touching the line walk.
    See `specs/bug_report_20260603.md`.

18. **Polygons are never split at a meridian** (v0.5.8).
    `src/lonframe.continuous_polygon` puts the whole polygon, holes included,
    in one frame starting in [-180, 180); `process_polygon_part` tests the
    grid centres against it, adding 360 for the side east of 180°. Do not
    reintroduce splitting or per-vertex wrapping: both lost pieces, filled
    holes and could select the complement (P1–P3). Each side still has its
    own sampling lattice, from its own bbox corner. Validity must be checked
    in the continuous frame, never on wrapped coordinates.

19. **Seam crossing means strictly opposite sides** (v0.5.8). A vertex on 0°
    or ±180° does not cross anything. Crossing points are interpolated on the
    crossing edge alone. `plan_line_cells` is the only cell walk; every mode
    uses it. A run may consist of a single vertex.

20. **`InvalidInput` is the only exception mapped to a generic 400**
    (v0.5.8 G2). Raise it, with a message we wrote, for bad input. Do not
    widen the handler to `ValueError` / `Exception`: that hides bugs and
    leaks library text. For remote sources the handler replaces the message
    with the fixed v0.5.7 body.

21. **Test geometry against `tests/oracle.py`, not against an older
    version.** Old and new agreeing proves nothing about location. Use the
    `global_grid` fixture (every cell has its own z) and place shapes at an
    ordinary longitude, 0° and 180°. The oracle accepts either neighbour of a
    grid line, so spellings must also be compared with each other
    (`tests/test_longitude_policy.py`).

22. **Do not "fix" the rounding in `gridded_arcsec()`** (v0.5.8, owner
    decision D5). For positions on a grid line (every 1/240°, which includes
    common coordinates such as all multiples of 0.05°), float noise picks the
    east / north cell in about 40 % of cases instead of the west / south one.
    This is known and kept on purpose: both cells are equally near, and a
    uniform rule would change z for more than half of the point queries at
    0.1° positions. Changing it is a separate migration. Evidence is in the
    spec.

23. **Longitude policy lives in `src/lonmath.py`** (v0.5.8).
    * Moving a longitude by 360° goes through `shift_lon` / `wrap_lon`, never
      a bare `lon - 360`: rounding to 12 decimals restores the bits of the
      signed spelling, which is what makes signed and 0–360 input agree.
      Never round a longitude that is not moved.
    * `TOL_DEG` (2e-12°) is only for "centre on a polygon edge" and "exactly
      180°". It must not become a snapping distance.
    * `lon_step` alone decides which way an edge goes, for lines and polygons.
      It needs the numbers as written: **do not wrap before it**. Between the
      0° and 180° meridians the spelling is the caller's intent (180 → 360 is
      west, 180 → 0 is east); other edges of exactly 180° pass 180°. Decision
      table: spec, D3.
    * +180 is the last column, -180 the first (D4).
    * With at most 12 decimals both spellings give the same bits. Known
      exceptions to signed / unsigned equality: edges of exactly 180°, the
      ±180 column, and longitudes with more decimals where a tie is decided:
      a vertex or sampled position on a grid line, an edge of exactly 45°
      (D5), or the lattice limit in gotcha 26. Accepted by the owner.

24. **`distance` describes the rows returned** (v0.5.8): WGS84 km from the
    previous row, first row 0, computed by `_pairwise_km` from the finished
    coordinates before `truncate` / `lon360`. Never accumulate it inside the
    walk, never bridge two components, never compute it for `zonly`. Use
    `Geod.line_lengths`; `Geod.inv` on one-element arrays is deprecated.

25. **OpenAPI texts are layered** (`src/api_docs.py`): APIverse searches
    them, so keep info and parameters short; conventions go to the operation
    description, status codes to the responses, details to README. Path,
    `operationId` and parameters are public.

26. **The origin of the polygon sampling lattice is a policy** (v0.5.8 round
    3): on each side of 180° the first row / column whose centre is at most a
    quarter cell before the bbox, with `TOL_DEG` so that a centre exactly on
    that limit is always included. Dropping the tolerance looks harmless at
    `sample=1` and shifts every returned cell at `sample=5`. D5 (gotcha 22)
    is about single positions and does not apply here. Test with
    `tests/test_sampling_lattice.py`, always with `sample` > 1. Where an edge
    crosses 180° the limit is computed, so inputs of any precision can reach
    it. Known limit (`xfail` there): more than 12 decimals, a steep edge and
    a crossing exactly on the limit. Do not raise `TOL_DEG` to hide it.

27. **Never verify answers as sets of coordinates.** That hides wrong z,
    repeated rows, order, `lineid` and missing columns; an earlier version of
    `verify_geometry_v058.py` passed such data. Use its `judge`, accept a
    difference only where the request explains it, and give the judge a
    negative test for every new exception. **Nor prepare the input for the
    code under test**: the script once wrapped 0-360 longitudes itself, as
    the v0.5.7 endpoint did, and so never showed the new answers. Send what a
    client sends, and check against `/gebco` with `TestClient`. **A known
    cause does not excuse the rest of the answer**: first check that both
    answers are right on their own (`sampling_problems`), then name the cause.
    Test a judge by corrupting every row, not one.

28. **Temporaries must not grow with edges x lattice lines.** A valid polygon
    can have thousands of edges that each span the bbox, and the cell cap does
    not limit them. `centres_on_rings` walks edges in groups for this reason.

## How to add a new GEBCO release (recipe)

Used for 2026; reuse for 2027+.

1. Branch from `main`: `git checkout -b gebco_YYYY_api`.
2. Download `GEBCO_YYYY_sub_ice.zip` from CEDA → unzip to
   `data_src/GEBCO_YYYY/GEBCO_YYYY_sub_ice.nc`.
3. In `dev2026/` (or copy to `devYYYY/`), update the source/dest paths in
   `scripts/convert_incremental.py` invocations.
4. Convert with `--codec blosc` (not zlib — see gotcha 1):
   `uv run python scripts/convert_incremental.py <src.nc> <dst.zarr> --codec blosc`
5. Verify:
   * `verify_against_netcdf.py` — Zarr byte-for-byte equals NetCDF (≥100k pts).
   * `verify_api_vs_netcdf.py` — `zprofile()` returns the same z values.
   * `compare_old_new_api.py` — distribution of |Δ| vs previous year. Set
     `--pass-threshold` based on expected geophysical change.
   * `benchmark_old_new_api.py` — new API median latency ≤ old × 1.1.
   * `verify_polygon_meridian.py` — polygon MASK consistency (full-res) +
     cross-meridian line breakpoint regression.
   * `verify_polyhandler_endpoint.py` — real `polyhandler()` with the
     production `sample=5` default. Requires polars in the dev2026 venv
     (`uv sync` handles it on macOS/Linux).
   * `uv run --group dev pytest tests/` — v0.5.3 unit test suite
     covering `src/modes`, `src/validation`, `src/jsonsrc`, `src/logger`,
     `src/xmeridian`, `src/zprofile`, `src/polyhandler`, plus bbox-guard
     trip tests.
6. Update `gebco_app.py`: `lifespan` path, OpenAPI description (new DOI), and
   the endpoint summary string. Three string edits.
7. Bump version in `change_log.md`.
8. Re-record verification numbers in `dev2026/TESTING.md` (or
   `devYYYY/TESTING.md`).
9. On Mac: clean leftover `.partial` files, rename `_blosc.zarr` → canonical
   name if you went through the sandbox flow.

## API contract (don't break these silently)

* `/gebco?lon=L1,L2,…&lat=L1,L2,…[&mode=…][&sample=N][&jsonsrc=…]`
* Default response keys: `longitude`, `latitude`, `z`, `distance`.
  `z` is int (metres, negative = depth). `distance` is float (km).
* `mode=point` returns only the input endpoints (no interpolation).
* `mode=row` returns records instead of column-per-key.
* `mode=zonly` drops `distance`.
* `mode=lon360` reports longitude in [0, 360].
* `sample` applies to polygons only (default 5); lines and points use 1.
* `jsonsrc` accepts inline `{"longitude": [...], "latitude": [...]}` or any
  inline GeoJSON geometry / `Feature` / `FeatureCollection`. Remote URLs are
  off by default (`GEBCO_JSONSRC_ALLOW_REMOTE`).
* Longitude input: arrays and `lon`/`lat` are [-180, 180], or [0, 360] with
  `lon360`; GeoJSON accepts [-360, 360] in any mode. Edges take the shorter
  way around; for exactly 180° see gotcha 23.
* `distance` is the WGS84 km from the previous row; first row 0, null for
  polygons, absent with `zonly`.
* Components of a `MultiPolygon` and features are independent: order and
  `lineid` are kept, and overlapping parts repeat cells. No de-duplication.
* A polygon cell is returned when its centre is strictly inside. Holes are
  excluded. Unclosed rings are closed. Invalid topology is a 400.
* Lines always carry `lineid` in GeoJSON mode; polygons only with
  `mode=lineid`, except in a collection mixed with lines.
* Errors are `{"Error": message}`: 400 invalid input, 413 over a size cap
  (caps apply before `sample`). Remote-disabled has its own fixed 400 text.
* `decode_cf=False` everywhere on read — z is raw int16 from the grid. Don't
  let xarray rescale or fillna; the production code assumes raw integers.

## Current deploy reality (VM34 + VM37, deployed 2026-12-29)

v0.5.8 is in production on both VMs. Source: Codex deployment verification over
SSH, and the operator's confirmation of the cache cleanup. Full record:
`dev2026/TESTING.md`, Phase O.

| | VM37 | VM34 |
|---|---|---|
| Host | `api.odb.ntu.edu.tw` | `ecodata.odb.ntu.edu.tw` |
| Access | public | restricted by its NGINX allowlist |
| Branch and commit | `main`, `c18c6e9` | `main`, `c18c6e9` |
| Python / Polars / Shapely | 3.11.14 / 1.26.0 / 2.0.7 | 3.11.15 / 1.26.0 / 2.0.7 |
| Before (rollback reference) | `gebco_2026_perf_v054`, `865a794` | the same |

* **`c18c6e9` remains the deployed revision until someone deploys a newer
  one.** Later commits on `main` that change only documents or tools need no
  deployment.
* evidence for the revision: repo `HEAD`, the live process cwd/executable and
  API behaviour, not `pm2 describe` (see the PM2 caveat below).
* checkout: `/home/odbadmin/python/gebco`
* last known reboot: `2026-12-11`, both VMs.
* runtime: root `.venv` built by `uv sync --python 3.11`, two Gunicorn
  workers on `127.0.0.1:8013` (HTTPS). The v0.5.8 deployment kept the existing
  `.venv`, because no dependency had changed; see `dev2026/README.md` for when
  that is allowed.
* polygon dependency: installed post-sync via
  `./scripts/install_polars_variant.sh auto`
* process manager: `pm2`
* launcher: `conf/ecosystem.config.js` using `/bin/bash -lc` to invoke
  `./.venv/bin/gunicorn ... --keyfile conf/privkey.pem --certfile conf/fullchain.pem`
* env (audited `2026-12-24`):
  * VM37 (`api.odb`): `API_SERVERS=https://api.odb.ntu.edu.tw`
  * VM34 (`ecodata`): `API_SERVERS=https://ecodata.odb.ntu.edu.tw`
  * both: `API_VERSION=1.1.0`, `GEBCO_LOG_SAMPLE_RATE=0`
  * neither `.env` sets `GEBCO_JSONSRC_ALLOW_REMOTE`, so both VMs run on the
    v0.5.7 default: **remote `jsonsrc` URL fetching is OFF** (see below)
  * both use the branch default `GEBCO_MAX_POLYGON_CELLS=50000000` (`5e7`);
    the `2026-12-24` audit found no override in either `.env`, PM2 environment,
    or the running GEBCO process environment. The former VM34 `2e9` override
    is no longer active.

Quick verification command on either VM:

```bash
"$HOME/.npm-global/lib/node_modules/pm2/bin/pm2" describe gebco | egrep 'exec cwd|script path|script args|revision|branch'
```

Expected signals for the current deployment:

* `exec cwd` points at `/home/odbadmin/python/gebco`
* `script args` contains `./.venv/bin/gunicorn`
* `branch` is `main`
* point smoke:
  `curl -sk --get 'https://127.0.0.1:8013/gebco' --data-urlencode 'lon=122.36' --data-urlencode 'lat=25.02' --data-urlencode 'mode=point'`
  returns `z=-1173`
* near-cap line smoke:
  `curl -sk --get 'https://127.0.0.1:8013/gebco' --data-urlencode 'lon=-155,-143,-131,-118,-105,-92' --data-urlencode 'lat=-30,-18,-6,6,18,28' --data-urlencode 'mode=zonly'`
  returns `200`

### Remote `jsonsrc` is off in production (v0.5.7)

Since v0.5.7 `GEBCO_JSONSRC_ALLOW_REMOTE` defaults to **false** and only an
explicit, case-insensitive `true` turns it on (`src/config._explicit_true_env`).
Neither VM's `.env` sets it, so remote URL fetching is disabled on both.
The read-only audit on `2026-12-24` confirmed, from outside, on both VMs:

* `jsonsrc=http://127.0.0.1/` → HTTP `400`,
  `{"Error":"remote jsonsrc is disabled (GEBCO_JSONSRC_ALLOW_REMOTE=false)"}`
* point query → HTTP `200`, `z=-1173`

Both were checked again when v0.5.8 was deployed (`2026-12-29`), VM34 through
its own NGINX.

**Inline JSON and GeoJSON are unaffected by this switch** — they never touch
the URL path. Inline JSON and a small Polygon were both exercised on the
deployment day, `2026-09-22` (the PM2 deployment records show VM37 started at
15:41 UTC and VM34 at 15:42 UTC). Note the public body above is the
*remote-disabled* message,
which is a deployment constant and deliberately distinct from the fixed
`{"Error":"jsonsrc could not be retrieved"}` returned once remote fetching is
enabled; see invariant 15 and the remediation spec for why that is not an
oracle.

### VM34 PM2 metadata caveat (maintenance only — do not "fix" it)

On VM34, `pm2 describe gebco` can report a stale `revision`: at the
`2026-12-24` audit it showed `ad4179c` while `865a794` was running. What it
shows now was not recorded. VM34 also runs PM2 daemon `6.0.14` against a local
CLI `5.3.0` (unchanged by the v0.5.8 deployment) and has shown a "process list
unsynchronized" warning.

**Do not run `pm2 update` or `pm2 save` to tidy this.** Both would restart or
rewrite the saved process list on a live public VM. This is recorded as a
known maintenance caveat to schedule deliberately, not a deployment fault.
When auditing, trust repo `HEAD` + process cwd/executable + API behaviour over
`pm2 describe` revision fields.

### VM34 NGINX allowlist

VM34's `/gebco` location sits behind an internal/explicit-IP allowlist in
NGINX. The configuration was not changed by this work. Expect public probes
of `ecodata` to be filtered there before they reach gunicorn.

**Stale-runtime detection (not a supported deployment).** If you see
`.stage_v051`, `.stage_v054` or `.stage_v055` in `exec cwd`, you're looking at
a historical staging checkout. If you still see `/home/odbadmin/.pyenv/.../gunicorn`,
you're looking at a stale legacy process and **not** the intended
deployment — the supported runtime is always `./.venv/bin/gunicorn` from the
root `uv` env. This exact mismatch caused the first false-negative
`Q4 lon360` diagnosis during the VM34 rollout. Use it to *identify* a stale
process; do not remove `pyenv` itself from the VM, it is an unrelated
interpreter manager.

**Unused historical staging directories.** VM37 still has untracked
`.stage_v051/` and `.stage_v054/`; VM34 still has `.stage_v055/`. The
`2026-12-24` audit confirmed none of them is the serving cwd, and v0.5.8 was
deployed from the repo root on both VMs. They are historical leftovers, **not** in use and **not**
scheduled for deletion by this work; leave them in place.

### Authentication and credentials

* Log in with SSH keys, through the aliases `ssh vm37` and `ssh vm34`.
* Never store an SSH or sudo password in the repository, `.env.setup`, a
  script or a document. Never pass one on a command line or in the
  environment, and do not use `expect` or `sshpass`.
* Where sudo is needed, an authorised person types the password in a terminal.
  An agent prepares the command and stops there.
* `**/admin` stays in `.gitignore`. Do not read credential files, and do not
  ask for them.

### Cache invalidation after a deployment

NGINX caches successful `/gebco` responses for 10 days, in a directory
(`/tmp/nginx-api-cache`) that **other APIs share**. The key is
`$http_host$request_uri`.

* When cell selection, sampling or distances change, old responses are wrong
  even though the dataset is the same. Invalidate them as part of the
  deployment, for exactly the same URLs that clients used before.
* `Cache-Control: no-cache` refreshes one URL. A `BYPASS` says nothing about
  other cached queries.
* A `HIT` does not say how old an answer is. Compare the content.
* Never empty the directory. Remove only GEBCO responses older than the
  switch, with `scripts/purge_gebco_cache.py` (usage: `dev2026/README.md`,
  "Purge old GEBCO responses"). It touches nothing it cannot identify; keep it
  that way: no `--all`, no option for the directory or the host.
* The tool accepts a fixed list of endpoints, never a prefix. The cache key is
  the address before NGINX normalises it, so `/gebco/../argo` belongs to
  another API. **A new endpoint must be added to `PATHS` in the tool.**
* After a rollback, purge again: the cache then holds the newer answers.

## Where to ask "what did the last agent do?"

* `change_log.md` for one-line summaries of each release.
* `dev2026/TESTING.md` for the most recent verification run (timestamps,
  exact commands, key numbers). Reproduce by running the same commands.
* `dev2026/README.md` for tooling layout and how-to.
* Git log on `gebco_YYYY_api` branches for fine-grained history.
