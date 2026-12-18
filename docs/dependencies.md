# Dependency policy

Why this matters: the repository is under the PolyForm Noncommercial licence now and may move to Apache-2.0 later. Dependencies must allow both — and must not leak copyleft or non-commercial terms into the code.

## Licences

| Category | Licences | Rule |
|---|---|---|
| Allowed | MIT, BSD-2/3-Clause, 0BSD, Apache-2.0, ISC, PSF/Python, Matplotlib licence, Zlib, CC0, Unlicense | Use freely; keep their notices (generated `THIRD_PARTY_LICENSES` when distributing) |
| Allowed with care | MPL-2.0 | Fine as an unmodified dependency; changes to MPL files must stay MPL |
| Human approval | LGPL-2.1/3.0 | Only as an unmodified, dynamically loaded library; never vendored or modified |
| Not allowed | GPL-2.0/3.0, AGPL, SSPL, BUSL, Commons Clause, Elastic, PolyForm Noncommercial, CC BY-NC/ND, "research/academic use only" | Copyleft conflicts with a noncommercial licence; non-commercial or source-available terms block a later Apache-2.0 release and commercial use |
| Unknown / custom | anything else | Not allowed until reviewed and added to the exceptions table below |

Private repository today does not relax these rules: the code is planned to be shown and possibly published, so the dependency choices must survive that.

## Planned stack (checked against PyPI metadata, December 2026)

| Package | Licence | Status |
|---|---|---|
| polars | MIT | allowed |
| fastexcel | MIT | allowed (reads Energiavirasto / Suomen Uusiutuvat XLSX for the wind registry, M1) |
| pyarrow | Apache-2.0 | allowed |
| duckdb | MIT | allowed |
| httpx | BSD-3-Clause | allowed |
| pydantic | MIT | allowed |
| typer | MIT | allowed |
| PyYAML | MIT | allowed (reads `config/*.yaml`) |
| python-dotenv | BSD-3-Clause | allowed (reads `.env`) |
| tzdata | Apache-2.0 | allowed (time-zone database for `zoneinfo`, e.g. Europe/Helsinki on systems without one) |
| hatchling | MIT | allowed (build backend only, not a runtime dependency) |
| certifi (via httpx) | MPL-2.0 | allowed with care: unmodified, transitive |
| vcrpy (via pytest-recording) | MIT | allowed (dev only) |
| numpy | BSD-3-Clause and other permissive | allowed |
| scipy | BSD | allowed |
| xarray | Apache-2.0 | allowed |
| eccodes, cfgrib, pdbufr | Apache-2.0 | allowed (eccodes needs the ecCodes C library, also Apache-2.0) |
| ecmwf-opendata | Apache-2.0 | allowed |
| cdsapi | Apache-2.0 | allowed |
| eumdac | MIT | allowed; direct dependency since M6 (AMV plugin). Pulls requests (Apache-2.0), urllib3 and charset-normalizer (MIT) and paho-mqtt (dual EPL-2.0 OR BSD-3-Clause: we use it under BSD-3-Clause; it is only needed for eumdac's push notifications, which we do not use) |
| entsoe-py | MIT | allowed |
| fastapi | MIT | allowed (local API, M6); pulls starlette (BSD-3-Clause) and opentelemetry-api (Apache-2.0) |
| uvicorn | BSD-3-Clause | allowed (serves the API on 127.0.0.1) |
| uPlot | MIT | allowed (charting library, vendored under `src/tuulivahti/web/vendor/` with its licence file; M6 task 7.1) |
| opencv-python-headless | Apache-2.0 (wheels bundle FFmpeg, LGPL) | allowed: we use the wheel unmodified and do not redistribute it |
| scikit-learn | BSD-3-Clause | allowed (M8 imbalance-direction models) |
| lightgbm | MIT | allowed |
| torch | BSD-3/Apache-2.0 family | allowed (only if a neural model is adopted) |
| matplotlib | Matplotlib licence (PSF-based) | allowed (figures) |
| pytest, ruff, respx, pytest-recording, pip-audit | MIT / BSD-3-Clause | allowed (dev only) |
| **fmiopendata** | **GPL-3.0+** | **not allowed** — use direct WFS requests with httpx and eccodes |
| **satpy** | **GPL-3.0+** | **not allowed in the repository** — own FCI reader with xarray/netCDF4 + pyproj (see M2 design D5); may be used locally, outside the repository, to cross-check our reader |
| pyresample | LGPL-3.0+ | needs approval; prefer pyproj + scipy (KD-tree) for regridding |
| netCDF4, h5netcdf | MIT, BSD | allowed (FCI L1c files are netCDF) |
| pyproj | MIT | allowed (geostationary projection, geolocation) |
| pysteps | BSD-3-Clause | allowed — candidate for optical flow (Lucas–Kanade, VET, DARTS) |
| metpy, cartopy, pyorbital, pyspectral | BSD-3 / Apache-2.0 | allowed |

## Where the policy actually costs effort

Almost nowhere: the scientific Python stack is overwhelmingly permissive. The one real cost is satellite imagery: the standard reader (satpy) is GPL. Writing a thin FCI reader — netCDF chunks, fixed-grid geolocation with pyproj, radiance-to-brightness-temperature calibration from coefficients in the file, cropping to the box — is estimated at 2–4 days including tests. AMVs are unaffected (BUFR via pdbufr/eccodes, Apache-2.0).

## Data and models

Data licences are separate from code licences and do not change the code's licence: Fingrid, FMI, ECMWF Open Data and EUMETSAT AMVs are CC BY 4.0 (attribution); ERA5 under the Copernicus licence; ENTSO-E, eSett and Nord Pool UMM under their terms (V9). Pretrained models or datasets with non-commercial terms are not allowed.

## Other rules

- **Pin and lock.** Exact versions with hashes in the committed `requirements.lock`; CI installs only from it (`pip install --require-hashes -r requirements.lock`). Upgrades happen in dedicated pull requests: `uv pip compile pyproject.toml --extra dev --universal --python-version 3.12 --generate-hashes -o requirements.lock`.
- **Checked in CI.** `python tools/licence_check.py` fails on any installed package that is denied, unknown, or LGPL without an approved row in the exceptions table below (a row marked "pending" does not count); `pip-audit` fails on known vulnerabilities.
- **Security.** `pip-audit` in CI; Dependabot or equivalent alerts enabled.
- **Fewer is better.** Prefer the standard library or an existing dependency over a new package for small tasks (e.g. a WFS request needs httpx, not a client library).
- **Maintained.** Avoid packages without releases or activity for two years unless there is no alternative.
- **No copied code.** Do not paste code from other repositories, Stack Overflow or memory of known projects without checking its licence and recording it.

## Reviewed exceptions

| Package | Licence | Why allowed | Approved by / date |
|---|---|---|---|
| pillow (via matplotlib, dev only) | MIT-CMU (HPND-style, permissive) | Not on the allowlist but permissive and MIT-like; needed by matplotlib for the figure generator (M0 task 1b.4) | Approved by the maintainer (2026-12-02) |
| eccodeslib (via eccodes) | Apache-2.0 (bundled `LICENSE`; the wheel metadata declares no licence) | The binary build of the ecCodes C library that the policy already allows (see the stack table); needed to decode GRIB (ECMWF) and BUFR (EUMETSAT AMV) | Verified from the bundled LICENSE file (2026-12-02); covered by the existing eccodes entry |
| eckitlib (via eccodeslib) | Apache-2.0 (bundled `LICENSE`; the wheel metadata declares no licence) | ECMWF's eckit library that eccodeslib links against | Verified from the bundled LICENSE file (2026-12-02) |
