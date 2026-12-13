"""tools/provider_check.py: the weekly check that every provider and the mirror still serve the data.

No network: a fake transport answers each URL.
"""
from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

_TOOL = Path(__file__).resolve().parents[1] / "tools" / "provider_check.py"


@pytest.fixture(scope="module")
def pc():
    spec = importlib.util.spec_from_file_location("provider_check", _TOOL)
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve the module's (postponed) annotations through sys.modules.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


@dataclass
class FakeResponse:
    status: int
    url: str
    body: bytes = b""
    closed: bool = False

    def read(self, n=-1):
        return self.body if n is None or n < 0 else self.body[:n]

    def close(self):
        self.closed = True

    def header(self, name, default=None):
        return default


class FakeTransport:
    """Answers from a table: url -> (status, body[, final url]), an exception, or a list of those
    used one per request (the last one repeats); anything else is a 404."""

    def __init__(self, table):
        self.table = table
        self.requests = []

    def open(self, url, *, method="GET", headers=None, follow_redirects=True):
        self.requests.append((method, url, dict(headers or {})))
        entry = self.table.get(url)
        if isinstance(entry, list):
            n = sum(1 for r in self.requests if r[1] == url) - 1
            entry = entry[min(n, len(entry) - 1)]
        if entry is None:
            return FakeResponse(404, url, b"not found")
        if isinstance(entry, Exception):
            raise entry
        status, body, *final = entry
        return FakeResponse(status, final[0] if final else url, body)


def no_sleep(seconds):
    pass


HDF5 = bytes.fromhex("894844460d0a1a0a")


def test_a_file_that_starts_with_its_signature_passes(pc):
    t = FakeTransport({"https://x/a.nc": (206, HDF5 + b"rest")})
    c = pc.check_file(t, "https://x/a.nc", "894844460d0a1a0a", dataset="acag")
    assert c.ok and not c.warn
    method, url, headers = t.requests[0]
    assert method == "GET" and headers.get("Range") == "bytes=0-63"


def test_a_200_answer_that_is_not_the_file_fails(pc):
    # EPA's server answers an unpublished FAQSD year with HTTP 200 and the text FAILED.
    t = FakeTransport({"https://epa/2023.txt.gz": (200, b"FAILED\n")})
    c = pc.check_file(t, "https://epa/2023.txt.gz", "1f8b", dataset="faqsd")
    assert not c.ok
    assert "FAILED" in c.detail and "1f8b" in c.detail


def test_a_missing_file_fails_with_its_status(pc):
    c = pc.check_file(FakeTransport({}), "https://x/gone.hdf", "0e031301", dataset="temis_uv_raw")
    assert not c.ok and "404" in c.detail


def test_a_network_error_is_a_failure_not_a_crash(pc):
    t = FakeTransport({"https://x/a.nc": OSError("connection reset")})
    c = pc.check_file(t, "https://x/a.nc", "894844460d0a1a0a", dataset="acag", sleep=no_sleep)
    assert not c.ok and "connection reset" in c.detail


def test_a_page_that_moved_to_another_site_is_a_warning(pc):
    t = FakeTransport({"https://old.example/acag/": (200, b"<html>", "https://www.new.example/")})
    c = pc.check_page(t, "https://old.example/acag/", dataset="acag")
    assert c.ok and c.warn and "www.new.example" in c.detail


def test_a_page_on_the_same_site_after_a_redirect_is_fine(pc):
    t = FakeTransport({"https://a.example/x": (200, b"<html>", "https://a.example/x/")})
    c = pc.check_page(t, "https://a.example/x", dataset="d")
    assert c.ok and not c.warn


def test_a_page_that_answers_gone_fails_without_a_retry(pc):
    t = FakeTransport({"https://a.example/x": (410, b"gone")})
    c = pc.check_page(t, "https://a.example/x", dataset="d", sleep=no_sleep)
    assert not c.ok and "410" in c.detail and len(t.requests) == 1


def test_a_page_behind_a_login_counts_as_reachable(pc):
    t = FakeTransport({"https://eog.example/annual/": (401, b"")})
    c = pc.check_page(t, "https://eog.example/annual/", dataset="vnl", login_ok=True)
    assert c.ok and "login" in c.detail


@dataclass
class RF:
    url: str
    target: str


def test_small_lists_are_checked_in_full(pc):
    files = [RF(f"https://x/{i}", f"FAQSD/C4/{i}.txt") for i in range(14)]
    assert pc.sample_files(files) == files


def test_large_lists_are_sampled_one_file_per_folder(pc):
    files = [RF(f"https://x/{v}/{y}/{d}", f"T/{v}/{y}/{d}.hdf")
             for v in ("a", "b") for y in range(2013, 2020) for d in range(30)]
    picked = pc.sample_files(files, limit=30)
    folders = {f.target.rsplit("/", 1)[0] for f in picked}
    assert len(picked) == 14 and len(folders) == 14


def test_sampling_spreads_over_folders_when_there_are_too_many(pc):
    files = [RF(f"https://x/{i}/{j}", f"T/{i}/{j}") for i in range(100) for j in range(2)]
    picked = pc.sample_files(files, limit=30)
    assert len(picked) == 30
    assert picked[0].target.startswith("T/0/") and picked[-1].target.startswith("T/99/")


def test_a_listing_with_too_few_files_fails(pc):
    c = pc.check_count("acag", listed=2900, expected=2912)
    assert not c.ok and "2,900" in c.detail and "2,912" in c.detail
    assert pc.check_count("acag", listed=2912, expected=2912).ok


def test_a_server_error_is_retried_once(pc):
    t = FakeTransport({"https://x/a.nc": [(503, b"busy"), (206, HDF5)]})
    c = pc.check_file(t, "https://x/a.nc", "894844460d0a1a0a", dataset="acag", sleep=no_sleep)
    assert c.ok and len(t.requests) == 2


def test_a_file_that_keeps_failing_is_a_failure(pc):
    t = FakeTransport({"https://x/a.nc": OSError("timed out")})
    c = pc.check_file(t, "https://x/a.nc", "894844460d0a1a0a", dataset="acag", sleep=no_sleep)
    assert not c.ok and len(t.requests) == 2


def test_a_page_whose_server_is_down_is_a_warning(pc):
    # irma.nps.gov answered 502 for every page on 2026-12-13: an outage, not a move.
    t = FakeTransport({"https://irma.example/p": (502, b"Bad Gateway")})
    c = pc.check_page(t, "https://irma.example/p", dataset="noise_rasters", sleep=no_sleep)
    assert c.ok and c.warn and "502" in c.detail and len(t.requests) == 2


def test_a_page_that_is_gone_fails(pc):
    c = pc.check_page(FakeTransport({}), "https://a.example/gone", dataset="d", sleep=no_sleep)
    assert not c.ok and "404" in c.detail


def test_tiger_is_sampled_by_one_county_file_per_year(pc):
    urls = pc.tiger_sample_urls([2013, 2017])
    assert urls == ["https://www2.census.gov/geo/tiger/TIGER2013/ROADS/tl_2013_18097_roads.zip",
                    "https://www2.census.gov/geo/tiger/TIGER2017/ROADS/tl_2017_18097_roads.zip"]


def test_requests_to_one_site_are_spaced(pc):
    waits = []
    clock = iter([0.0, 0.2, 0.2, 5.0]).__next__
    t = pc.PoliteTransport(FakeTransport({}), delay=1.0, sleep=waits.append, clock=clock)
    t.open("https://a.example/1")
    t.open("https://a.example/2")      # 0.2 s after the first: waits the rest of the second
    t.open("https://b.example/1")      # another site: no wait
    assert waits == [pytest.approx(0.8)]


def test_the_report_lists_failures_first_and_the_exit_code_follows(pc):
    checks = [
        pc.Check("provider files", "faqsd", "https://epa/2023.txt.gz", ok=False,
                 detail="HTTP 200 but the body starts b'FAILED\\n'"),
        pc.Check("pages", "acag", "https://old.example/", ok=True, warn=True,
                 detail="redirects to another site: https://www.new.example/"),
        pc.Check("mirror", "noise_v1.tar.gz", "", ok=True),
    ]
    report = pc.Report(checks=checks, started="2026-12-14T13:00:00Z")
    md = report.markdown()
    assert md.index("Failed") < md.index("Warnings")
    assert "faqsd" in md and "FAILED" in md and "www.new.example" in md
    assert "3 checks: 1 failed, 1 warning" in md
    assert report.exit_code() == 1
    assert pc.Report(checks=checks[1:], started="x").exit_code() == 0
