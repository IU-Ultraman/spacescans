"""Exposure windows on real catalog data equal one participant-level link per window (opt-in).

``orchestrate.link(..., windows=W)`` runs the golden synth_1k cohort once with four windows
per participant: three consecutive 90-day windows that start 30 days into the participant's
first location episode, and one window covering all three (so windows overlap, straddle
moves and year ends, and run past the end of short histories). The reference is the way a
user would get the same numbers without the feature: for each window label, the cohort's
location episodes cut to that window by plain loops here (not by ``spacescans.windows``) and
linked on their own at the participant level. Every value of the windows table must equal
the reference to 1e-9, and be missing exactly where the reference has no participant row or
no value.

Opt-in: ``SPACESCANS_REAL_DATA_DIR`` (the data root) and ``SPACESCANS_GOLDEN_DIR`` (for the
synth_1k cohort), read at import. ``SPACESCANS_WINDOWS_REAL_VARIABLES`` (comma-separated;
default ``noise,ndi``: a time-invariant raster and a yearly polygon source) picks the
variables; add ``faqsd`` for a daily source (about four more minutes per link). Five links;
run it under the host's heavy lock. No cohort value is printed.
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_DATA_ENV = os.environ.get("SPACESCANS_REAL_DATA_DIR")
_GOLDEN_ENV = os.environ.get("SPACESCANS_GOLDEN_DIR")
DATA = Path(_DATA_ENV) if _DATA_ENV else None
COHORT = Path(_GOLDEN_ENV) / "inputs" / "synth_1k.csv" if _GOLDEN_ENV else None
VARIABLES = [v.strip() for v in
             os.environ.get("SPACESCANS_WINDOWS_REAL_VARIABLES", "noise,ndi").split(",") if v.strip()]
LABELS = ("w1", "w2", "w3", "all")

pytestmark = [
    pytest.mark.slow,
    pytest.mark.geo,
    pytest.mark.extras,
    pytest.mark.skipif(DATA is None or not DATA.is_dir() or COHORT is None
                       or not COHORT.is_file(),
                       reason="opt-in: set SPACESCANS_REAL_DATA_DIR and SPACESCANS_GOLDEN_DIR"),
]


def _cohort() -> pd.DataFrame:
    df = pd.read_csv(COHORT, dtype={"pid": str})
    df = df[["pid", "startDate", "endDate", "longitude", "latitude"]].copy()
    for c in ("startDate", "endDate"):
        df[c] = pd.to_datetime(df[c])
    return df


def _windows(cohort: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for pid, first in cohort.groupby("pid", sort=False)["startDate"].min().items():
        t0 = first + pd.Timedelta(days=30)
        spans = {"w1": (0, 89), "w2": (90, 179), "w3": (180, 269), "all": (0, 269)}
        for label in LABELS:
            a, b = spans[label]
            rows.append((pid, label, t0 + pd.Timedelta(days=a), t0 + pd.Timedelta(days=b)))
    return pd.DataFrame(rows, columns=["pid", "window", "startDate", "endDate"])


def _cut_by_hand(cohort: pd.DataFrame, windows: pd.DataFrame, label: str) -> pd.DataFrame:
    """The cohort cut to each participant's ``label`` window, by a plain loop."""
    span = {r.pid: (r.startDate, r.endDate)
            for r in windows[windows["window"] == label].itertuples(index=False)}
    rows = []
    for r in cohort.itertuples(index=False):
        if r.pid not in span:
            continue
        lo, hi = span[r.pid]
        start, end = max(r.startDate, lo), min(r.endDate, hi)
        if start <= end:
            rows.append((r.pid, start, end, r.longitude, r.latitude))
    return pd.DataFrame(rows, columns=["pid", "startDate", "endDate", "longitude", "latitude"])


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    from spacescans.orchestrate import WeightCache, link

    out = tmp_path_factory.mktemp("windows-real")
    cache = WeightCache(out / "cache", key_format="v2")
    cohort = _cohort()
    windows = _windows(cohort)
    res = link(cohort, VARIABLES, data_dir=DATA, run_dir=out / "windows", cache=cache,
               windows=windows)
    assert res.ok, res.errors
    refs = {}
    for label in LABELS:
        pieces = _cut_by_hand(cohort, windows, label)
        refs[label] = link(pieces, VARIABLES, data_dir=DATA, run_dir=out / f"ref-{label}",
                           cache=cache, output_level="participant")
        assert refs[label].ok, refs[label].errors
    return cohort, windows, res, refs


def test_the_table_has_one_row_per_window_in_order(runs):
    _, windows, res, _ = runs
    assert res.exposures[["pid", "window"]].values.tolist() == windows[["pid", "window"]].values.tolist()
    assert res.windows["windows"] == len(windows)
    assert (res.coverage["windows"] == len(windows)).all()


def test_every_window_value_equals_its_own_participant_level_link(runs):
    _, windows, res, refs = runs
    value_cols = [c for c in res.exposures.columns if c not in ("pid", "window")]
    assert value_cols
    compared = missing = 0
    for label in LABELS:
        got = res.exposures[res.exposures["window"] == label].set_index("pid")[value_cols]
        ref = refs[label].exposures.set_index("pid")
        assert list(ref.columns) == value_cols
        want = ref.reindex(got.index)               # no row in the reference: no location episode
        for col in value_cols:
            a, b = got[col].to_numpy(float), want[col].to_numpy(float)
            assert (np.isnan(a) == np.isnan(b)).all(), (label, col)
            np.testing.assert_allclose(a, b, rtol=0, atol=1e-9, equal_nan=True,
                                       err_msg=f"{label} {col}")
            compared += int((~np.isnan(a)).sum())
            missing += int(np.isnan(a).sum())
    assert compared > 1000, "the comparison covered too few values to mean anything"
    print(f"windows vs per-window links: {compared} values equal to 1e-9, {missing} missing in both")


def test_the_windows_differ_from_each_other_and_from_the_whole_history(runs):
    """Guards the test itself: with identical values in every window it would prove nothing."""
    _, _, res, _ = runs
    value_cols = [c for c in res.exposures.columns if c not in ("pid", "window")]
    wide = res.exposures.pivot(index="pid", columns="window", values=value_cols[-1])
    both = wide[["w1", "w3"]].dropna()
    assert (np.abs(both["w1"] - both["w3"]) > 1e-9).sum() > 10
    assert res.windows["windows_without_episodes"] > 0      # short histories run out
