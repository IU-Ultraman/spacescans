# Changelog

The Python package (`spacescans` on PyPI) and the R package in `r/` share version numbers and
release tags. R-specific changes are listed in more detail in `r/NEWS.md`. Versions before 0.3.0
have no changelog; see the git tags `v0.2.0` to `v0.2.7`.

## 0.3.9 (2026-12-14)

### Changed

- The catalog links later years of five sources. Each was linked for 2013–2019; the years now
  end where the provider's product, or the data in hand, ends:

  | Source | Years linked | What a data directory needs |
  | --- | --- | --- |
  | EPA FAQSD Air Quality | 2013–2022 | three more yearly archives from the project mirror (2.8 GB, 10.3 GB unpacked) |
  | ACAG PM2.5 Composition | 2013–2023, the last year of V5.NA.05 | 1,664 more files from ACAG's archive (16.8 GB) |
  | TEMIS UV Exposure | 2013–2025 | 8,768 more daily files from KNMI (27.7 GB) |
  | VIIRS Nighttime Lights | 2013–2021, the last year of VNL v2.1 | the 2020 and 2021 files, downloaded by hand (11.6 GB each) |
  | Neighborhood Deprivation Index | 2012–2022 | nothing: the index file already held these years |

  The linked values of 2013–2019 are unchanged. FAQSD's 2020–2022 are EPA's files on 2010 census
  tracts (`*_2010_census`; its default files for those years are on 2020 tracts), kept on the
  mirror under the names of the earlier years, so every FAQSD year is linked on the same tracts.
  The Neighborhood Deprivation Index was linked for 2013–2019 although its catalog entry said
  2012–2022 and its file held every year: an episode in 2012 or 2020–2022 came back empty. The
  products that continue these series in another version (ACAG V6.NA.01, VNL v2.2) are not
  linked: they change the values of the earlier years as well.

  **After upgrading**, a data directory with the 2013–2019 files is incomplete for FAQSD, ACAG,
  TEMIS and VIIRS, and `link()` refuses those sources ("data not ready") until the later years
  are there. `spacescans data fetch faqsd acag temis --accept-terms acag-v5na05 --accept-terms
  knmi-temis` adds what is missing and keeps the files in place; the two VIIRS files are a manual
  download, as before (`spacescans data status vnl` prints the steps). A FAQSD folder filled by
  hand from EPA, without the mirror's receipts, fetches all ten archives (9.3 GB), since the
  layout is checked per dataset; placing the 2020–2022 files by hand avoids that.

- A linkage step reads only the years that the cohort's episodes overlap. The templates list
  every year of the catalog, and the VIIRS, ACAG and FAQSD steps loaded all of them, whatever the
  cohort's dates; adding years to the catalog would have slowed every run. A year no episode
  touches matches nothing in the date join, so the linked values are the same. (TEMIS already
  read by the cohort's date range.)

- The FAQSD reader finds the yearly files of the linked years in the folder (`time.years` of the
  configuration; every year on disk when the configuration names none). It held a list of the
  2013–2019 file names, so a later year's files were never opened.

- TEMIS: years added to the raw archive after the first conversion to parquet are converted by
  the next run, for the bounding box the archive was made with (the linked years only). Until
  now a converted archive was never extended, and a run touching a newer year fell back to
  reading the daily HDF4 files. `temis_convert` run again over an archive keeps the manifest's
  record of the files converted earlier.

## 0.3.8 (2026-12-14)

### Added

- A weekly check that the data providers and the project mirror still serve the catalog's data
  (`tools/provider_check.py`, run by `.github/workflows/provider-check.yml` on Mondays). It lists
  the files `spacescans data fetch` downloads from ACAG and KNMI TEMIS, compares the listing
  with the count the layout needs, and reads the first bytes of a sample (every file
  when there are at most 30, otherwise one per folder) against each dataset's file signature, so
  an error page served with HTTP 200 fails; it reads one TIGER/Line county road file per catalog
  year, opens every dataset's source and terms page, and runs the mirror check on every
  mirrored artifact. A failure opens one issue labelled `provider-check`, later failures comment
  on it, and the first run that passes closes it. Run against the 0.3.6 manifest it fails on the
  ACAG Box shares (HTTP 404), the breakage that 0.3.7 fixed. It does not look for newer years.

### Changed

- EPA FAQSD Air Quality downloads from the project mirror. `spacescans data fetch --dataset faqsd`
  (R: `ss_fetch("faqsd")`) fetches seven yearly archives for 2013–2019 (6.6 GB), each resumable
  and checked against its published sha256, and unpacks them under the names EPA publishes
  (23.3 GB), instead of 14 files from EPA's server, which streams at about 0.25 MB/s and cannot
  resume. The files and the linked values are unchanged: each archive holds EPA's two files of
  its year, byte for byte, and a small MANIFEST file with their sources and checksums. No terms
  need accepting; `--accept-terms epa-faqsd` is still accepted, so earlier commands run
  unchanged. FAQSD data already in place, for example from EPA through 0.3.7, is used as it is
  and not downloaded again; a data directory that lacks some of the years fetches all seven
  archives. Files downloaded from EPA by hand can still be placed with
  `spacescans data import faqsd`.

## 0.3.7 (2026-12-13)

### Fixed

- ACAG PM2.5 Composition downloads again. ACAG moved its North American archive from the four
  WashU Box shared folders, which answered HTTP 404 on 2026-12-11, to a public Amazon S3 bucket
  (`satpmdata`) linked from the V5.NA.05 page of satpm.org. `fetch` now lists the 16 biweekly
  folders there and downloads the same files: the 2,912 files of 2013–2019 have the names and
  sizes of the Box copies. `--accept-terms acag-v5na05` is unchanged.
- Catalog: NPS Soundscape Noise (`noise`) carries the year 2015 (`coverage_years` `[2015, 2015]`),
  the year the US National Park Service issued the geospatial sound model the three rasters come
  from. The entry said 2020, a value left over from an early draft that named a different
  product. The rasters, the linkage and every linked value are unchanged, because a
  time-invariant source is not filtered by year; `catalog.coverage()` and `ss_coverage()` now
  report 2015 for it. The worked examples were run again on 0.3.7: 17 of 17 checks in Python
  and in R, every linked table under `examples/outputs/` byte-identical to the 0.3.6 run, and
  the R coverage table now printing 2015.

### Added

- Download method `s3` in the data manifest: the files directly in each listed folder
  (`prefixes`, with vars) of a public S3 bucket (`base`), listed with ListObjectsV2
  (`delimiter=/`, paged) and routed by the dataset's `import` rules. Objects are fetched with
  Range, so an interrupted file resumes. A folder with no files, or a bucket that answers 403 or
  404, is a `DataMissingError` before anything is downloaded.

### Changed

- The ACAG licence, redistribution note and terms record (`acag-v5na05`) follow the provider's
  statement that "Sat PM₂.₅ data V5.NA.05/V5.NA.05.02 are licensed under CC BY 4.0": use and
  redistribution with attribution. The project still does not mirror ACAG.

## 0.3.6 (2026-11-30)

### Added

- Exposure windows. `orchestrate.link(..., windows=)` takes a table (or a CSV or Parquet path)
  with `pid`, `window`, `startDate` and `endDate`, one row per participant and window, and
  returns one row per window row: `pid`, `window` and the variables, each the participant-level
  mean over the days of the participant's location episodes inside the window. Windows of one
  participant may overlap; a window without a location episode, or with an id that is not in the
  cohort, keeps its row with missing values and is counted in a warning. Linkage rates count
  windows (`coverage` columns `variable`, `experiment`, `windows`, `with_value`, `pct`,
  `participants`, `episodes`), and `LinkResult.windows` (also `provenance["windows"]`) holds the
  counts of the cut. The new module `spacescans.windows` has `validate()`, `read_table()`,
  `expand()` (cuts the location episodes to the windows and gives each window row a key in place
  of the participant id), `collapse()` (keys a participant-level table back to `pid` and
  `window`) and `describe()`; no linkage step changes, so a windows link equals one
  participant-level link per window. Problems in a windows table are a `WindowsError` (a
  `CohortError`) naming row numbers, never values. `capabilities()["flags"]["windows"]` is true.
- The bridge's `link` takes `windows` (the path of a `.parquet` or `.csv` table) and reports
  `windows` (the counts) in its value; `ss_link()` in R takes `windows` (a data frame or a file).
- `examples/link_example.py` and `examples/link_example.R` end with an exposure-windows section
  (S2.6, S3.6) whose values are recomputed by hand from the location-episode values.

### Changed

- The `spacescans-custom-datasets` skill (not part of the installed package) runs the checks of a
  first linkage on a synthetic or test cohort, never on the participants' real locations, because an
  agent backed by a remote model sends what it reads to that model; the user links the real cohort
  afterwards. Its text no longer says that a dataset's ontology concept places or files the dataset
  in the catalog: the concept is kept in the dataset's record and shown on its detail page.
- CI runs `R CMD check` and the Apple-silicon geo job on macOS 15, the oldest macOS image GitHub
  hosts since it retired the macOS 14 image in November 2026. The R package still supports macOS
  14 or later; that floor is no longer run in CI.

## 0.3.5 (2026-11-04)

### Added

- Ontology concepts for registered datasets. `custom.register()` and `custom.update_dataset()`
  accept `metadata={"ontology_id": ...}`, the concept of the Spatial and Contextual Exposome
  Ontology the dataset belongs to, recorded as catalog variables record theirs,
  and an `ontology_id` per variable for datasets whose variables measure different things (a
  variable without one takes the dataset's). Unknown ids are refused with the closest concepts
  named. The record gains `ontology_id`; a registered dataset's definition carries it as the
  catalog field `ontology_id` (kept by `custom.catalog_entry()`) and each variable's concept
  in `value_ontology_ids`. Datasets registered without concepts are unchanged.
- `spacescans.catalog.concepts()`, `concept()`, `search_concepts()` and `ontology_source()`:
  the 208 concepts of the ontology's exposome branch, bundled as `catalog/ontology.json`
  (generated from spacescans-web's ontology files by `tools/build_ontology_index.py`), so
  that concepts can be found and checked offline. Bridge command `concepts`; R
  `ss_concepts()`, and `ontology_id` in `ss_register_dataset()`, `ss_update_dataset()` and
  the `variables` data frame.

- `examples/`: a worked example in Python and in R (`link_example.py`, `link_example.R`) that
  links a synthetic cohort to a catalog source at both output levels, registers a county table
  and a set of point features and links them by name, then checks every result independently;
  `examples/outputs/` holds what the last run wrote.
- `benchmarks/`: the synthetic cohort of 100,000 location episodes and its seeded generator, the
  script that times each catalog source in the spacescans-web backend container, the runs on a
  server node with four worker processes, and the scripts that summarise them into a
  per-source table. Neither folder is part of the installed package.
- `skills/spacescans-custom-datasets/SKILL.md`: an agent skill (Agent Skills format, usable from
  Claude Code, Codex and other agents) that prepares a user's own exposure dataset for
  `custom.register()`: shapes, metadata, validation messages, coverage and spot checks, and why
  prepared files rather than linkage outputs are what to compare. Not part of the installed
  package.

### Fixed

- R package tests (the package is unchanged): the test of `ss_data_dir()` is skipped on Windows,
  like the other tests of POSIX paths, because the package's path helper treats only paths that
  begin with `/` as absolute. In the R-universe checks of 0.3.4 Linux and macOS passed and
  Windows failed this one test. (The 0.3.3 log showed only the last 1,000 lines of test output,
  so this failure was not visible among its 103.)

### Changed

- The `spacescans-custom-datasets` skill gathers the metadata the catalog needs: a checklist of
  fields with where each is usually found, filled from the files and the documentation at hand,
  then the provider's own pages when the agent can reach the web, then an interview of the user,
  one question at a time with a recommended answer; and it chooses the ontology concepts of the
  dataset and its variables by stated rules (the most specific concept that describes the
  measure, the nearest broader concept when the ontology has none, never an invented id).
- The `spacescans-custom-datasets` skill says that `catalog.concepts()` is a mapping from id to
  concept, that a registered record keeps its metadata as attributes, and how `link()` reaches a
  registry other than the default: the second feasibility check (2026-11-04) saw agents trip on all
  three.
- The `spacescans-custom-datasets` skill documents three things a feasibility check on held-out datasets (ACAG biweekly NetCDF, County Health Rankings county tables, EPA TRI facility points; 2026-10-29) showed it lacked: converting NetCDF/HDF/BIL rasters to GeoTIFF, passing biweekly periods as `{path: (start, end)}` when file names carry day-of-year ranges, and the data directory `link()` needs even for custom-only runs.

## 0.3.4 (2026-10-27)

### Changed

- Python 3.14 is in the CI matrix and in the classifiers. Nothing in the package changed for
  it: the base suite passed on 3.14 before it was added.

### Fixed

- R package tests (the package itself is unchanged). One test expected `/bin/sh` back
  unchanged from the interpreter lookup, which canonicalises the directory: on a Linux with a
  merged `/usr` (current Ubuntu) that is `/usr/bin/sh`, and the test failed. It now uses a file
  of its own. The tests that need a POSIX shell, 0700 permissions or POSIX paths are skipped on
  Windows, which is not a supported platform. Seen in the R-universe checks of 0.3.3: macOS
  passed, Linux failed that one test, Windows failed 103.

## 0.3.3 (2026-10-27)

### Fixed

- **Interrupting the bridge on Python 3.13 and later.** A SIGINT or SIGTERM that reached the
  bridge while it waited for its worker thread could, rarely, leave the lock of a
  `threading.Event` held, which CPython 3.13 and later allow. `link` then never exited: R
  stopped it only after `spacescans.interrupt_grace` (10 s), and a bridge whose R session had
  died stayed behind. Any command could also report the interrupt as a `RuntimeError` instead
  of `interrupted`. The bridge now keeps what the signal handler raises and raises it itself
  once it has stopped waiting; after an interrupt it ignores further SIGINT and SIGTERM until
  it has written the result.

## 0.3.2 (2026-10-26)

`workers` now covers Step 1 of every catalog source. Results and cache keys are unchanged; the
default is still one process.

### Added

- **`workers` for the raster, line and point sources.** Each item below gets worker processes;
  its own output is identical whatever the number of workers.
  - The raster weights (`grid_weights`), the Step 1 of NPS Soundscape Noise, VIIRS Nighttime
    Lights, TEMIS UV Exposure, ACAG and custom grids, by chunk of 5,000 buffers. The chunks are
    those of one process.
  - The nearest-feature distances of NHD Bluespace (`nhd_proximity`), by 0.5° tile.
  - The road distances of TIGER Road Distance (`tiger_proximity`), by year.
  - TEMIS's HDF4 reader, by batch of 50 days. It runs only when no converted (parquet) copy
    covers the request; the parquet path is unchanged.
- With the polygon overlap of 0.3.1, Step 1 of all 11 catalog sources now uses the workers. At
  100,000 episodes on an Apple M4 Pro, four workers ran Step 1 of noise, VIIRS, NHD and TIGER
  2.8 to 3.4 times faster than one process (`docs/workers.md`).

## 0.3.1 (2026-10-25)

Worker processes for the parts of a pipeline step that DuckDB does not run. Results and cache
keys are unchanged; the default is one process, as in 0.3.0.

### Added

- **`workers`: worker processes for the parts of a step that DuckDB does not run.** Set it as
  `engine.workers` in a config, `link(workers=)`, `ss_link(workers =)`, `ss_run(workers =)` or
  the bridge's `workers`. It applies to the polygon-overlap weights (`boundary_overlap_fast`:
  block groups, tracts, ZCTAs) and to the NetCDF files of ACAG (`acag_multi`). The default is
  one process, which is the behaviour of 0.3.0. The output does not depend on the number of
  workers (each worker computes whole tiles or files, and the results are combined in input
  order), so cache keys do not include it. Workers are spawned, not forked, and belong to
  the step's process group, so cancelling a run stops them too. Each worker adds memory.
  `spacescans.capabilities()["flags"]["workers"]` tells clients the option exists. On a
  100,000-episode cohort, four workers cut an initial run of the Walkability Index from 271 s
  to 87 s and of ACAG from 1,508 s to 780 s, with about 1 GB more memory
  ([docs/workers.md](docs/workers.md)).

### Changed

- `compute_overlap_weights_fast` computes each boundary's burn-order key once per call, not
  once per tile. The order is the same, and the step is a few percent faster.
- Out-of-memory hints mention `workers` alongside `threads` and `memory_limit`.

### Removed

- `compute_overlap_weights` (the slow polygon-overlap path) loses its `n_workers`,
  `chunk_size` and `resume_dir` parameters, which it never read.

## 0.3.0 (2026-10-23)

The first version meant for PyPI and the first release of the R package. It moves the
orchestration that the SPACESCANS web application used to do into the package, so the web
application, the Python API, the command line and the R package run the same code.

### Changed

- **The distribution is called `spacescans`**, like the module, the command and the
  repository. Until 0.3.0 it was `spacescans-pipeline`, which was only ever installed from
  GitHub; a `pip install "spacescans-pipeline @ git+..."` of a newer commit now fails pip's
  name check, so write `spacescans` there.
- **Participant-level output is the default.** `orchestrate.link()` returns one row per
  participant: `pid`, then each requested variable averaged over all of the participant's
  location episodes, weighted by the days that contribute a value. `output_level="episode"`
  returns one row per location episode, as before. Linkage rates are computed at the level of
  the output (share of participants, or share of episodes). The R package (`ss_link()`), the
  bridge protocol and the web application use the same default and option. YAML configs keep
  `time.output_grouping` (`patient` or `episode`); the CLI templates now state it. Overlapping
  location episodes each contribute their own days; FARA's flags and ACAG's `_nbm` columns are
  derived from the participant's means. A row with a blank `pid` belongs to no participant: the
  participant-level merge leaves it out (the web application's rule) and `link()` records the
  count in `provenance["cohort"]["rows_without_pid"]`; `cohort.validate` still refuses such rows
  before a link starts.
- **FARA Food Access** drops tracts with missing values from both the numerator and the
  denominator of the buffer-weighted mean, like every other source. Up to 0.2.7 such tracts
  stayed in the denominator, so values differ from 0.2.7 where a buffer overlaps a tract with
  missing FARA values.
- The error for an unrecognized date format no longer quotes a date from the cohort file.
- Package metadata: Python 3.13 is supported and tested; the platforms are Linux and macOS.

### Added

- `spacescans.orchestrate`: `link()` runs a whole linkage (a cohort and catalog or custom
  variables in; exposures, feature dictionary, linkage rates and provenance out), with private
  run directories that record their owner and are swept once the owner process is gone,
  spatial weights computed once per call and, with a cache directory, kept across calls,
  subprocess and in-process step
  executors, a run lock, run events and log lines, and the pre-run coverage estimate.
- Registered datasets in `spacescans.custom`: `register()`, `list_datasets()`, `get_dataset()`
  and `remove_dataset()` validate and prepare a dataset once and store it with its metadata;
  `link(custom=[...])` accepts their names or ids. Kinds: tables keyed by 2010 census tract,
  block group, ZCTA or county (time-invariant, yearly, or daily with a date column); rasters
  (time-invariant, yearly, biweekly or daily, one GeoTIFF per period on a common grid); and
  point, line or polygon features (time-invariant or yearly), linked as the distance in meters
  to the nearest feature.
- `spacescans.custom` upload checks for CSV tables and GeoTIFF rasters, dataset definitions,
  and the steps that link them, shared with the web application.
- `spacescans.catalog`: the 11 catalog variables, the feature dictionary, per-source recipes and
  templates.
- `spacescans.data` and the `spacescans data` command: the data manifest, `status`, `fetch`
  (resumable downloads from the project mirror, checked against published sha256; provider
  downloads once the user accepts the provider's terms), `verify`, `adopt`, `import`,
  `requirements`, `prepare` (the ACAG and TEMIS grid templates) and `mirror-check`.
- `spacescans.cohort`: cohort checks, date parsing and the pipeline input table.
- `spacescans.bridge` (`python -m spacescans.bridge`): a JSON-file protocol for clients in
  other processes, used by the R package; see `docs/bridge-protocol.md`.
- `python -m spacescans` and `spacescans.capabilities()`.
- The engine block of a config sets DuckDB threads, memory limit and spill directory.
- A source that runs out of memory reports how much memory it needed in measured runs
  (`docs/memory.md`).

### Fixed

- **Custom rasters** are weighted on the raster's grid, not on the valid cells of its first
  file. Before, a cell that was nodata in the first file of the first dataset on a grid was
  left out of every period, band and dataset on that grid, and the result could depend on the
  order of the datasets; now a period's nodata cells drop out of that period only. Weights
  cached by earlier versions are not reused.
- Uploaded rasters and feature files are refused when their content is a GDAL virtual format
  (VRT), whatever the file name, and GeoTIFFs open with the GTiff driver only, so an upload
  cannot make the server read other files or open network addresses.
- Feature datasets whose coordinates are not finite after reprojection are refused, and a link
  stops with an error when PROJ cannot transform a location (for example because a
  transformation grid could not be downloaded), instead of linking nothing.
- The linkage rate logged for a custom dataset divides by the cohort's participants or location
  episodes, not by the rows that reached the output.
- A biweekly series given by start dates only no longer stretches a period over a missing file:
  an inferred end is capped at the series' cadence, with a warning.
- The feature dictionary describes the NPS noise layers as existing conditions, natural
  conditions and their difference (the anthropogenic impact), and uses location wording.

### R package

- First release: `ss_install()` builds a private Python environment with uv; `ss_link()`,
  background jobs, catalog, data, coverage, custom-data and cache functions run the Python
  package through the bridge in a separate process. See `r/README.md` and `r/NEWS.md`.
- `ss_install()` also works after an install from r-universe, which records only `RemoteUrl`,
  `RemoteRef` and `RemoteSha`: it installs the Python package from that commit's source archive.

### License

- Released under the MIT License (`LICENSE`; the R package in `r/` under the same license, with
  the CRAN-form `r/LICENSE`).
