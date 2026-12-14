#!/usr/bin/env python3
"""Check that every data provider and the project mirror still serve the catalog's data.

Run weekly by .github/workflows/provider-check.yml; also by hand. Uses the packaged data
manifest and the package's own provider listings and transport, so it checks the addresses that
`spacescans data fetch` uses:

* provider-scripted datasets (ACAG, KNMI TEMIS): the remote files the package would download
  are listed (ACAG's S3 listing makes requests; TEMIS's list is built from the manifest). Where the layout declares how many files the catalog needs, a listing with fewer
  fails. Then the first 64 bytes of a sample are read: every file when there are at most 30,
  otherwise one per target folder. A file passes when the server answers 200 or 206 and the
  bytes start with the dataset's signature (`download.magic`); an error page served with 200,
  as EPA's server does for a file it does not have, fails;
* TIGER/Line roads, which the manual instructions send users to: one county file per catalog
  year, read like the files above (a zip signature);
* every dataset's source and terms page: a page that answers is fine; one that is gone (4xx)
  fails; one that now redirects to another site (the sign of a provider moving) and a server
  that is down or busy (5xx or no answer, twice) are warnings;
* the project mirror: the package's mirror check of every mirrored artifact (EPA FAQSD's
  yearly archives among them since 0.3.8).

Requests to one site are at least a second apart, and a 5xx, a 429 or no answer is retried once
after ten seconds.

It does not look for newer years at the providers; that is checked by hand at each catalog
update. Writes a Markdown report (the job summary and the body of the issue) and exits 1 when any
check failed.

    python tools/provider_check.py --report report.md [--json report.json] [--no-mirror]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

SAMPLE_LIMIT = 30
HEAD_BYTES = 64
TIGER_ROAD_FILE = "https://www2.census.gov/geo/tiger/TIGER{year}/ROADS/tl_{year}_{fips}_roads.zip"
TIGER_SAMPLE_COUNTY = "18097"   # Marion County, Indiana
ZIP_MAGIC = "504b0304"


@dataclass
class Check:
    group: str           # "provider files", "pages" or "mirror"
    target: str          # dataset key or artifact name
    url: str
    ok: bool
    warn: bool = False
    detail: str = ""


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)
    started: str = ""

    def failed(self) -> list[Check]:
        return [c for c in self.checks if not c.ok]

    def warnings(self) -> list[Check]:
        return [c for c in self.checks if c.ok and c.warn]

    def exit_code(self) -> int:
        return 1 if self.failed() else 0

    def to_dict(self) -> dict[str, Any]:
        return {"started": self.started, "failed": len(self.failed()),
                "warnings": len(self.warnings()), "checks": [asdict(c) for c in self.checks]}

    def markdown(self) -> str:
        failed, warned = self.failed(), self.warnings()
        n, f, w = len(self.checks), len(failed), len(warned)
        lines = [f"# Provider check, {self.started}", "",
                 f"{n} checks: {f} failed, {w} warning{'' if w == 1 else 's'}.", ""]
        if failed:
            lines += ["## Failed", "", "| Group | Dataset | Address | What happened |",
                      "| --- | --- | --- | --- |"]
            lines += [f"| {_cell(c.group)} | {_cell(c.target)} | {_cell(c.url)} | {_cell(c.detail)} |"
                      for c in failed]
            lines.append("")
        else:
            lines += ["Every provider and the mirror answered as expected.", ""]
        if warned:
            lines += ["## Warnings", ""]
            lines += [f"- {c.group}, {c.target}: {c.url}: {c.detail}" for c in warned]
            lines.append("")
        lines += ["## Passed", ""]
        groups: dict[str, dict[str, int]] = {}
        for c in self.checks:
            if c.ok:
                groups.setdefault(c.group, {}).setdefault(c.target, 0)
                groups[c.group][c.target] += 1
        for g, per in groups.items():
            total = sum(per.values())
            parts = ", ".join(f"{k} {v}" for k, v in per.items()) if len(per) <= 8 else f"{len(per)} targets"
            lines.append(f"- {g}: {total} ({parts})")
        return "\n".join(lines) + "\n"


def _cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


def _site(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


class PoliteTransport:
    """Wraps a transport so that requests to one site are at least ``delay`` seconds apart.

    EPA's and the Census Bureau's servers reject bursts (TIGER2017/ROADS/ answered a burst of
    folder listings on 2026-12-13 with a 200 "Request Rejected" page). Everything else is
    delegated to the wrapped transport.
    """

    def __init__(self, transport: Any, *, delay: float = 1.0, sleep: Any = time.sleep,
                 clock: Any = time.monotonic) -> None:
        self._t, self._delay, self._sleep, self._clock = transport, delay, sleep, clock
        self._last: dict[str, float] = {}

    def open(self, url: str, **kw: Any) -> Any:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        now = self._clock()
        last = self._last.get(host)
        if last is not None and now - last < self._delay:
            self._sleep(self._delay - (now - last))
            now = self._clock()
        self._last[host] = now
        return self._t.open(url, **kw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._t, name)


def _answer(transport: Any, url: str, headers: dict[str, str] | None, nbytes: int,
            sleep: Any, retry_wait: float) -> tuple[int | None, str, bytes, str]:
    """(status, final url, first bytes, error) after at most one retry of a 5xx, a 429 or no answer."""
    status, final, head, error = None, url, b"", ""
    for attempt in (1, 2):
        try:
            resp = transport.open(url, headers=headers) if headers else transport.open(url)
        except Exception as e:  # noqa: BLE001 - every failure is a finding, never a crash
            status, error = None, str(e) or type(e).__name__
        else:
            try:
                status, final, error = resp.status, resp.url, ""
                head = resp.read(nbytes) or b"" if status in (200, 206) else b""
            except Exception as e:  # noqa: BLE001
                status, error = None, f"read failed: {e}"
            finally:
                resp.close()
        transient = status is None or status == 429 or status >= 500
        if not transient or attempt == 2:
            break
        sleep(retry_wait)
    return status, final, head, error


def check_file(transport: Any, url: str, magic: str, *, dataset: str, nbytes: int = HEAD_BYTES,
               group: str = "provider files", sleep: Any = time.sleep,
               retry_wait: float = 10.0) -> Check:
    """Read the first ``nbytes`` of one remote file and compare them with its signature."""
    want = bytes.fromhex(magic) if magic else b""
    status, _, head, error = _answer(transport, url, {"Range": f"bytes=0-{nbytes - 1}"}, nbytes,
                                     sleep, retry_wait)
    if status is None:
        return Check(group, dataset, url, ok=False, detail=f"no answer: {error}")
    if status not in (200, 206):
        return Check(group, dataset, url, ok=False, detail=f"HTTP {status}")
    if want and not head.startswith(want):
        return Check(group, dataset, url, ok=False,
                     detail=f"HTTP {status} but the body starts {head[:16]!r}, "
                            f"not the file signature {magic}")
    return Check(group, dataset, url, ok=True,
                 detail=f"HTTP {status}, signature {magic or 'not checked'}")


def check_page(transport: Any, url: str, *, dataset: str, login_ok: bool = False,
               group: str = "pages", sleep: Any = time.sleep, retry_wait: float = 10.0) -> Check:
    """Open a page. It passes when it answers; a page that is gone (4xx) fails; a server that
    is down or busy (5xx, no answer, twice) and a move to another site are warnings."""
    status, final, _, error = _answer(transport, url, None, 4096, sleep, retry_wait)
    if status is None:
        return Check(group, dataset, url, ok=True, warn=True, detail=f"no answer, twice: {error}")
    if login_ok and status in (401, 403):
        return Check(group, dataset, url, ok=True, detail=f"HTTP {status}: needs a login, as expected")
    if status == 429 or status >= 500:
        return Check(group, dataset, url, ok=True, warn=True,
                     detail=f"HTTP {status}, twice: the site is down or busy")
    if status >= 400:
        return Check(group, dataset, url, ok=False, detail=f"HTTP {status}")
    if _site(final) != _site(url):
        return Check(group, dataset, url, ok=True, warn=True,
                     detail=f"redirects to another site: {final}")
    return Check(group, dataset, url, ok=True, detail=f"HTTP {status}")


def check_count(dataset: str, *, listed: int, expected: int, url: str = "",
                group: str = "provider files") -> Check:
    if listed < expected:
        return Check(group, dataset, url, ok=False,
                     detail=f"the provider lists {listed:,} files; the catalog needs {expected:,}")
    return Check(group, dataset, url, ok=True, detail=f"{listed:,} files listed, {expected:,} needed")


def sample_files(files: Iterable[Any], limit: int = SAMPLE_LIMIT) -> list[Any]:
    """All files when there are at most ``limit``; else the first of each target folder,
    spread evenly over the folders when there are more than ``limit`` of them."""
    files = list(files)
    if len(files) <= limit:
        return files
    first: dict[str, Any] = {}
    for f in files:
        first.setdefault(f.target.rsplit("/", 1)[0], f)
    picks = list(first.values())
    if len(picks) <= limit:
        return picks
    step = (len(picks) - 1) / (limit - 1)
    return [picks[round(i * step)] for i in range(limit)]


def expected_count(man: Any, ds: Any) -> int | None:
    """Files the layout's `count` rules require, or None when the layout declares no count."""
    total, found = 0, False
    for rule in ds.layout:
        if rule.get("rule") == "count" and "expect" in rule:
            found = True
            total += int(rule["expect"]) * len(list(man.expand(rule["dir"], rule.get("vars"))))
    return total if found else None


def tiger_sample_urls(years: Iterable[int]) -> list[str]:
    """One county road file per year (Marion County, Indiana): cheaper than the folder listing,
    which the Census Bureau's firewall rejects when it comes in a burst."""
    return [TIGER_ROAD_FILE.format(year=y, fips=TIGER_SAMPLE_COUNTY) for y in years]


def tiger_years(man: Any) -> list[int]:
    ds = man.datasets.get("tiger_roads_raw")
    if ds is None:
        return []
    return sorted({int(b["year"]) for rule in ds.layout
                   for _, b in man.expand(rule["path"], rule.get("vars")) if "year" in b})


def run(*, manifest: Any = None, transport: Any = None, files: bool = True, pages: bool = True,
        mirror: bool = True, limit: int = SAMPLE_LIMIT, now: str | None = None) -> Report:
    from spacescans.data._mirror import mirror_check
    from spacescans.data._providers import remote_files
    from spacescans.data.manifest import coerce_manifest
    from spacescans.data.transport import Transport

    man = coerce_manifest(manifest)
    t = transport or PoliteTransport(Transport(connect_timeout=30.0, read_timeout=120.0))
    report = Report(started=now or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    checks = report.checks
    if files:
        for key, ds in man.datasets.items():
            if ds.acquire != "provider-scripted" or ds.download is None:
                continue
            where = ds.download.base or ds.download.url
            try:
                listed = list(remote_files(man, ds, transport=t))
            except Exception as e:  # noqa: BLE001
                checks.append(Check("provider files", key, where, ok=False, detail=f"listing failed: {e}"))
                continue
            expected = expected_count(man, ds)
            if expected is not None:
                checks.append(check_count(key, listed=len(listed), expected=expected, url=where))
            for f in sample_files(listed, limit):
                checks.append(check_file(t, f.url, ds.download.magic, dataset=key))
        for url in tiger_sample_urls(tiger_years(man)):
            checks.append(check_file(t, url, ZIP_MAGIC, dataset="tiger_roads_raw"))
    if pages:
        seen: set[str] = set()
        for key, ds in man.datasets.items():
            for url in (ds.source_url, ds.terms.url if ds.terms else ""):
                if url and url not in seen:
                    seen.add(url)
                    checks.append(check_page(t, url, dataset=key, login_ok=bool(ds.terms and ds.terms.account)))
    if mirror:
        try:
            rep = mirror_check(all_artifacts=True, manifest=man, transport=t)
            for c in rep.checks:
                checks.append(Check("mirror", c.artifact, c.url or "", ok=bool(c.passed),
                                    detail=c.detail or (f"HTTP {c.http_status}" if c.http_status else "")))
        except Exception as e:  # noqa: BLE001
            checks.append(Check("mirror", "(all)", "", ok=False, detail=f"mirror check failed: {e}"))
    return report


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--report", type=Path, help="write the Markdown report here (default: stdout)")
    ap.add_argument("--json", type=Path, help="also write the checks as JSON")
    ap.add_argument("--no-files", action="store_true", help="skip the provider files")
    ap.add_argument("--no-pages", action="store_true", help="skip the source and terms pages")
    ap.add_argument("--no-mirror", action="store_true", help="skip the project mirror")
    args = ap.parse_args(argv)
    report = run(files=not args.no_files, pages=not args.no_pages, mirror=not args.no_mirror)
    text = report.markdown()
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    if args.json:
        args.json.write_text(json.dumps(report.to_dict(), indent=1) + "\n", encoding="utf-8")
    failed, warned = report.failed(), report.warnings()
    print(f"{len(report.checks)} checks, {len(failed)} failed, {len(warned)} "
          f"warning{'' if len(warned) == 1 else 's'}", file=sys.stderr)
    return report.exit_code()


if __name__ == "__main__":
    sys.exit(main())
