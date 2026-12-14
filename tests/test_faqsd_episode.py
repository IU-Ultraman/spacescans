"""FAQSD reader: per-episode output and parquet weights.

Two things spacescans-web relies on that the v1 port did not provide:
  * time.output_grouping="episode" keeps one row per (PATID, geoid) so the
    web merge can join on its episode_id; "patient" (or no time block)
    averages across a patient's episodes, as v1 did.
  * source.file may be the web runner's per-task C3 *parquet*; the old
    loader read anything that was not .pkl as CSV.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from spacescans.plugins.readers.faqsd import FAQSDExposureSource

FIPS = 12073001100  # one Tallahassee tract


def _faqsd_dir(tmp_path: Path) -> Path:
    d = tmp_path / "FAQSD"; d.mkdir()
    # Same layout EPA ships (positional columns 0/1/4 are what the reader uses).
    days = pd.date_range("2013-01-01", "2013-01-10")
    o3 = pd.DataFrame({"Date": days.strftime("%Y/%m/%d"), "FIPS": FIPS, "Longitude": -84.3, "Latitude": 30.4,
                       "ozone_daily_8hour_maximum(ppb)": [30.0 + i for i in range(10)], "se": 1.0})
    pm = pd.DataFrame({"Date": days.strftime("%Y/%m/%d"), "FIPS": FIPS, "Longitude": -84.3, "Latitude": 30.4,
                       "pm25_daily_average(ug/m3)": [5.0 + i for i in range(10)], "se": 1.0})
    o3.to_csv(d / "2013_ozone_daily_8hour_maximum.txt", index=False)
    pm.to_csv(d / "2013_pm25_daily_average.txt", index=False)
    return d


def _weights_parquet(tmp_path: Path) -> Path:
    p = tmp_path / "c3_tract_us.parquet"
    # web C3 output shape: geoid = episode id, GEOID10 = tract, value = area weight
    # GEOID10 as the STRING the web C3 step emits (from the shapefile), not
    # the int64 the v1 pkl carried — the reader must reconcile the two.
    pd.DataFrame({"geoid": [0, 1], "GEOID10": [str(FIPS), str(FIPS)], "value": [1.0, 1.0]}).to_parquet(p, index=False)
    return p


def _patients() -> pd.DataFrame:
    # One patient, two episodes (distinct synthetic geoids), different windows.
    return pd.DataFrame({"PATID": ["P1", "P1"], "geoid": [0, 1],
                         "start": ["2013-01-01", "2013-01-06"], "end": ["2013-01-05", "2013-01-10"]})


def _reader(tmp_path: Path, grouping: str | None) -> FAQSDExposureSource:
    cfg = SimpleNamespace(
        source=SimpleNamespace(file=str(_weights_parquet(tmp_path))),
        exposure=SimpleNamespace(file=str(_faqsd_dir(tmp_path))),
        time=None if grouping is None else SimpleNamespace(output_grouping=grouping),
    )
    return FAQSDExposureSource(cfg)


def test_episode_grouping_keeps_one_row_per_episode(tmp_path: Path) -> None:
    out = _reader(tmp_path, "episode").compute_patient_exposure(_patients())
    assert list(out.columns) == ["PATID", "geoid", "o3", "pm25"]
    assert len(out) == 2
    by = out.set_index("geoid")
    # episode 0 = days 1–5 → o3 mean of 30..34 = 32 ; episode 1 = days 6–10 → 37
    assert by.loc[0, "o3"] == pytest.approx(32.0)
    assert by.loc[1, "o3"] == pytest.approx(37.0)
    assert by.loc[0, "pm25"] == pytest.approx(7.0)


@pytest.mark.parametrize("grouping", ["patient", None], ids=["patient", "no-time-block"])
def test_patient_grouping_collapses_episodes(tmp_path: Path, grouping) -> None:
    out = _reader(tmp_path, grouping).compute_patient_exposure(_patients())
    assert list(out.columns) == ["PATID", "o3", "pm25"]
    assert len(out) == 1
    assert out.loc[0, "o3"] == pytest.approx(34.5)   # mean over all 10 days


def test_parquet_weights_are_read_as_parquet(tmp_path: Path) -> None:
    r = _reader(tmp_path, "episode")
    w = r._load_weights(tmp_path)
    assert set(w.columns) == {"geoid", "GEOID10", "value"}
    assert w["GEOID10"].dtype == "int64"        # string in the parquet, int after loading
    assert w["GEOID10"].iloc[0] == FIPS


def test_refuses_when_no_file_year_overlaps_cohort(tmp_path: Path) -> None:
    """The exact failure that once slipped through: files for 2013 only, a
    cohort in 2017. The join matches nothing; the reader must say so."""
    r = _reader(tmp_path, "episode")
    patients_2017 = pd.DataFrame({"PATID": ["P1"], "geoid": [0],
                                  "start": ["2017-01-01"], "end": ["2017-06-30"]})
    with pytest.raises(FileNotFoundError, match=r"2017-2017.*files present for \[2013\]"):
        r.compute_patient_exposure(patients_2017)


def test_warns_when_some_cohort_years_are_missing(tmp_path: Path) -> None:
    r = _reader(tmp_path, "episode")
    spans_two_years = pd.DataFrame({"PATID": ["P1"], "geoid": [0],
                                    "start": ["2013-01-01"], "end": ["2014-01-10"]})
    with pytest.warns(UserWarning, match=r"cohort years \[2014\] have no file"):
        out = r.compute_patient_exposure(spans_two_years)
    assert len(out) == 1          # the 2013 days still link


def test_refuses_when_tracts_match_nothing(tmp_path: Path) -> None:
    r = _reader(tmp_path, "episode")
    pd.DataFrame({"geoid": [0, 1], "GEOID10": ["99999999999", "99999999999"], "value": [1.0, 1.0]}).to_parquet(
        Path(r.config.source.file), index=False)
    with pytest.raises(ValueError, match="matched nothing"):
        r.compute_patient_exposure(_patients())


# --- years: the files on disk for the linked years, read for the cohort's years only ---

def _write_year(d: Path, year: int, start: str, o3_first: float, pm_first: float, days: int = 10) -> None:
    dates = pd.date_range(start, periods=days)
    o3 = pd.DataFrame({"Date": dates.strftime("%Y/%m/%d"), "FIPS": FIPS, "Longitude": -84.3, "Latitude": 30.4,
                       "ozone_daily_8hour_maximum(ppb)": [o3_first + i for i in range(days)], "se": 1.0})
    pm = pd.DataFrame({"Date": dates.strftime("%Y/%m/%d"), "FIPS": FIPS, "Longitude": -84.3, "Latitude": 30.4,
                       "pm25_daily_average(ug/m3)": [pm_first + i for i in range(days)], "se": 1.0})
    o3.to_csv(d / f"{year}_ozone_daily_8hour_maximum.txt", index=False)
    pm.to_csv(d / f"{year}_pm25_daily_average.txt", index=False)


def test_links_a_year_after_2019_when_its_files_are_present(tmp_path: Path) -> None:
    """The reader once held the 2013-2019 file names; a later year's files were never opened."""
    r = _reader(tmp_path, "episode")
    _write_year(Path(r.config.exposure.file), 2021, "2021-03-01", 40.0, 8.0)
    patients = pd.DataFrame({"PATID": ["P1"], "geoid": [0], "start": ["2021-03-01"], "end": ["2021-03-05"]})
    out = r.compute_patient_exposure(patients)
    assert out.loc[0, "o3"] == pytest.approx(42.0)       # 40..44
    assert out.loc[0, "pm25"] == pytest.approx(10.0)     # 8..12


def test_reads_only_the_files_of_the_years_the_cohort_spans(tmp_path: Path, monkeypatch) -> None:
    import spacescans.plugins.readers.faqsd as mod
    r = _reader(tmp_path, "episode")
    _write_year(Path(r.config.exposure.file), 2014, "2014-01-01", 50.0, 9.0)
    seen: list[str] = []
    real_o3, real_pm = mod._read_o3, mod._read_pm25
    monkeypatch.setattr(mod, "_read_o3", lambda p: (seen.append(Path(p).name), real_o3(p))[1])
    monkeypatch.setattr(mod, "_read_pm25", lambda p: (seen.append(Path(p).name), real_pm(p))[1])
    out = r.compute_patient_exposure(_patients())                  # both episodes lie in 2013
    assert sorted(seen) == ["2013_ozone_daily_8hour_maximum.txt", "2013_pm25_daily_average.txt"]
    assert out.set_index("geoid").loc[0, "o3"] == pytest.approx(32.0)


def test_the_configured_years_decide_which_files_are_linked(tmp_path: Path) -> None:
    """time.years is the catalog's window: a file of another year on disk is not linked."""
    r = _reader(tmp_path, "episode")
    r.config.time.years = [2013]
    _write_year(Path(r.config.exposure.file), 2014, "2014-01-01", 50.0, 9.0)
    spans = pd.DataFrame({"PATID": ["P1"], "geoid": [0], "start": ["2013-01-06"], "end": ["2014-01-05"]})
    with pytest.warns(UserWarning, match=r"cohort years \[2014\] are outside the linked years"):
        out = r.compute_patient_exposure(spans)
    assert out.loc[0, "o3"] == pytest.approx(37.0)       # 2013-01-06..10 only: 35..39


def test_a_year_with_only_its_ozone_file_still_links_ozone(tmp_path: Path) -> None:
    """Each measure is read from the files it has: a year whose PM2.5 file is absent gives
    ozone and an empty PM2.5, as before the files were looked up by year."""
    r = _reader(tmp_path, "episode")
    d = Path(r.config.exposure.file)
    _write_year(d, 2014, "2014-01-01", 50.0, 9.0)
    (d / "2014_pm25_daily_average.txt").unlink()
    patients = pd.DataFrame({"PATID": ["P1", "P2"], "geoid": [0, 1],
                             "start": ["2013-01-01", "2014-01-01"], "end": ["2013-01-05", "2014-01-05"]})
    with pytest.warns(UserWarning, match=r"cohort years \[2014\] have no file"):
        out = r.compute_patient_exposure(patients).set_index("PATID")
    assert out.loc["P1", "o3"] == pytest.approx(32.0) and out.loc["P1", "pm25"] == pytest.approx(7.0)
    assert out.loc["P2", "o3"] == pytest.approx(52.0)        # 50..54
    assert pd.isna(out.loc["P2", "pm25"])
