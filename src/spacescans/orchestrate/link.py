"""Link a cohort to catalog and custom variables: the whole run, as one call.

:func:`link` is what the web's dispatcher and runners do for one task, for R
(through the bridge) and other new callers (design section 2.3, contract 5.3):

1. **Check the request.** Arguments are validated; every custom definition goes
   through ``custom.check_definition(d, key=k, deep=True)`` (its files exist and
   still have the recorded sha256).
2. **Group** the variables by source (experiment) in catalog order, as the
   dispatcher does (``catalog.group``); within a source the request order is
   kept, as a runner called with ``--variables`` keeps it (``walkability,ndi``
   puts ``NatWalkInd`` before ``ndi``).
3. **Data readiness** (``data.status``) for the catalog variables and the
   boundary layers of custom polygon datasets: anything missing raises
   ``data.DataMissingError`` with the next command, before any step runs.
4. **Cohort**, converted once to ``run_dir/input.parquet``: the five cohort
   columns plus ``episode_id`` (the input row number), ``pid`` as text
   (``cohort.to_pipeline_parquet(pid_as_str=True, columns="required")``).
5. **Run** each source with :func:`~spacescans.orchestrate.run.run_source`
   (cache before render, as the web), sharing one record of finished C3 steps
   so an identical C3 step runs once per link. ``on_error="stop"`` (the
   dispatcher's rule) stops at the first failing source and skips the rest;
   ``"continue"`` runs them all. Completed sources only are merged.
6. **Merge** each source into its partial (``_merge.write_partial``'s table;
   the upload path's linkage report first), then **fan in** onto the cohort's
   participants or episodes: a column whose name is taken by ``reserved_names``
   or by an earlier source (and, at the episode level, by the cohort) gets
   ``_<experiment>_dup``. Within one source a value column an earlier variable
   already produced (two custom datasets that both call their column
   ``value``) gets ``_<variable>_dup`` instead of being dropped as the web's
   merge drops it. Every rename is reported as a ``renamed`` warning, and the
   feature dictionary lists renamed columns under their new names.

**Output level.** ``output_level="participant"`` (the default) renders every
C4 step with ``time.output_grouping: patient``: a participant's value is the
mean over all of their location episodes and source periods weighted by the
days that contribute a value (equivalently, the episode means weighted by
their contributing days), missing when no day contributes. ``exposures`` then
has one row per participant id of the cohort, in order of first appearance
(participants without any value included), columns ``pid`` and the variables'
columns in the requested order; no dates, coordinates or episode ids. A row
with a blank ``pid`` belongs to no participant: it is left out and counted (a
``rows_without_pid`` warning and ``provenance["cohort"]["rows_without_pid"]``);
``cohort.validate`` refuses such rows before a link starts, so the count is 0
unless that check is bypassed. Where location episodes of one participant
overlap in time, each episode contributes its own days: a calendar day two
episodes share counts once for each of them.
``output_level="episode"`` is the web 0.2.7 result: one row per input row,
``episode_id`` and the columns in source order. Linkage rates (``coverage``)
count the rows of the output table: participants or episodes.

**Exposure windows.** ``windows`` (a table or a file: ``pid``, ``window``,
``startDate``, ``endDate``; see :mod:`spacescans.windows`) asks for one value
per participant and window instead of one per participant: the location
episodes are cut to each window of their participant
(:func:`spacescans.windows.expand`), the cut cohort runs at the participant
level with each window row's key in place of the participant id, and the result
is keyed back (:func:`spacescans.windows.collapse`). ``exposures`` then has one
row per row of the windows table, in its order: ``pid``, ``window`` and the
variables' columns; a value is the mean over the participant's location
episodes within the window, weighted by the days that contribute a value, and
is missing for a window no location episode of its participant overlaps.
``input.parquet`` holds the cut episodes under those keys. Linkage rates count
windows.

The run directory is laid out like a web task directory (``input.parquet``,
``pipeline_configs/<step>.yaml``, ``output/<step>.parquet``) and step configs
carry the web's name suffix ``_task_<last 8 characters of the run dir name>``,
so rendered YAML and log lines read exactly like a web run's. ``link`` writes
no ``logs.jsonl`` itself: pass ``on_event=LogWriter.for_run_dir(run_dir)`` (or
``tee`` it with your own sink) for the web's log file.

Nothing here puts cohort values (ids, dates, coordinates) into events,
warnings, errors or provenance; they hold counts, row numbers, step names,
exit codes, timings and fingerprints.
"""
from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from spacescans.orchestrate.context import RunContext
from spacescans.orchestrate.events import LOG_MERGE_FAILED, Event
from spacescans.orchestrate.run import (
    RenderError,
    RunCancelled,
    StepFailed,
    StepRecord,
    clash_renames,
    partial,
    run_source,
)

if TYPE_CHECKING:
    import pandas as pd

    from spacescans.orchestrate.cache import WeightCache
    from spacescans.orchestrate.execute import Executor

__all__ = ["COHORT_FILE", "OUTPUT_LEVELS", "LinkConfigError", "LinkResult", "coverage_table",
           "link", "web_name_suffix"]

#: The pipeline input inside the run directory (the web's task file name).
COHORT_FILE = "input.parquet"
#: Where DuckDB spills in a link's steps: its default (./.tmp) of a step run with cwd = run dir.
_DUCKDB_SPILL_DIR = ".tmp"
_RUN_DIR_MODE = 0o700


class LinkConfigError(ValueError):
    """A ``link`` argument is unusable (kind ``config`` for the bridge)."""

    kind = "config"

    def __init__(self, message: str, *, hint: str | None = None,
                 details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.details = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "message": self.message, "hint": self.hint,
                "details": self.details, "type": type(self).__name__}


@dataclass
class LinkResult:
    """What :func:`link` produced (contract 5.3, plus ``partials`` and ``errors``).

    ``exposures``: at the participant level (``output_level``, the default)
    ``pid`` and the exposure columns, one row per participant in order of
    first appearance; at the episode level ``episode_id`` (0..n-1, input
    order) and the exposure columns, one row per input row. ``features``:
    feature-dictionary rows of those columns. ``coverage``: per linked
    variable, at the participant level ``variable``, ``experiment``,
    ``participants``, ``with_value``, ``pct``, ``episodes`` (``with_value``
    and ``pct`` count participants); at the episode level ``variable``,
    ``experiment``, ``episodes``, ``with_value``, ``pct``, ``patients``,
    ``patients_with_value`` (``episodes``/``with_value`` count rows).
    ``steps``: every step's :class:`~spacescans.orchestrate.run.StepRecord`.
    ``failed``/``skipped``: source (experiment) keys, as the web dispatcher
    reports them. ``warnings``: dicts with ``code`` and ``message``.
    ``provenance``: versions, fingerprints, data receipts, cache keys, engine
    settings, platform; no cohort values. ``partials``: each completed
    source's partial table (what the web writes to ``result_<exp>.csv``).
    ``errors``: one dict per failed source (``kind``, ``experiment``,
    ``variables``, ``step``, ``rc``, ``message``, ``log_tail``; the tail is
    raw pipeline output, to show as a log, not inside a message).

    With ``windows``: ``exposures`` has ``pid``, ``window`` and the exposure
    columns, one row per row of the windows table in its order; ``coverage``
    has ``variable``, ``experiment``, ``windows``, ``with_value``, ``pct``
    (windows with a value), ``participants`` (distinct ids of the windows
    table) and ``episodes`` (cohort rows); ``windows`` holds the counts of
    :attr:`spacescans.windows.Expansion.stats` (None for a link without
    windows), also under ``provenance["windows"]``, where ``cohort`` describes
    the cut cohort the pipeline read.
    """

    exposures: pd.DataFrame
    features: pd.DataFrame
    coverage: pd.DataFrame
    steps: list[StepRecord]
    failed: list[str]
    skipped: list[str]
    warnings: list[dict]
    provenance: dict
    run_dir: Path
    partials: dict[str, pd.DataFrame] = field(default_factory=dict)
    errors: list[dict] = field(default_factory=list)
    output_level: str = "participant"
    windows: dict | None = None

    @property
    def ok(self) -> bool:
        """Every requested source completed."""
        return not self.failed and not self.skipped


#: The output levels ``link`` returns (see the module docstring).
OUTPUT_LEVELS: tuple[str, ...] = ("participant", "episode")


@dataclass(frozen=True)
class _LinkContext(RunContext):
    """The contract's :class:`RunContext` plus ``feature_caches`` (link only).

    ``feature_caches`` maps a template's ``source.road_cache_dir`` to the
    folder this run uses instead (see :func:`_feature_caches`);
    :func:`~spacescans.orchestrate.render.render_template` applies it. The
    web never sets it, so its YAML is unchanged.
    """

    feature_caches: Mapping[str, str] | None = None


def web_name_suffix(run_dir: str | os.PathLike) -> str:
    """The web runners' config-name suffix for a task dir: ``_task_<last 8 chars>``."""
    return f"_task_{Path(run_dir).name[-8:]}"


# ---------------------------------------------------------------------------
# argument checks
# ---------------------------------------------------------------------------

def _variables(variables: Sequence[str], *, allow_empty: bool = False) -> list[str]:
    if isinstance(variables, (str, bytes)):
        raise LinkConfigError("variables must be a list of variable keys, not a single string",
                              details={"variables": "a string"})
    keys = list(dict.fromkeys(variables))
    if not keys and not allow_empty:
        raise LinkConfigError("at least one variable must be selected")
    bad = [k for k in keys if not isinstance(k, str) or not k]
    if bad:
        raise LinkConfigError("variable keys must be non-empty strings")
    return keys


def _positive_int(name: str, value: Any, *, unit: str = "") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise LinkConfigError(f"{name} must be a positive whole number{unit}, got {value!r}",
                              details={name: repr(value)})
    return value


def _custom_overlay(custom: Any, keys: list[str]
                    ) -> tuple[list[str], dict[str, dict], list[dict]]:
    """The selection with the custom datasets, their definitions checked deeply (#15), warnings.

    ``custom`` maps variable keys to definitions (unrequested ones are
    dropped with a warning) or lists registered datasets (names, ids,
    records) and definitions, which join the selection
    (``spacescans.custom.link_overlay``).
    """
    if custom is None:
        if not keys:
            raise LinkConfigError("at least one variable must be selected")
        return keys, {}, []
    from spacescans.custom import DatasetRecord, link_overlay

    if isinstance(custom, bytes) or not isinstance(custom, (str, Mapping, Sequence,
                                                            DatasetRecord)):
        raise LinkConfigError("custom must map variable keys to dataset definitions or list "
                              "registered datasets")
    keys, overlay, warnings = link_overlay(custom, keys)
    if not keys:
        raise LinkConfigError("at least one variable must be selected")
    return keys, overlay, warnings


def _groups(keys: list[str], overlay: Mapping[str, dict]) -> OrderedDict[str, list[str]]:
    """Sources in catalog order, each with its variables in request order."""
    from spacescans import catalog

    try:
        grouped = catalog.group(keys, overlay=overlay or None)
    except KeyError as exc:
        raise LinkConfigError(str(exc.args[0]) if exc.args else str(exc),
                              hint="list the catalog variables with catalog(); custom "
                                   "variables need their definition in custom=",
                              details={"variables": keys}) from None
    return OrderedDict((exp, [k for k in keys if k in members])
                       for exp, members in grouped.items())


# ---------------------------------------------------------------------------
# data readiness (#17)
# ---------------------------------------------------------------------------

def _check_data(groups: Mapping[str, list[str]], overlay: Mapping[str, dict],
                data_dir: Path) -> tuple[dict[str, Any], list[dict]]:
    """``data.status`` for the catalog variables and the custom boundary layers.

    Returns a summary for the provenance and the status warnings; raises
    ``data.DataMissingError`` when anything needed is not usable.
    """
    from spacescans import data
    from spacescans.custom import is_raster

    catalog_keys = [k for exp, ks in groups.items() if exp != "custom" for k in ks]
    boundary_of = data.boundary_datasets()
    layers = sorted({boundary_of[d["boundary"]] for d in overlay.values()
                     if not is_raster(d) and d.get("boundary") in boundary_of})
    summary: dict[str, Any] = {"data_dir": str(data_dir), "data_release": None,
                               "variables": {}, "datasets": {}}
    warnings: list[dict] = []
    missing_vars: dict[str, str] = {}
    missing_ds: dict[str, str] = {}
    next_steps: list[str] = []
    reports = []
    if catalog_keys:
        reports.append(data.status(catalog_keys, data_dir=data_dir))
    if layers:
        reports.append(data.status(datasets=layers, data_dir=data_dir))
    for report in reports:
        summary["data_release"] = report.data_release
        for w in report.warnings:
            if {"code": "data_dir", "message": w} not in warnings:
                warnings.append({"code": "data_dir", "message": w})
        for v in report.variables:
            summary["variables"][v.variable] = {"status": v.status, "datasets": list(v.chosen)}
            if not v.usable:
                missing_vars[v.variable] = v.status
                if v.next:
                    next_steps.append(v.next)
        for d in report.datasets:
            summary["datasets"][d.dataset] = {"status": d.status}
            if d.dataset in report.requested_datasets and not d.usable:
                missing_ds[d.dataset] = d.status
                if d.next:
                    next_steps.append(d.next)
    if missing_vars or missing_ds:
        parts = [f"{k} ({s})" for k, s in missing_vars.items()]
        parts += [f"boundary dataset {k} ({s})" for k, s in missing_ds.items()]
        hint = "; ".join(dict.fromkeys(next_steps)) or "spacescans data status"
        raise data.DataMissingError(
            f"data not ready in {data_dir}: {', '.join(parts)}",
            hint=hint,
            details={"data_dir": str(data_dir), "variables": missing_vars,
                     "datasets": missing_ds})
    return summary, warnings


# ---------------------------------------------------------------------------
# run directory, cohort, cache, executor
# ---------------------------------------------------------------------------

def _run_dir(run_dir: str | os.PathLike | None) -> tuple[Path, str | None]:
    """The run directory and, rarely, a warning about it.

    The caller's (created 0700 when missing), or a new one of
    :mod:`~spacescans.orchestrate.runs` under the per-user root, owned by this
    process and swept with the other dead ones later (decision 2); when that
    root cannot be created, a private temp directory and a warning that no
    sweep removes it.
    """
    if run_dir is None:
        from spacescans import __version__
        from spacescans.orchestrate import runs

        return runs.run_dir_or_temp(prefix="link-", client=f"spacescans {__version__} link")
    path = Path(os.fspath(run_dir)).expanduser().absolute()
    if path.exists():
        if not path.is_dir():
            raise LinkConfigError(f"run_dir {path} is not a directory",
                                  details={"run_dir": str(path)})
        return path, None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.mkdir(mode=_RUN_DIR_MODE)
    os.chmod(path, _RUN_DIR_MODE)
    return path, None


def _cohort_columns(cohort_in: Any) -> list[str]:
    """The caller's cohort column names (PATID read as pid): taken for the fan-in."""
    import pandas as pd

    from spacescans.cohort import find_id_alias

    if isinstance(cohort_in, pd.DataFrame):
        cols = [str(c) for c in cohort_in.columns]
    else:
        if not Path(cohort_in).is_file():
            raise LinkConfigError(f"cohort file not found: {cohort_in}",
                                  details={"cohort": str(cohort_in)})
        cols = [str(c) for c in pd.read_csv(cohort_in, nrows=0).columns]
    if "pid" not in cols:
        alias = find_id_alias(cols)
        cols = ["pid" if c == alias else c for c in cols]
    return cols


def _weight_cache(cache: Any) -> WeightCache | None:
    from spacescans.orchestrate.cache import WeightCache

    if cache is None or cache is False:
        return None
    if isinstance(cache, WeightCache):
        return cache
    if isinstance(cache, (str, os.PathLike)):
        return WeightCache(cache, key_format="v2")
    raise LinkConfigError("cache must be None, a WeightCache or a cache directory",
                          details={"cache": type(cache).__name__})


def _feature_caches(planned: Mapping[str, Sequence[Any]], data_summary: Mapping[str, Any],
                    run_dir: Path) -> dict[str, str]:
    """Private tile-cache folders for the C3 steps that would write into the data root.

    The TIGER and NHD C3 steps read feature tiles from ``source.road_cache_dir``
    (a folder in the data root) and write every tile they derive from raw data
    there, named after the counties or grid tiles around the cohort's points.
    When ``data.status`` chose the prebuilt tile cache (``tiger_roads_cache``,
    ``nhd_features_cache``) the folder stays (the tiles are only read);
    otherwise it moves to ``run_dir/feature_cache/<step>``, which goes with the
    run directory and never touches a read-only or shared data root.
    """
    from spacescans import catalog
    from spacescans.data import load_manifest

    manifest = load_manifest()
    chosen = {d for v in (data_summary.get("variables") or {}).values()
              for d in (v.get("datasets") or [])}

    def prebuilt(rel: str) -> bool:
        rel = rel.rstrip("/")
        for key in chosen:
            ds = manifest.datasets.get(key)
            for rule in (ds.layout if ds is not None else ()):
                folder = rule.get("dir") or rule.get("path")
                if isinstance(folder, str):
                    folder = folder.split("{", 1)[0].rstrip("/")
                    if folder and (folder == rel or folder.startswith(rel + "/")):
                        return True
        return False

    out: dict[str, str] = {}
    for steps in planned.values():
        for step in steps:
            if not step.is_c3:
                continue
            rel = (catalog.template(step.template).get("source") or {}).get("road_cache_dir")
            if isinstance(rel, str) and rel and not os.path.isabs(rel) and rel not in out \
                    and not prebuilt(rel):
                out[rel] = str(run_dir / "feature_cache" / step.name)
    return out


def _executor_name(executor: Any) -> str:
    return executor if isinstance(executor, str) else type(executor).__name__


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------

#: ``coverage_table`` columns per output level.
COVERAGE_COLUMNS: Mapping[str, tuple[str, ...]] = {
    "episode": ("variable", "experiment", "episodes", "with_value", "pct", "patients",
                "patients_with_value"),
    "participant": ("variable", "experiment", "participants", "with_value", "pct", "episodes"),
    "window": ("variable", "experiment", "windows", "with_value", "pct", "participants",
               "episodes"),
}


def coverage_table(partials: Mapping[str, pd.DataFrame], groups: Mapping[str, Sequence[str]],
                   cohort_keys: pd.DataFrame, overlay: Mapping[str, dict] | None = None,
                   col_renames: Mapping[str, Mapping[str, Mapping[str, str]]] | None = None,
                   *, level: str = "episode") -> pd.DataFrame:
    """Per variable: the share of the output table's rows with any value (linkage rate).

    Episode level: episodes, episodes with any value, pct, and the same for
    patients. Participant level: participants, participants with any value,
    pct, and the cohort's episode count. ``cohort_keys`` holds ``pid`` and
    ``episode_id`` for every input row; ``partials`` maps a completed source
    to its partial table (at ``level``). A variable's columns are its catalog
    ``value_cols`` after the source's renames (FAQSD) and its own clash
    renames (``col_renames[experiment][variable]``, see
    :func:`~spacescans.orchestrate.run.clash_renames`).
    """
    import pandas as pd

    from spacescans import catalog
    from spacescans.orchestrate import merge

    participant = level == "participant"
    rows = []
    episodes = len(cohort_keys)
    patients = int(cohort_keys["pid"].nunique())
    people = merge.participant_keys(cohort_keys) if participant else None
    for exp, part in partials.items():
        renames = dict(catalog.recipe(exp).renames)
        own = (col_renames or {}).get(exp, {})
        for key in groups[exp]:
            cols = [renames.get(c, c) for c in catalog.variable(key, overlay=overlay or None).value_cols]
            cols = [dict(own.get(key, {})).get(c, c) for c in cols]
            cols = [c for c in cols if c in part.columns]
            if participant:
                with_value = 0
                if cols:
                    joined = people.merge(part[["pid"] + cols], on="pid", how="left")
                    with_value = int(joined[cols].notna().any(axis=1).sum())
                n = len(people)
                rows.append({"variable": key, "experiment": exp, "participants": n,
                             "with_value": with_value,
                             "pct": round(100.0 * with_value / n, 2) if n else 0.0,
                             "episodes": episodes})
                continue
            if cols:
                joined = cohort_keys.merge(part[["pid", "episode_id"] + cols],
                                           on=["pid", "episode_id"], how="left")
                has = joined[cols].notna().any(axis=1)
                with_value = int(has.sum())
                patients_with = int(joined.loc[has.to_numpy(), "pid"].nunique())
            else:
                with_value = patients_with = 0
            rows.append({"variable": key, "experiment": exp, "episodes": episodes,
                         "with_value": with_value,
                         "pct": round(100.0 * with_value / episodes, 2) if episodes else 0.0,
                         "patients": patients, "patients_with_value": patients_with})
    return pd.DataFrame(rows, columns=list(COVERAGE_COLUMNS["participant" if participant
                                                         else "episode"]))


def _fan_in_names(partials: Mapping[str, pd.DataFrame], reserved: Sequence[str]
                  ) -> list[tuple[str, str, str]]:
    """``(experiment, partial column, result column)`` in fan-in order: ``merge.fan_in``'s
    rule (a name taken by ``reserved`` or an earlier column gets ``_<experiment>_dup``)."""
    from spacescans.orchestrate import merge

    present = set(reserved) | set(merge.KEYS)
    names = []
    for exp, part in partials.items():
        for col in part.columns:
            if col in merge.KEYS:
                continue
            final = f"{col}_{exp}_dup" if col in present else str(col)
            present.add(final)
            names.append((exp, str(col), final))
    return names


def _fan_in(cohort_keys: pd.DataFrame, partials: Mapping[str, pd.DataFrame],
            taken: Sequence[str], *, level: str = "episode"
            ) -> tuple[pd.DataFrame, list[tuple[str, str, str]]]:
    """The key column plus every source's columns; and :func:`_fan_in_names` of those columns.

    Episode level: ``episode_id``, one row per input row, input order.
    Participant level: ``pid``, one row per participant, order of first appearance.
    """
    from spacescans.orchestrate import merge

    reserved = sorted({c for c in taken if c not in merge.KEYS})
    fanned = merge.fan_in(cohort_keys[["pid"]], list(partials.items()), reserved=reserved,
                          drop_episode_id=False, level=level)
    if level == "participant":
        key, expected, unit = "pid", len(merge.participant_keys(cohort_keys)), "participants"
    else:
        key, expected, unit = "episode_id", len(cohort_keys), "episodes"
    if len(fanned) != expected:
        raise RuntimeError(f"fan-in produced {len(fanned)} rows for {expected} {unit} "
                           f"(a source returned duplicate {unit[:-1]} rows)")
    cols = [c for c in fanned.columns if c not in merge.KEYS]
    names = _fan_in_names(partials, reserved)
    if [final for _, _, final in names] != cols:     # pragma: no cover - mirrors merge.fan_in
        raise RuntimeError("fan-in column names do not follow the _<experiment>_dup rule")
    return fanned[[key] + cols].reset_index(drop=True), names


def _features(columns: Sequence[str],
              origins: Mapping[str, tuple[str, str | None, str]] | None = None,
              overlay: Mapping[str, dict] | None = None) -> pd.DataFrame:
    """Feature-dictionary rows of ``columns``.

    A catalog column is looked up by its name before any rename
    (``origins[column]`` is ``(experiment, variable, that name)``), as the web
    looks up a result column (gate A4 holds the rows to the web's), so a
    renamed column keeps its row under its new name. A custom column's row
    comes from the user's definition in ``overlay`` (label, units, description;
    ``custom.feature_rows``), not from the catalog's lookup by name, which
    would hand a raster column called ``value`` the VIIRS description
    (phase-C decision 3).
    """
    import pandas as pd

    from spacescans import catalog, custom

    rows = []
    for col in columns:
        exp, var, name = (origins or {}).get(col, (None, None, col))
        definition = (overlay or {}).get(var) if exp == custom.EXPERIMENT_KEY else None
        if definition is not None:
            rows.extend(custom.feature_rows(definition, [name], names={name: col}))
            continue
        for row in catalog.feature_rows([name]):
            rows.append({**row, "feature_name": col})
    return pd.DataFrame(rows, columns=list(catalog.FEATURE_FIELDNAMES))


def _column_origins(names: Sequence[tuple[str, str, str]], groups: Mapping[str, Sequence[str]],
                    within: Mapping[str, Mapping[str, Mapping[str, str]]],
                    overlay: Mapping[str, dict] | None) -> dict[str, tuple[str, str | None, str]]:
    """``{result column: (experiment, variable, catalog name)}`` for every result column."""
    from spacescans import catalog

    by_partial: dict[tuple[str, str], tuple[str, str]] = {}
    for exp, keys in groups.items():
        own = within.get(exp, {})
        for key in keys:
            for col in catalog.variable(key, overlay=overlay or None).value_cols:
                part = dict(own.get(key, {})).get(col, col)
                by_partial.setdefault((exp, part), (key, col))
    out: dict[str, tuple[str, str | None, str]] = {}
    for exp, part, final in names:
        var, name = by_partial.get((exp, part), (None, part))
        out[final] = (exp, var, name)
    return out


def _rename_warnings(names: Sequence[tuple[str, str, str]],
                     origins: Mapping[str, tuple[str, str | None, str]]) -> list[dict]:
    """A ``renamed`` warning for every result column whose name is not its catalog name."""
    warnings: list[dict] = []
    for exp, part, final in names:
        _exp, var, name = origins.get(final, (exp, None, part))
        if final == name:
            continue
        if final == part:      # renamed within its source only
            why = f"another variable of the {exp} source already has a column {name}"
        else:
            why = "the name is already taken (a cohort column, reserved_names or an earlier source)"
        warnings.append({"code": "renamed", "experiment": exp, "variable": var, "column": name,
                         "renamed_to": final,
                         "message": f"{var or exp}: column {name} renamed to {final}; {why}"})
    return warnings


def _error_entry(exc: BaseException, exp: str, keys: list[str]) -> dict[str, Any]:
    entry: dict[str, Any] = {"kind": getattr(exc, "kind", "internal"), "experiment": exp,
                             "variables": list(keys), "message": str(exc)}
    if isinstance(exc, StepFailed):
        entry.update(step=exc.step, rc=exc.rc, timed_out=exc.timed_out,
                     log_tail=list(exc.log_tail), hint=exc.hint)
    elif isinstance(exc, RenderError):
        entry.update(step=exc.step, cause=type(exc.cause).__name__)
    return entry


def _failure_message(exc: BaseException) -> str:
    """A failed source's warning text (what R prints); an out-of-memory kill adds the
    measured memory need of the source at the nearest measured cohort size (gate M)."""
    note = exc.memory_note if isinstance(exc, StepFailed) else None
    return f"{exc}; {note}" if note else str(exc)


# ---------------------------------------------------------------------------
# exposure windows
# ---------------------------------------------------------------------------

def _window_coverage(coverage: pd.DataFrame, stats: Mapping[str, int]) -> pd.DataFrame:
    """The cut cohort's participant-level linkage rates, counted per window row.

    A window with a value is a key with a value; the denominator is every row
    of the windows table, the ones without a location episode included.
    """
    import pandas as pd

    n = int(stats["windows"])
    with_value = coverage["with_value"].astype(int)
    out = pd.DataFrame({
        "variable": coverage["variable"], "experiment": coverage["experiment"],
        "windows": n, "with_value": with_value,
        "pct": [round(100.0 * v / n, 2) if n else 0.0 for v in with_value],
        "participants": int(stats["window_participants"]), "episodes": int(stats["episodes"]),
    })
    return out[list(COVERAGE_COLUMNS["window"])]


def _link_windows(cohort: Any, variables: Sequence[str], windows: Any, *, output_level: str,
                  reserved_names: Sequence[str], **kwargs: Any) -> LinkResult:
    """``link`` with ``windows``: cut the cohort, link the pieces per key, key the result back.

    Both tables are checked before anything is written. The window label's
    column name is reserved, so a value column called ``window`` is renamed by
    the fan-in rule.
    """
    import dataclasses

    import pandas as pd

    from spacescans import cohort as _cohort
    from spacescans import windows as _windows

    if output_level != "participant":
        raise LinkConfigError(
            "windows give one row per participant and window; they need "
            "output_level='participant' (the default)",
            details={"output_level": repr(output_level)})
    if isinstance(reserved_names, (str, bytes)):
        raise LinkConfigError("reserved_names must be a list of column names")
    cohort_in = cohort if isinstance(cohort, pd.DataFrame) else Path(os.fspath(cohort))
    _cohort_columns(cohort_in)                  # a missing cohort file is a config error
    if not isinstance(cohort_in, pd.DataFrame):
        cohort_in = _cohort.read_upload_csv(cohort_in, variant="zcta5", pid_as_str=True)
    _cohort.validate(cohort_in).raise_for_errors()
    table = windows if isinstance(windows, pd.DataFrame) else _windows.read_table(windows)
    expansion = _windows.expand(cohort_in, table)
    stats = dict(expansion.stats)

    reserved = tuple(str(c) for c in reserved_names) + (_windows.OUTPUT_COLUMNS[1],)
    inner = link(expansion.cohort, variables, output_level="participant",
                 reserved_names=reserved, **kwargs)
    return dataclasses.replace(
        inner,
        exposures=_windows.collapse(inner.exposures, expansion.index),
        coverage=_window_coverage(inner.coverage, stats),
        warnings=list(inner.warnings) + _windows.describe(stats),
        provenance={**inner.provenance, "windows": stats},
        windows=stats)


# ---------------------------------------------------------------------------
# link
# ---------------------------------------------------------------------------

def link(cohort: pd.DataFrame | str | os.PathLike, variables: Sequence[str], *,
         data_dir: str | os.PathLike | None = None,
         run_dir: str | os.PathLike | None = None,
         buffer_m: int = 270, raster_res_m: int = 25,
         custom: Any = None,
         cache: WeightCache | str | os.PathLike | None = None,
         executor: Executor | Literal["subprocess", "inprocess"] = "subprocess",
         threads: int | None = None, memory_limit: str | None = None,
         workers: int | None = None,
         on_error: Literal["stop", "continue"] = "stop",
         reserved_names: Sequence[str] = (),
         on_event: Callable[[Event], Any] | None = None,
         cancel: threading.Event | None = None,
         output_level: Literal["participant", "episode"] = "participant",
         windows: pd.DataFrame | str | os.PathLike | None = None) -> LinkResult:
    """Link ``cohort`` to ``variables``; see the module docstring for the steps.

    ``output_level``: ``"participant"`` (the default; one row per participant,
    the day-weighted mean over their location episodes) or ``"episode"`` (one
    row per input row); see "Output level" in the module docstring.

    ``windows``: a table or a CSV or Parquet path with ``pid``, ``window``,
    ``startDate`` and ``endDate``, one row per participant and exposure window
    (:mod:`spacescans.windows`). The result then has one row per window row
    (``pid``, ``window`` and the variables), each value averaged over the
    participant's location episodes within that window; it needs the
    participant level. See "Exposure windows" in the module docstring.

    ``cohort``: a table or a CSV path with ``pid`` (or a PATID alias),
    ``startDate``, ``endDate``, ``longitude``, ``latitude``; only these five
    columns are written to disk. ``data_dir``: the data root (default
    ``$SPACESCANS_DATA_DIR``). ``run_dir``: where the run writes (created
    0700 when missing; default: a new private directory under the per-user
    root ``tools::R_user_dir("spacescans", "cache")/runs`` with an owner
    record for this process, removed by a later sweep once the process is
    gone, see :mod:`~spacescans.orchestrate.runs`). ``custom``: your own
    datasets, as a list of registered datasets (names, ids or
    :class:`~spacescans.custom.DatasetRecord` records from the default
    datasets root; see :func:`spacescans.custom.register`) and definitions,
    which join the selection after ``variables`` (which may then be empty), or
    the earlier mapping of variable key to definition (each key also in
    ``variables``). ``cache``: None
    (no cross-run cache), a :class:`~spacescans.orchestrate.cache.WeightCache`
    (either key format), or a directory (a ``v2`` cache). ``threads`` and
    ``memory_limit`` cap DuckDB in every step (subprocess: through the
    rendered configs; in-process: through the executor too). ``workers``
    (default None, one process) spreads the Python-side work of a step over
    that many worker processes where a step supports it (Step 1 of every
    catalog source; the ACAG, VIIRS and TEMIS HDF4 files); the result is the
    same with any number, and so are the cache keys.

    Raises ``LinkConfigError``, ``cohort.CohortError``,
    ``custom.CustomExposomeError``, ``data.DataError`` subclasses
    (``DataMissingError`` before any step runs) or
    :class:`~spacescans.orchestrate.run.RunCancelled`. A failing source is
    not raised: it is listed in ``failed`` (and ``errors``), as the web
    dispatcher reports a partial task.
    """
    import pandas as pd

    from spacescans import catalog
    from spacescans import cohort as _cohort
    from spacescans import data as _data
    from spacescans.orchestrate import provenance as _provenance
    from spacescans.orchestrate.execute import make_executor

    if windows is not None:
        return _link_windows(
            cohort, variables, windows, data_dir=data_dir, run_dir=run_dir, buffer_m=buffer_m,
            raster_res_m=raster_res_m, custom=custom, cache=cache, executor=executor,
            threads=threads, memory_limit=memory_limit, workers=workers, on_error=on_error,
            reserved_names=reserved_names, on_event=on_event, cancel=cancel,
            output_level=output_level)

    started = datetime.now(timezone.utc)
    t0 = time.monotonic()
    emit = on_event if on_event is not None else (lambda _ev: None)

    keys = _variables(variables, allow_empty=custom is not None)
    buffer_m = _positive_int("buffer_m", buffer_m, unit=" of metres")
    raster_res_m = _positive_int("raster_res_m", raster_res_m, unit=" of metres")
    if on_error not in ("stop", "continue"):
        raise LinkConfigError(f"on_error must be 'stop' or 'continue', got {on_error!r}")
    if threads is not None:
        _positive_int("threads", threads)
    if workers is not None:
        _positive_int("workers", workers)
    if memory_limit is not None and (not isinstance(memory_limit, str) or not memory_limit.strip()):
        raise LinkConfigError(f"memory_limit must be a DuckDB size such as '8GB', "
                              f"got {memory_limit!r}")
    if isinstance(reserved_names, (str, bytes)):
        raise LinkConfigError("reserved_names must be a list of column names")
    if output_level not in OUTPUT_LEVELS:
        raise LinkConfigError(f"output_level must be 'participant' or 'episode', got {output_level!r}",
                              details={"output_level": repr(output_level)})
    participant = output_level == "participant"
    cohort_in = cohort if isinstance(cohort, pd.DataFrame) else Path(os.fspath(cohort))
    # The episode-level result sits next to the cohort's own columns; the participant
    # table is pid and the variables only.
    cohort_cols = list(_cohort_columns(cohort_in))
    taken = ([] if participant else cohort_cols) + [str(c) for c in reserved_names]
    if not isinstance(cohort_in, pd.DataFrame):     # read once, as to_pipeline_parquet would
        cohort_in = _cohort.read_upload_csv(cohort_in, variant="zcta5", pid_as_str=True)
    # The checks the bridge makes (row numbers, never values), before any file is written.
    _cohort.validate(cohort_in).raise_for_errors()
    keys, overlay, warnings = _custom_overlay(custom, keys)
    groups = _groups(keys, overlay)
    root = _data.resolve_data_dir(data_dir)
    data_summary, data_warnings = _check_data(groups, overlay, root)
    warnings.extend(data_warnings)
    exe = make_executor(executor, threads=threads, memory_limit=memory_limit, workers=workers)
    weight_cache = _weight_cache(cache)

    rdir, rdir_warning = _run_dir(run_dir)
    if rdir_warning:
        warnings.append({"code": "run_dir", "message": rdir_warning})
    if isinstance(executor, str) and executor == "inprocess":
        # DuckDB spills to ./.tmp of the process's working directory unless told otherwise:
        # keep an in-process step's spills (cohort-derived tables) in the run dir, where a
        # subprocess step (cwd = run dir) spills already, never in the caller's directory.
        exe.temp_directory = os.fspath(rdir / _DUCKDB_SPILL_DIR)
    info = _cohort.to_pipeline_parquet(cohort_in, rdir / COHORT_FILE, variant="zcta5",
                                       pid_as_str=True, columns="required")
    if info.episode_id_overwritten:
        warnings.append({"code": "episode_id_overwritten",
                         "message": "the cohort carried an episode_id column; it was replaced "
                                    "by the input row number"})
    emit(Event("cohort", "link", data={"rows": info.rows, "patients": info.patients}))

    engine = {k: v for k, v in (("threads", threads), ("memory_limit", memory_limit),
                                ("workers", workers)) if v is not None} or None
    planned = {exp: catalog.plan(exp, ks, overlay=overlay or None) for exp, ks in groups.items()}
    ctx = _LinkContext(run_dir=rdir, cohort_parquet=rdir / COHORT_FILE, data_dir=root,
                       buffer_m=buffer_m, raster_res_m=raster_res_m,
                       name_suffix=web_name_suffix(rdir), overlay=overlay or None, engine=engine,
                       feature_caches=_feature_caches(planned, data_summary, rdir) or None,
                       output_level=output_level)

    distinct = {(s.name, s.cache_tag) if s.is_c3 else (s.name, exp)
                for exp, steps in planned.items() for s in steps}
    emit(Event("plan", "link", total=len(distinct),
               data={"total_steps": len(distinct),
                     "experiments": {exp: list(ks) for exp, ks in groups.items()}}))

    steps: list[StepRecord] = []
    partials: dict[str, pd.DataFrame] = {}
    failed: list[str] = []
    skipped: list[str] = []
    errors: list[dict] = []
    reuse: dict[tuple, StepRecord] = {}
    within: dict[str, dict[str, dict[str, str]]] = {}     # experiment -> clash renames
    stopped = False
    for exp, exp_keys in groups.items():
        if stopped:
            skipped.append(exp)
            continue
        try:
            result = run_source(exp, exp_keys, ctx, cache=weight_cache, executor=exe,
                                on_event=emit, cancel=cancel, reuse=reuse)
        except RunCancelled as exc:
            steps.extend(getattr(exc, "steps", []))
            raise
        except (StepFailed, RenderError) as exc:
            steps.extend(getattr(exc, "steps", []))
            failed.append(exp)
            errors.append(_error_entry(exc, exp, exp_keys))
            warnings.append({"code": exc.kind, "experiment": exp, "message": _failure_message(exc)})
            emit(Event("done", exp, data={"ok": False, "kind": exc.kind}))
            stopped = on_error == "stop"
            continue
        steps.extend(result.steps)

        try:
            if catalog.recipe(exp).linkage_report:
                from spacescans.custom import diagnostics

                for record in diagnostics(rdir, exp_keys, overlay):
                    emit(Event("merge", exp, text=record["msg"],
                               data={"level": record["level"], "source": record["source"]}))
                    if record["level"] != "info":
                        warnings.append({"code": "custom_linkage", "experiment": exp,
                                         "message": record["msg"]})
            col_renames = clash_renames(exp, exp_keys, overlay or None)
            table, stats = partial(exp, exp_keys, ctx, col_renames=col_renames)
        except Exception as exc:  # noqa: BLE001 - the web fails the source on a merge error
            emit(Event("warning", exp, text=LOG_MERGE_FAILED.format(exc=exc),
                       data={"level": "error", "source": "runner", "code": "merge_failed"}))
            failed.append(exp)
            errors.append({"kind": "internal", "experiment": exp, "variables": list(exp_keys),
                           "message": f"merging {exp} failed: {type(exc).__name__}"})
            emit(Event("done", exp, data={"ok": False, "kind": "merge"}))
            stopped = on_error == "stop"
            continue
        if stats.low:
            emit(Event("warning", exp, data={**stats.as_log_fields(), "level": "warning"}))
            warnings.append({"code": "low_match", "experiment": exp, "pct": stats.match_pct,
                             "matched": stats.matched_n, stats.unit: stats.cohort_n,
                             "message": f"{exp}: {stats.match_pct}% of {stats.unit} got a value "
                                        f"({stats.matched_n}/{stats.cohort_n})"})
        partials[exp] = table
        if col_renames:
            within[exp] = col_renames
        emit(Event("done", exp, data={"ok": True, "rows": len(table),
                                      "matched": stats.matched_n, "pct": stats.match_pct}))

    from spacescans.orchestrate import merge as _merge

    cohort_keys = pd.read_parquet(rdir / COHORT_FILE, columns=["pid", "episode_id"])
    # Rows with a blank pid belong to no participant: the participant table leaves them out
    # and says how many (cohort.validate refuses a blank pid, so this is 0 after its check).
    rows_without_pid = _merge.blank_pid_rows(cohort_keys)
    if participant and rows_without_pid:
        message = (f"{rows_without_pid} input row(s) have no participant id (pid); the "
                   "participant-level result leaves them out")
        emit(Event("warning", "link", text=message,
                   data={"level": "warning", "source": "merge",
                         "event": "participant_rows_without_id", "rows": rows_without_pid}))
        warnings.append({"code": "rows_without_pid", "rows": rows_without_pid,
                         "message": message})
    exposures, names = _fan_in(cohort_keys, partials, taken, level=output_level)
    origins = _column_origins(names, groups, within, overlay)
    if participant:     # pid, then the variables in the requested order
        exposures = _merge.order_by_variables(
            exposures, {col: origin[1] for col, origin in origins.items()}, keys)
    columns = [c for c in exposures.columns if c not in ("episode_id", "pid")]
    warnings.extend(_rename_warnings(names, origins))
    coverage = coverage_table(partials, groups, cohort_keys, overlay, col_renames=within,
                              level=output_level)
    ended = datetime.now(timezone.utc)
    prov = _provenance.build(
        ctx=ctx, groups=groups, overlay=overlay, steps=steps, cache=weight_cache,
        executor=_executor_name(executor), threads=threads, memory_limit=memory_limit,
        workers=workers, on_error=on_error, data_summary=data_summary, cohort_info=info,
        started=started, ended=ended, seconds=time.monotonic() - t0,
        failed=failed, skipped=skipped, columns=columns, output_level=output_level,
        rows_without_pid=rows_without_pid)
    return LinkResult(exposures=exposures, features=_features(columns, origins, overlay),
                      coverage=coverage,
                      steps=steps, failed=failed, skipped=skipped, warnings=warnings,
                      provenance=prov, run_dir=rdir, partials=partials, errors=errors,
                      output_level=output_level)
