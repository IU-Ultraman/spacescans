"""spacescans.windows: exposure windows per participant (validate, expand, collapse).

A windows table names, for each participant, the periods to average exposures over
(trimesters, the year before a diagnosis, ...). ``expand`` cuts the cohort's location
episodes to each window and gives every window row its own key, so the engine's
participant-level aggregation, run on the cut episodes, returns one value per window;
``collapse`` puts the keys back as ``pid`` and ``window``. No cohort value appears in a
message: errors name row numbers.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from spacescans import cohort, windows


def _cohort(**overrides) -> pd.DataFrame:
    """A moved during pregnancy (two addresses); B stayed; C has no window."""
    df = pd.DataFrame({
        "pid": ["A", "A", "B", "C"],
        "startDate": ["2015-01-01", "2015-05-11", "2014-01-01", "2016-01-01"],
        "endDate": ["2015-05-10", "2016-12-31", "2018-12-31", "2016-12-31"],
        "longitude": [-86.15, -86.20, -93.00, -122.40],
        "latitude": [39.77, 39.80, 45.00, 37.70],
    })
    for k, v in overrides.items():
        df[k] = v
    return df


def _windows(**overrides) -> pd.DataFrame:
    df = pd.DataFrame({
        "pid": ["A", "A", "A", "B"],
        "window": ["T1", "T2", "T3", "T1"],
        "startDate": ["2015-03-01", "2015-06-01", "2015-09-01", "2016-02-01"],
        "endDate": ["2015-05-31", "2015-08-31", "2015-12-05", "2016-04-30"],
    })
    for k, v in overrides.items():
        df[k] = v
    return df


def _codes(issues):
    return [i.code for i in issues]


# ---------------------------------------------------------------------------
# validate()
# ---------------------------------------------------------------------------


def test_a_clean_windows_table_validates():
    rep = windows.validate(_windows())
    assert rep.ok and not rep.errors
    assert (rep.n_rows, rep.n_participants, rep.n_labels) == (4, 2, 3)
    assert rep.date_range == {"min": "2015-03-01", "max": "2016-04-30"}
    rep.raise_for_errors()                     # no-op
    json.dumps(rep.as_dict())                  # serialisable for the bridge and the web


def test_patid_alias_and_us_dates_are_accepted_without_mutation():
    df = _windows().rename(columns={"pid": "PATID"})
    df["startDate"] = ["3/1/2015", "6/1/2015", "9/1/2015", "2/1/2016"]
    df["endDate"] = ["5/31/2015", "8/31/2015", "12/5/2015", "4/30/2016"]
    before = df.copy()
    rep = windows.validate(df)
    assert rep.ok and rep.id_column == "PATID" and rep.date_format == "%m/%d/%Y"
    pd.testing.assert_frame_equal(df, before)


def test_missing_columns_are_named():
    rep = windows.validate(_windows().drop(columns=["window", "endDate"]))
    assert _codes(rep.errors) == ["missing_columns"]
    assert "endDate" in rep.errors[0].message and "window" in rep.errors[0].message
    with pytest.raises(windows.WindowsError) as exc:
        rep.raise_for_errors()
    assert exc.value.kind == "cohort" and isinstance(exc.value, cohort.CohortError)


def test_an_empty_table_is_an_error():
    rep = windows.validate(_windows().iloc[0:0])
    assert "empty" in _codes(rep.errors)


def test_blank_ids_labels_and_dates_are_errors_with_row_numbers():
    df = _windows(pid=["A", " ", "A", None], window=["T1", "T2", "", "T1"],
                  startDate=["2015-03-01", "2015-06-01", "2015-09-01", ""])
    rep = windows.validate(df)
    by_code = {i.code: i for i in rep.errors}
    assert by_code["pid_missing"].rows == (2, 4)
    assert by_code["window_missing"].rows == (3,)
    assert by_code["date_missing"].rows == (4,) and by_code["date_missing"].column == "startDate"


def test_a_window_that_ends_before_it_starts_is_an_error():
    rep = windows.validate(_windows(endDate=["2015-02-01", "2015-08-31", "2015-12-05", "2016-04-30"]))
    assert _codes(rep.errors) == ["date_order"] and rep.errors[0].rows == (1,)


def test_unreadable_dates_are_an_error_that_quotes_no_value():
    rep = windows.validate(_windows(startDate=["1 March 2015", "x", "y", "z"]))
    assert _codes(rep.errors) == ["date_format"]
    assert "March" not in rep.errors[0].message


def test_a_repeated_participant_and_label_is_an_error():
    rep = windows.validate(_windows(window=["T1", "T1", "T3", "T1"]))
    assert _codes(rep.errors) == ["window_duplicate"] and rep.errors[0].rows == (2,)
    # the same label for another participant is what a windows table is made of
    assert windows.validate(_windows(window=["T1", "T2", "T3", "T1"])).ok


def test_numeric_ids_and_labels_are_matched_as_text():
    df = _windows(pid=[7, 7, 7, 8.0], window=[1, 2, 3, 1])
    rep = windows.validate(df)
    assert rep.ok and rep.n_participants == 2 and rep.n_labels == 3


# ---------------------------------------------------------------------------
# expand()
# ---------------------------------------------------------------------------


def test_episodes_are_cut_to_each_window_with_inclusive_dates():
    ex = windows.expand(_cohort(), _windows())
    sub = ex.cohort
    assert list(sub.columns) == ["pid", "startDate", "endDate", "longitude", "latitude"]
    # A/T1 spans the move: two pieces; A/T2 and A/T3 are at the second address; B/T1 one piece
    assert sub["pid"].tolist() == [ex.index["key"][0]] * 2 + list(ex.index["key"][1:])
    got = [(s.strftime("%Y-%m-%d"), e.strftime("%Y-%m-%d"), lon)
           for s, e, lon in zip(sub["startDate"], sub["endDate"], sub["longitude"])]
    assert got == [
        ("2015-03-01", "2015-05-10", -86.15),   # A, T1, first address: 71 days
        ("2015-05-11", "2015-05-31", -86.20),   # A, T1, second address: 21 days
        ("2015-06-01", "2015-08-31", -86.20),
        ("2015-09-01", "2015-12-05", -86.20),
        ("2016-02-01", "2016-04-30", -93.00),
    ]
    assert ex.index[["pid", "window"]].values.tolist() == [["A", "T1"], ["A", "T2"], ["A", "T3"],
                                                            ["B", "T1"]]
    assert ex.index["key"].is_unique and ex.index["key"].str.match(r"^w\d{6,}$").all()
    assert ex.stats == {"windows": 4, "window_participants": 2, "sub_episodes": 5,
                        "windows_without_episodes": 0, "windows_unknown_pid": 0,
                        "participants_without_windows": 1, "episodes": 4,
                        "episodes_without_windows": 1, "episodes_without_dates": 0}
    assert cohort.validate(sub).ok                 # the cut cohort is a cohort


def test_one_shared_day_makes_a_one_day_piece_and_no_shared_day_makes_none():
    w = pd.DataFrame({"pid": ["C", "C"], "window": ["edge", "before"],
                      "startDate": ["2015-06-01", "2015-01-01"],
                      "endDate": ["2016-01-01", "2015-12-31"]})
    ex = windows.expand(_cohort(), w)
    assert len(ex.cohort) == 1
    assert ex.cohort["startDate"].iloc[0] == ex.cohort["endDate"].iloc[0] == pd.Timestamp("2016-01-01")
    assert ex.stats["windows_without_episodes"] == 1 and ex.stats["windows_unknown_pid"] == 0


def test_windows_may_overlap_and_each_gets_its_own_pieces():
    w = pd.DataFrame({"pid": ["B", "B"], "window": ["T1", "pregnancy"],
                      "startDate": ["2016-02-01", "2016-02-01"],
                      "endDate": ["2016-04-30", "2016-11-07"]})
    ex = windows.expand(_cohort(), w)
    assert len(ex.cohort) == 2 and ex.cohort["pid"].tolist() == ex.index["key"].tolist()
    assert (ex.cohort["endDate"] - ex.cohort["startDate"]).dt.days.add(1).tolist() == [90, 281]


def test_unknown_participants_and_uncovered_windows_are_counted_not_dropped():
    w = _windows(pid=["A", "A", "Z", "B"],
                 startDate=["2015-03-01", "2019-06-01", "2015-09-01", "2016-02-01"],
                 endDate=["2015-05-31", "2019-08-31", "2015-12-05", "2016-04-30"])
    ex = windows.expand(_cohort(), w)
    assert len(ex.index) == 4                       # every window row keeps its place
    assert ex.stats["windows_without_episodes"] == 2 and ex.stats["windows_unknown_pid"] == 1
    assert set(ex.cohort["pid"]) == {ex.index["key"][0], ex.index["key"][3]}


def test_ids_match_as_text_and_leading_zeros_stay_distinct():
    co = _cohort(pid=[7, 7, 8, 9])
    ex = windows.expand(co, _windows(pid=["7", "7", "7", 8.0]))
    assert ex.stats["windows_unknown_pid"] == 0 and ex.index["pid"].tolist() == ["7", "7", "7", "8"]
    ex = windows.expand(_cohort(pid=["007", "007", "8", "9"]), _windows(pid=["7", "7", "7", "8"]))
    assert ex.stats["windows_unknown_pid"] == 3


def test_episodes_without_dates_take_no_part():
    co = _cohort(endDate=["2015-05-10", "", "2018-12-31", "2016-12-31"])
    ex = windows.expand(co, _windows())
    assert ex.stats["episodes_without_dates"] == 1
    assert ex.stats["windows_without_episodes"] == 2    # A's T2 and T3 lay in the undated episode
    assert len(ex.cohort) == 2


def test_no_window_overlapping_any_episode_is_an_error():
    w = _windows(pid=["Z", "Z", "Z", "Z"], window=["a", "b", "c", "d"])
    with pytest.raises(windows.WindowsError) as exc:
        windows.expand(_cohort(), w)
    assert exc.value.code == "no_overlap" and "Z" not in str(exc.value)
    assert "spells participant ids" in exc.value.to_dict()["hint"]


def test_expand_refuses_an_invalid_table_with_row_numbers():
    with pytest.raises(windows.WindowsError) as exc:
        windows.expand(_cohort(), _windows(window=["T1", "T1", "T3", "T1"]))
    assert exc.value.code == "invalid" and exc.value.issues[0].rows == (2,)
    assert exc.value.to_dict()["hint"].startswith("fix the rows")


def test_expand_modifies_neither_table_and_accepts_a_patid_cohort():
    co, w = _cohort().rename(columns={"pid": "PATID"}), _windows()
    co2, w2 = co.copy(), w.copy()
    ex = windows.expand(co, w)
    pd.testing.assert_frame_equal(co, co2)
    pd.testing.assert_frame_equal(w, w2)
    assert ex.stats["sub_episodes"] == 5


# ---------------------------------------------------------------------------
# collapse()
# ---------------------------------------------------------------------------


def test_collapse_returns_one_row_per_window_in_the_tables_order():
    w = _windows(pid=["A", "A", "Z", "B"])
    ex = windows.expand(_cohort(), w)
    keys = ex.cohort["pid"].drop_duplicates().tolist()
    table = pd.DataFrame({"pid": keys[::-1], "noise": [3.0, 1.0, 2.0][:len(keys)][::-1],
                          "ndi": [0.3, np.nan, 0.2][:len(keys)][::-1]})
    out = windows.collapse(table, ex.index)
    assert list(out.columns) == ["pid", "window", "noise", "ndi"]
    assert out[["pid", "window"]].values.tolist() == [["A", "T1"], ["A", "T2"], ["Z", "T3"],
                                                      ["B", "T1"]]
    assert np.isnan(out["noise"].iloc[2])           # Z is not in the cohort: a row, no value
    assert out["noise"].notna().sum() == len(keys)


def test_collapse_refuses_a_table_that_is_not_keyed_by_window():
    ex = windows.expand(_cohort(), _windows())
    keys = ex.cohort["pid"].drop_duplicates().tolist()
    with pytest.raises(ValueError, match="more than one row"):
        windows.collapse(pd.DataFrame({"pid": keys + keys[:1], "x": 1.0}), ex.index)
    with pytest.raises(ValueError, match="not a window key"):
        windows.collapse(pd.DataFrame({"pid": ["A"], "x": [1.0]}), ex.index)


def test_the_window_column_name_is_reserved():
    assert windows.OUTPUT_COLUMNS == ("pid", "window")


# ---------------------------------------------------------------------------
# reading a file
# ---------------------------------------------------------------------------


def test_read_table_keeps_ids_and_labels_as_text(tmp_path):
    p = tmp_path / "windows.csv"
    p.write_text("PATID,window,startDate,endDate\n007,1,2015-03-01,2015-05-31\n")
    df = windows.read_table(p)
    assert df["PATID"].tolist() == ["007"] and df["window"].tolist() == ["1"]
    q = tmp_path / "windows.parquet"
    _windows().to_parquet(q, index=False)
    assert windows.read_table(q)["window"].tolist() == ["T1", "T2", "T3", "T1"]
    with pytest.raises(windows.WindowsError) as exc:
        windows.read_table(tmp_path / "windows.xlsx")
    assert exc.value.code == "file"
