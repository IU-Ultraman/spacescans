"""Exposure windows: the periods, per participant, to average exposures over.

A cohort's location episodes say where a participant was and when. A windows
table says which periods the analysis needs for each participant: the three
trimesters of a pregnancy, the year before a diagnosis, each calendar year of
follow-up. One row is one window::

    pid, window, startDate, endDate
    A,   T1,     2015-03-01, 2015-05-31
    A,   T2,     2015-06-01, 2015-08-31

``pid`` (or ``PATID`` in any case) matches the cohort's ids as text; ``window``
is the window's label, unique within a participant; the dates are inclusive and
written like the cohort's (:data:`spacescans.cohort.ACCEPTED_DATE_EXAMPLES`).
Windows of one participant may overlap (a trimester and the whole pregnancy).

The engine already averages a participant's location episodes weighted by the
days that contribute a value. Windows reuse exactly that: :func:`expand` cuts
every location episode to each window of its participant and gives the pieces
of one window row a key of their own in place of the participant id, so the
participant-level run of the cut cohort returns, per key, the day-weighted mean
over the window; :func:`collapse` turns the keys back into ``pid`` and
``window``, one row per row of the windows table, in its order. A window that
no location episode of its participant overlaps keeps its row, with missing
values. No linkage step changes, and spatial weights are computed once per
piece.

:func:`spacescans.orchestrate.link` does this when given ``windows=``; the web
application calls :func:`expand` and :func:`collapse` around its own runners.

Nothing here puts a value of either table (an id, a label, a date) into a
message: errors name columns, row numbers and counts. Only pandas is needed.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Union

import pandas as pd

from spacescans import cohort as _cohort
from spacescans.cohort import CohortError, Issue

__all__ = [
    "KEY_PREFIX",
    "OUTPUT_COLUMNS",
    "REQUIRED",
    "Expansion",
    "WindowsError",
    "WindowsReport",
    "collapse",
    "describe",
    "expand",
    "read_table",
    "validate",
]

#: Columns a windows table must carry (after the PATID alias is applied).
REQUIRED: tuple[str, ...] = ("pid", "window", "startDate", "endDate")
#: The key columns of a windows result: one row per participant and window.
OUTPUT_COLUMNS: tuple[str, str] = ("pid", "window")
#: First character of the keys :func:`expand` writes in place of participant ids.
#: A letter, so a key is never read as a number by a CSV reader.
KEY_PREFIX = "w"

_ID_HINT = " (the participant id may be named pid or PATID)"

PathLike = Union[str, "os.PathLike[str]"]


class WindowsError(CohortError):
    """A windows table cannot be used as given.

    A :class:`~spacescans.cohort.CohortError` (kind ``cohort``: the windows are
    part of what the cohort asks for), so callers that report cohort problems
    report these the same way. ``code`` is ``invalid`` (with ``issues`` from
    :func:`validate`), ``no_overlap`` or ``file``.
    """

    def to_dict(self) -> dict[str, Any]:
        out = super().to_dict()
        codes = {i.code for i in self.issues} | ({self.code} if self.code else set())
        if "missing_columns" in codes and not any(i.rows for i in self.issues):
            out["hint"] = f"the windows table needs the columns {', '.join(REQUIRED)}"
        elif self.code == "no_overlap":
            out["hint"] = ("check that the windows table spells participant ids as the cohort "
                           "does and that its dates fall inside the location episodes")
        return out


@dataclass(frozen=True)
class WindowsReport:
    """Result of :func:`validate`. ``ok`` is True when there are no errors."""

    n_rows: int
    n_participants: int | None
    n_labels: int | None
    columns: tuple[str, ...]
    id_column: str | None
    date_format: str | None
    date_range: dict[str, str | None]
    errors: tuple[Issue, ...] = ()
    warnings: tuple[Issue, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.errors

    def raise_for_errors(self) -> None:
        """Raise WindowsError listing every error, or return quietly."""
        if self.errors:
            raise WindowsError("; ".join(i.message for i in self.errors), self.errors,
                               code="invalid")

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "n_rows": self.n_rows, "n_participants": self.n_participants,
            "n_labels": self.n_labels, "columns": list(self.columns),
            "id_column": self.id_column, "date_format": self.date_format,
            "date_range": dict(self.date_range),
            "errors": [i.as_dict() for i in self.errors],
            "warnings": [i.as_dict() for i in self.warnings],
        }


@dataclass(frozen=True)
class Expansion:
    """What :func:`expand` made of a cohort and a windows table.

    ``cohort``: the location episodes cut to the windows, one row per piece,
    with the five cohort columns; ``pid`` holds the window row's key, the dates
    are the piece's (inclusive). Rows are in the windows table's order, then
    the cohort's. ``index``: ``key``, ``pid``, ``window``, one row per row of
    the windows table, in its order (ids and labels as text). ``stats``:
    counts only (see :func:`expand`).
    """

    cohort: pd.DataFrame
    index: pd.DataFrame
    stats: dict[str, int]


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------

def read_table(path: PathLike) -> pd.DataFrame:
    """Read a windows table from a ``.csv`` (or ``.txt``) or ``.parquet`` file.

    In a CSV the id and ``window`` columns are read as text, so zero-padded ids
    and numeric labels stay as written. Raises :class:`WindowsError` (code
    ``file``) for a missing file or another file type.
    """
    p = Path(os.fspath(path))
    suffix = p.suffix.lower()
    if suffix not in (".csv", ".txt", ".parquet"):
        raise WindowsError("the windows table must be a .csv or .parquet file", code="file")
    if not p.is_file():
        raise WindowsError("windows file not found", code="file")
    if suffix == ".parquet":
        return pd.read_parquet(p)
    header = pd.read_csv(p, nrows=0).columns.tolist()
    id_col = "pid" if "pid" in header else _cohort.find_id_alias(header)
    dtypes: dict[str, Any] = {c: str for c in (id_col, "window") if c in header}
    return pd.read_csv(p, dtype=dtypes)


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------

def _text(values: pd.Series) -> pd.Series:
    """Ids or labels as text (integral numbers without a decimal part), NA kept."""
    return _cohort._pid_to_str(values)


def _renamed(df: pd.DataFrame) -> tuple[pd.DataFrame, str | None]:
    """`df` with a PATID alias renamed to ``pid`` (a view when nothing changes), and the id column."""
    columns = [str(c) for c in df.columns]
    alias = _cohort.find_id_alias(columns)
    id_column = "pid" if "pid" in columns else alias
    return (df.rename(columns={alias: "pid"}) if alias is not None else df), id_column


def validate(windows: pd.DataFrame) -> WindowsReport:
    """Check a windows table. Never modifies it.

    Errors: no rows; a missing required column (``PATID`` in any case is
    accepted for ``pid``); a blank ``pid`` or ``window``; dates in no accepted
    format or timezone-aware timestamps; a blank ``startDate`` or ``endDate``
    (a window needs both); an ``endDate`` before its ``startDate``; the same
    ``window`` label twice for one participant. Row numbers are 1-based
    positions in the table.
    """
    errors: list[Issue] = []
    columns = tuple(str(c) for c in windows.columns)
    n = len(windows)
    work, id_column = _renamed(windows)

    missing = set(REQUIRED) - set(work.columns)
    if missing:
        errors.append(Issue(
            "missing_columns",
            f"The windows table is missing required columns: {', '.join(sorted(missing))}"
            + (_ID_HINT if "pid" in missing else ""),
            count=len(missing)))
    if n == 0:
        errors.append(Issue("empty", "The windows table has no rows"))

    n_participants = n_labels = None
    present_keys = pd.Series(True, index=work.index)
    texts: dict[str, pd.Series] = {}
    for col, code, what in (("pid", "pid_missing", "Missing pid"),
                            ("window", "window_missing", "Missing window label")):
        if col not in work.columns:
            continue
        blank = _cohort._blank(work[col])
        if blank.any():
            errors.append(_cohort._rows_issue(code, blank, what, col))
        texts[col] = _text(work[col])
        present_keys &= ~blank
    if "pid" in texts:
        n_participants = int(texts["pid"][~_cohort._blank(work["pid"])].nunique())
    if "window" in texts:
        n_labels = int(texts["window"][~_cohort._blank(work["window"])].nunique())

    date_format = None
    date_range: dict[str, str | None] = {"min": None, "max": None}
    present = [c for c in _cohort.DATE_COLUMNS if c in work.columns]
    if present:
        dates = pd.DataFrame({c: work[c] for c in present})
        try:
            date_format = _cohort._coerce_dates(dates)
        except CohortError as e:
            errors.append(Issue(e.code or "date_format", str(e)))
        else:
            for c in present:
                blank = dates[c].isna()
                if blank.any():
                    errors.append(_cohort._rows_issue("date_missing", blank, f"Blank {c}", c))
            if len(present) == 2:
                order = (dates["endDate"] < dates["startDate"]).fillna(False).astype(bool)
                if order.any():
                    errors.append(_cohort._rows_issue("date_order", order,
                                                      "endDate before startDate", None))
            stacked = pd.concat([dates[c] for c in present]).dropna()
            if not stacked.empty:
                date_range = {"min": stacked.min().strftime("%Y-%m-%d"),
                              "max": stacked.max().strftime("%Y-%m-%d")}

    if len(texts) == 2:
        pairs = pd.DataFrame({"pid": texts["pid"], "window": texts["window"]})
        repeated = pairs.duplicated(keep="first") & present_keys
        if repeated.any():
            errors.append(_cohort._rows_issue(
                "window_duplicate", repeated,
                "The same window label is repeated for one participant", None))

    return WindowsReport(n_rows=n, n_participants=n_participants, n_labels=n_labels,
                         columns=columns, id_column=id_column, date_format=date_format,
                         date_range=date_range, errors=tuple(errors))


# ---------------------------------------------------------------------------
# expand / collapse
# ---------------------------------------------------------------------------

def _dated(df: pd.DataFrame) -> pd.DataFrame:
    """The two date columns of `df`, parsed (a new frame; `df` is not modified)."""
    dates = pd.DataFrame({c: df[c] for c in _cohort.DATE_COLUMNS})
    _cohort._coerce_dates(dates)
    return dates


def expand(cohort: pd.DataFrame, windows: pd.DataFrame) -> Expansion:
    """Cut the cohort's location episodes to each participant's windows.

    ``cohort`` is a cohort table (:func:`spacescans.cohort.validate` passes
    it); ``windows`` is checked with :func:`validate` first. Neither is
    modified. A piece is the days a location episode and a window of the same
    participant share (first and last day included); a location episode with a
    blank date makes no piece. Each row of ``windows`` gets a key
    (:data:`KEY_PREFIX` and its 0-based position, zero-padded), which the
    pieces carry as ``pid``.

    ``stats`` counts: ``windows`` (rows), ``window_participants`` (distinct
    ids in the windows table), ``sub_episodes`` (pieces),
    ``windows_without_episodes`` (rows no location episode overlaps, among
    them ``windows_unknown_pid`` rows whose id is not in the cohort),
    ``participants_without_windows`` (cohort ids with no window row),
    ``episodes`` (cohort rows), ``episodes_without_windows`` (cohort rows in no
    piece) and ``episodes_without_dates``.

    Raises :class:`WindowsError`: code ``invalid`` for a table :func:`validate`
    refuses, ``no_overlap`` when no window shares a day with a location episode
    of its participant; :class:`~spacescans.cohort.CohortError` when the cohort
    lacks a required column.
    """
    validate(windows).raise_for_errors()
    co, _ = _renamed(cohort)
    missing = set(_cohort.REQUIRED) - set(co.columns)
    if missing:
        raise CohortError(_cohort._missing_columns_message(missing), code="missing_columns")
    win, _ = _renamed(windows)

    w_dates = _dated(win)
    n = len(win)
    width = max(6, len(str(max(n - 1, 0))))
    w = pd.DataFrame({
        "pid": _text(win["pid"]).to_numpy(),
        "window": _text(win["window"]).to_numpy(),
        "w_start": w_dates["startDate"].to_numpy(),
        "w_end": w_dates["endDate"].to_numpy(),
        "_wrow": range(n),
    })
    w["key"] = [f"{KEY_PREFIX}{i:0{width}d}" for i in range(n)]

    c_dates = _dated(co)
    c = pd.DataFrame({
        "pid": _text(co["pid"]).to_numpy(),
        "c_start": c_dates["startDate"].to_numpy(),
        "c_end": c_dates["endDate"].to_numpy(),
        "longitude": co["longitude"].to_numpy(),
        "latitude": co["latitude"].to_numpy(),
        "_crow": range(len(co)),
    })
    undated = c["c_start"].isna() | c["c_end"].isna()

    m = w.merge(c[~undated], on="pid", how="inner")
    start = m["c_start"].where(m["c_start"] >= m["w_start"], m["w_start"])
    end = m["c_end"].where(m["c_end"] <= m["w_end"], m["w_end"])
    m = m.assign(startDate=start, endDate=end)
    m = m[m["startDate"] <= m["endDate"]].sort_values(["_wrow", "_crow"], kind="mergesort")

    cohort_ids = set(c["pid"].dropna())
    window_ids = set(w["pid"])
    stats = {
        "windows": n,
        "window_participants": len(window_ids),
        "sub_episodes": len(m),
        "windows_without_episodes": n - int(m["_wrow"].nunique()),
        "windows_unknown_pid": int((~w["pid"].isin(cohort_ids)).sum()),
        "participants_without_windows": len(cohort_ids - window_ids),
        "episodes": len(c),
        "episodes_without_windows": len(c) - int(m["_crow"].nunique()),
        "episodes_without_dates": int(undated.sum()),
    }
    if m.empty:
        raise WindowsError(
            f"No window shares a day with a location episode of its participant "
            f"({n} window row(s); {stats['windows_unknown_pid']} with an id that is not in "
            "the cohort)", code="no_overlap")

    pieces = pd.DataFrame({
        "pid": m["key"].to_numpy(),
        "startDate": m["startDate"].to_numpy(),
        "endDate": m["endDate"].to_numpy(),
        "longitude": m["longitude"].to_numpy(),
        "latitude": m["latitude"].to_numpy(),
    })
    index = w[["key", "pid", "window"]].reset_index(drop=True)
    return Expansion(cohort=pieces, index=index, stats=stats)


def collapse(table: pd.DataFrame, index: pd.DataFrame, *, key: str = "pid") -> pd.DataFrame:
    """A participant-level table of the cut cohort as one row per window.

    ``table`` has the window keys in its ``key`` column (``pid``, as a
    participant-level result of :attr:`Expansion.cohort` has) and one row per
    key at most; ``index`` is :attr:`Expansion.index`. Returns ``pid``,
    ``window`` and the table's other columns, one row per row of the windows
    table in its order; a window whose key is not in ``table`` has missing
    values. Raises ValueError for a repeated key, a key that is no window's, or
    a value column named ``pid`` or ``window``.
    """
    if key not in table.columns:
        raise ValueError(f"the table has no {key!r} column of window keys")
    keys = table[key].astype(str)
    if keys.duplicated().any():
        raise ValueError("the table has more than one row for a window key")
    if not keys.isin(set(index["key"])).all():
        raise ValueError("the table holds an id that is not a window key")
    values = [c for c in table.columns if c != key]
    clash = [c for c in values if c in OUTPUT_COLUMNS]
    if clash:
        raise ValueError(f"value column(s) named like a key column: {', '.join(clash)}")
    keyed = table.assign(**{key: keys}).rename(columns={key: "key"})
    out = index[["key", "pid", "window"]].merge(keyed, on="key", how="left")
    return out[list(OUTPUT_COLUMNS) + values].reset_index(drop=True)


def describe(stats: Mapping[str, int]) -> list[dict[str, Any]]:
    """The warnings a caller reports for :attr:`Expansion.stats` (counts only)."""
    out: list[dict[str, Any]] = []
    unknown = int(stats.get("windows_unknown_pid", 0))
    uncovered = int(stats.get("windows_without_episodes", 0))
    if unknown:
        out.append({"code": "windows_unknown_pid", "rows": unknown,
                    "message": f"{unknown} window row(s) name a participant id that is not in "
                               "the cohort; they have no values (check that both tables spell "
                               "ids the same way)"})
    if uncovered - unknown > 0:
        out.append({"code": "windows_without_episodes", "rows": uncovered - unknown,
                    "message": f"{uncovered - unknown} window row(s) share no day with a "
                               "location episode of their participant; they have no values"})
    idle = int(stats.get("participants_without_windows", 0))
    if idle:
        out.append({"code": "participants_without_windows", "participants": idle,
                    "message": f"{idle} participant(s) of the cohort have no window row and "
                               "are not in the result"})
    return out
