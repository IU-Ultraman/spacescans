"""The years a linkage step reads: the configured ones a cohort's episodes overlap.

A catalog source's template lists every year the catalog covers. A reader that
loaded all of them made a run's cost follow the catalog, not the cohort: adding
later years to the catalog would slow every study, including those that end
before them. Years no episode touches add nothing to a date join, so leaving
them out does not change a linked value.
"""
from __future__ import annotations

import pandas as pd

from spacescans.linkage.helpers import cohort_years


def _patients(*spans: tuple[str, str]) -> pd.DataFrame:
    return pd.DataFrame({"PATID": [f"P{i}" for i in range(len(spans))],
                         "geoid": list(range(len(spans))),
                         "start": [s for s, _ in spans], "end": [e for _, e in spans]})


def test_only_the_years_an_episode_overlaps_in_the_configured_order() -> None:
    patients = _patients(("2014-02-26", "2016-07-21"), ("2018-03-01", "2018-12-31"))
    assert cohort_years(patients, list(range(2013, 2024))) == [2014, 2015, 2016, 2018]


def test_a_year_between_two_episodes_is_left_out() -> None:
    patients = _patients(("2013-01-01", "2013-06-30"), ("2019-07-01", "2019-12-31"))
    assert cohort_years(patients, list(range(2013, 2020))) == [2013, 2019]


def test_dates_given_as_timestamps_and_blank_dates() -> None:
    patients = pd.DataFrame({"PATID": ["a", "b"], "geoid": [0, 1],
                             "start": pd.to_datetime(["2020-05-01", None]),
                             "end": pd.to_datetime(["2021-01-15", "2022-01-01"])})
    assert cohort_years(patients, list(range(2013, 2026))) == [2020, 2021]


def test_no_overlap_returns_the_configured_years_unchanged() -> None:
    """An empty list would mean "every file" to a reader: keep what was configured."""
    patients = _patients(("2030-01-01", "2030-12-31"))
    years = [2013, 2014, 2015]
    assert cohort_years(patients, years) == years


def test_no_configured_years_stay_as_given() -> None:
    patients = _patients(("2014-01-01", "2014-12-31"))
    assert cohort_years(patients, None) is None
    assert cohort_years(patients, []) == []
