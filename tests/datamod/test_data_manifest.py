"""The packaged data manifest: schema, published checksums, licence notes."""
from __future__ import annotations

import json

import pytest

from spacescans.data import ManifestError, UsageError, load_manifest
from spacescans.data.manifest import MANIFEST_PATH, SCHEMA_PATH, parse_manifest

# The published SHA256SUMS.txt of the mirror (identical to spacescans-web
# backend/app/data/distribution_manifest.json at 3991c3b).
PUBLISHED = {
    "tiger_roads_filtered_cache_v1.tar.gz": ("d4e6955ffc3fe76ea0a6b09bfc1702785443e237556223d6edcfb99ebaf485db", 1845960820),
    "nhd_features_cache_v1.tar.gz": ("0ac982b266dbf2a0e28c0bda9e37fd0fe1a6e0c60050eec84e5d350c0604efad", 38471084940),
    "bg_boundaries_v1.tar.gz": ("387283ce83e8a6b3296cd0eb1e1641bb2ecf15dee74a988fa0f1ef6117ba6b17", 1336811339),
    "tract_boundaries_v1.tar.gz": ("1eb11e0abb10885bf3437e63bff8a130a0565d763e8876dc3b048a902e752952", 355586942),
    "county_boundaries_v1.tar.gz": ("657c6983048acc0a819cfb81045feb8174aaba50dcde7ff573162a065f4578eb", 74463271),
    "zcta5_boundaries_v1.tar.gz": ("98784e0c1dfb6ad9a75786080216bcf6e853d51d9670401e1432e75faa391530", 524188995),
    "noise_v1.tar.gz": ("e93e63aa81ca069d00b28ff8b9894f5c3b4563e9de7417e4c2d9f6c73afc31f9", 1191982269),
    "fara_nationwide_2010_2019_interpolated.Rda": ("4d03fc173de6a67bc7885c42173f033f0f6b6d13d487a263874abdba43f4517e", 447630044),
}
# EPA FAQSD, one archive per year, on the mirror since 2026-12-14 (lines of the published
# SHA256SUMS.txt; the 2020-2022 archives are there too and come with the later catalog years).
FAQSD_ARCHIVES = {
    "faqsd_2013_v1.tar.gz": ("1f891845a52563c3f50b29bdf1ccb98ae401d7d84d700f84503c5ca6e83cd102", 947832888),
    "faqsd_2014_v1.tar.gz": ("9bd059a59c4c2bfa86f1b3a3214751102c8245649296945c68301854c21080be", 930054947),
    "faqsd_2015_v1.tar.gz": ("fc79af0c1ac1a1a48f64e4148b6523a2abe3f8701d2245a702381350a42d0092", 947063639),
    "faqsd_2016_v1.tar.gz": ("e6caae50792eac68bf533aaa069f33c164ef3724e1cea1c07046e5ec466d1550", 948051479),
    "faqsd_2017_v1.tar.gz": ("de248e7768fb18691852514b409968bb120294d775ee4382ccee0f623d4baec7", 927114007),
    "faqsd_2018_v1.tar.gz": ("151083b40a4d17afd60ece21ac3f379f3104a59e1005b0f922a701edb96f5ac5", 927078630),
    "faqsd_2019_v1.tar.gz": ("b7ca55f35d1ea3fcc6968c16a63bd7afadeda8ed5d628d9ea6f467adae1cfd86", 925576444),
    # 2020-2022: EPA's files on 2010 census tracts, on the mirror since 2026-12-14
    "faqsd_2020_v1.tar.gz": ("c4819207fccef1d6903702a23d6b38236240dc6d510a9117beaee6a241623244", 927785438),
    "faqsd_2021_v1.tar.gz": ("7bf2b43c7d4703834cb1379f4e7b4b793f63dc1c92704ba8acffd0bd37d763b3", 925435933),
    "faqsd_2022_v1.tar.gz": ("96b592c683d8d8715027626e1c1c34def5099b67da2641c71b50326fcf97bea0", 925003166),
}
# Value tables committed in spacescans-web, on the mirror since 2026-10-23.
VALUE_TABLES = {
    "ndi_bg_acs5_2008_2012_to_2020_2024_nationwide_summaryfile_xgboost.rds": "NDI/C4",
    "epawalkind_nationwide_2016_2021.Rda": "Walkability/C4",
    "cbp_nationwide_0519.Rda": "Community_Organization_Density/C4",
    "zbp_nationwide_0521.Rda": "Community_Organization_Density/C4",
    "varnameCountRemoved.csv": "FARA/C4",
}
CATALOG = ["ndi", "walkability", "cbp_zcta5", "tiger_proximity", "nhd_bluespace", "noise",
           "vnl", "temis", "fara_tract", "acag", "faqsd"]


def test_manifest_matches_schema():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(SCHEMA_PATH.read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    errors = list(jsonschema.Draft202012Validator(schema).iter_errors(json.loads(MANIFEST_PATH.read_text())))
    assert not errors, [e.message for e in errors[:5]]


def test_mirror_archives_carry_the_published_checksums():
    m = load_manifest()
    available = {n: a for n, a in m.artifacts.items() if a.status == "available"}
    assert set(available) == (set(PUBLISHED) | set(VALUE_TABLES) | set(FAQSD_ARCHIVES)
                              | {"acag_template.tif", "temis_template.tif"})
    for name, (sha, size) in {**PUBLISHED, **FAQSD_ARCHIVES}.items():
        assert (available[name].sha256, available[name].bytes) == (sha, size), name
    # extracted_bytes is the web manifest's value; payload_bytes leaves out
    # the AppleDouble members extraction skips (county -1,056 B etc.).
    a = m.artifacts["county_boundaries_v1.tar.gz"]
    assert a.extracted_bytes - a.payload_bytes == 1056
    assert m.artifacts["zcta5_boundaries_v1.tar.gz"].extracted_bytes - m.artifacts["zcta5_boundaries_v1.tar.gz"].payload_bytes == 1272
    assert m.artifacts["noise_v1.tar.gz"].extracted_bytes - m.artifacts["noise_v1.tar.gz"].payload_bytes == 636


def test_web_committed_value_tables_are_bare_mirror_entries():
    m = load_manifest()
    for name, dest in VALUE_TABLES.items():
        a = m.artifacts[name]
        assert a.kind == "bare" and a.dest == dest
        assert a.status == "available" and not a.interim
        assert len(a.sha256) == 64 and a.bytes > 0


def test_every_catalog_variable_maps_to_datasets():
    m = load_manifest()
    assert list(m.variables) == CATALOG
    for key, need in m.variables.items():
        assert need.requires, key
        for req in need.requires:
            for ds in req.any_of:
                assert ds in m.datasets
    assert m.boundaries == {"BG": "bg_boundaries", "Tract": "tract_boundaries",
                            "ZCTA5": "zcta5_boundaries", "County": "county_boundaries"}


def test_provider_licence_notes():
    m = load_manifest()
    vnl, acag, faqsd, temis = (m.datasets[k] for k in ("vnl", "acag", "faqsd", "temis_uv_raw"))
    assert "CC BY 4.0" in vnl.license and "EOG" in vnl.license
    assert "attribution" in vnl.redistribution
    assert vnl.terms.id == "eog-vnl" and vnl.terms.account is True
    assert vnl.terms.url.endswith("EOG_products_CC_License.pdf")
    assert "Elvidge" in vnl.attribution
    # satpm.org, V5.NA.05 page (read 2026-12-11): "Sat PM2.5 data V5.NA.05/V5.NA.05.02 are
    # licensed under CC BY 4.0".
    assert acag.license.startswith("CC BY 4.0") and acag.terms.license == "CC BY 4.0"
    assert "attribution" in acag.redistribution
    assert acag.terms.url == acag.source_url == "https://www.satpm.org/v5-na-05"
    assert faqsd.license == "US federal public domain"
    assert "not granted" in temis.license.lower() or "not granted" in temis.redistribution
    for ds in m.datasets.values():
        if ds.acquire != "mirror":
            assert ds.instructions, ds.key
            assert ds.layout, ds.key
    # TEMIS (no redistribution grant) and ACAG are not mirrored: their scripted downloads run
    # only with their terms accepted in the call; VNL needs an EOG login, so it stays manual.
    # FAQSD, US public domain, comes from the project mirror since 0.3.8 (EPA's server streams
    # at about 0.25 MB/s and cannot resume); its terms record stays, so --accept-terms epa-faqsd
    # is still a known id.
    for key in ("vnl", "acag", "temis_uv_raw"):
        assert not m.datasets[key].artifacts
        assert m.datasets[key].terms is not None
    assert m.datasets["vnl"].acquire == "provider-manual" and not m.datasets["vnl"].scripted
    for key, method in (("acag", "s3"), ("temis_uv_raw", "daily")):
        assert m.datasets[key].acquire == "provider-scripted" and m.datasets[key].scripted
        assert m.datasets[key].download.method == method
    assert faqsd.acquire == "mirror" and not faqsd.scripted and faqsd.download is None
    assert faqsd.artifacts == tuple(FAQSD_ARCHIVES) and faqsd.terms.id == "epa-faqsd"
    assert m.datasets["temis_uv_raw"].download.url.startswith("https://d1qb6yzwaaq4he.cloudfront.net/")
    # ACAG's archive on S3 (linked from satpm.org since the WashU Box shares went away):
    # the 16 biweekly folders, total PM2.5 and seven species, plain and FromBiomass.
    assert acag.download.base == "https://satpmdata.s3.amazonaws.com"
    prefixes = [p for spec in acag.download.prefixes for p, _ in m.expand(spec["path"], spec.get("vars"))]
    assert len(prefixes) == len(set(prefixes)) == 16
    assert all(p.startswith(("archive/V5NA05/", "archive/V5NA0502/"))
               and p.endswith("/Biweekly/xNorthAmerica/") for p in prefixes)
    assert sum(p.endswith("FromBiomass/Biweekly/xNorthAmerica/") for p in prefixes) == 8


def test_s3_download_blocks_are_checked():
    def acag_with(**download):
        raw = json.loads(MANIFEST_PATH.read_text())
        raw["datasets"]["acag"]["download"].update(download)
        return raw

    raw = acag_with()
    del raw["datasets"]["acag"]["download"]["prefixes"]
    with pytest.raises(ManifestError, match="prefixes"):
        parse_manifest(raw)
    with pytest.raises(ManifestError, match="end with '/'"):
        parse_manifest(acag_with(prefixes=[{"path": "archive/V5NA05/GWRPM25/Biweekly/xNorthAmerica"}]))
    with pytest.raises(ManifestError, match="base"):
        parse_manifest(acag_with(base="ftp://satpmdata"))
    raw = acag_with()
    del raw["datasets"]["acag"]["import"]
    with pytest.raises(ManifestError, match="import"):
        parse_manifest(raw)


def test_no_data_files_ship_in_the_package():
    pkg = MANIFEST_PATH.parent
    shipped = sorted(p.name for p in pkg.iterdir() if p.is_file() and not p.name.endswith(".py"))
    assert shipped == ["manifest.json", "manifest.schema.json"]


def test_cross_reference_errors_are_caught():
    raw = json.loads(MANIFEST_PATH.read_text())
    raw["variables"]["ndi"]["requires"].append("no_such_dataset")
    with pytest.raises(ManifestError, match="unknown dataset 'no_such_dataset'"):
        parse_manifest(raw)
    raw = json.loads(MANIFEST_PATH.read_text())
    raw["artifacts"]["noise_v1.tar.gz"]["sha256"] = "XYZ"
    with pytest.raises(ManifestError, match="sha256"):
        parse_manifest(raw)
    raw = json.loads(MANIFEST_PATH.read_text())
    raw["datasets"]["vnl"]["layout"][0]["path"] = "../escape.tif"
    with pytest.raises(ManifestError, match="relative path"):
        parse_manifest(raw)


def test_template_expansion():
    m = load_manifest()
    paths = [p for p, _ in m.expand("BG/C3/tl_2010_{state}_bg10/tl_2010_{state}_bg10.{ext}",
                                    {"state": "@states51", "ext": "@shapefile_parts"})]
    assert len(paths) == 51 * 4
    assert paths[0] == "BG/C3/tl_2010_01_bg10/tl_2010_01_bg10.shp"
    assert m.resolve_values("@years_2013_2019") == [str(y) for y in range(2013, 2020)]


def test_faqsd_archives_and_plan(tmp_path):
    """FAQSD: one archive a year on the mirror (2013-2019 since 0.3.8, 2020-2022 since 0.3.9),
    each EPA's two files of its year plus a small MANIFEST; a fetch from an empty directory
    needs no terms."""
    from spacescans.data import plan
    m = load_manifest()
    raw = json.loads(MANIFEST_PATH.read_text())
    ref = raw["datasets"]["faqsd"]["layout"][0]["reference_bytes"]
    for name in FAQSD_ARCHIVES:
        a, year = m.artifacts[name], name.split("_")[1]
        assert a.kind == "tar" and a.roots == ("FAQSD/C4",) and a.files == 3, name
        two = sum(v for k, v in ref.items() if k.startswith(f"FAQSD/C4/{year}_"))
        assert 0 < a.payload_bytes - two < 4096, name            # the MANIFEST file
    p = plan(datasets=["faqsd"], data_dir=tmp_path, manifest=m)
    assert [i.artifact for i in p.items] == list(FAQSD_ARCHIVES)
    assert p.terms_required == [] and p.manual == []
    assert p.download_bytes == sum(size for _, size in FAQSD_ARCHIVES.values())
    # The 0.3.7 command still runs: the terms id is known, and no longer needed.
    p = plan(datasets=["faqsd"], data_dir=tmp_path, manifest=m, accept_terms=["epa-faqsd"])
    assert [i.artifact for i in p.items] == list(FAQSD_ARCHIVES)


def test_faqsd_files_in_place_are_used_and_a_gap_fetches_every_archive(tmp_path):
    """Files already in place (for example from EPA through 0.3.7) are used as they are; a
    directory that lacks some years fetches every archive (the layout is checked per
    dataset, and the archives share FAQSD/C4)."""
    from spacescans.data import plan, status
    m = load_manifest()
    c4 = tmp_path / "FAQSD" / "C4"
    c4.mkdir(parents=True)
    for year in range(2013, 2023):
        for kind in ("ozone_daily_8hour_maximum", "pm25_daily_average"):
            (c4 / f"{year}_{kind}.txt").write_text("Date,FIPS,Longitude,Latitude,v,v_stderr\n")
    d = status(datasets=["faqsd"], data_dir=tmp_path, manifest=m).dataset("faqsd")
    assert d.status == "unverified" and d.needed_artifacts == []      # usable, no receipts
    assert plan(datasets=["faqsd"], data_dir=tmp_path, manifest=m).items == []
    (c4 / "2016_pm25_daily_average.txt").unlink()
    p = plan(datasets=["faqsd"], data_dir=tmp_path, manifest=m)
    assert [i.artifact for i in p.items] == list(FAQSD_ARCHIVES)


def test_unknown_names_are_usage_errors():
    m = load_manifest()
    with pytest.raises(UsageError, match="unknown variable"):
        m.variable("pm99")
