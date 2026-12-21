"""Unit tests for tools/import_gpx.py (GPX archive deduplication and daily organization)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import import_gpx


GPX11_HEADER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<gpx version="1.1" creator="test" '
    'xmlns="http://www.topografix.com/GPX/1/1" '
    'xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">\n'
)


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _parse_trkpts(gpx_path: Path) -> list[ET.Element]:
    root = ET.parse(gpx_path).getroot()
    return [el for el in root.iter() if el.tag.endswith("}trkpt") or el.tag == "trkpt"]


def _parse_trksegs(gpx_path: Path) -> list[ET.Element]:
    root = ET.parse(gpx_path).getroot()
    return [el for el in root.iter() if el.tag.endswith("}trkseg") or el.tag == "trkseg"]


def test_recursive_discovery_and_directory_layout(tmp_path: Path):
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"

    gpx_a = (
        GPX11_HEADER
        + "  <metadata><author><name>Paul</name></author></metadata>\n"
        + "  <wpt lat='56.1' lon='-4.1'><name>Car Park</name></wpt>\n"
        + "  <rte><name>Planned</name><rtept lat='56.1' lon='-4.1'/></rte>\n"
        + "  <trk>\n"
        + "    <name>Morning Walk</name>\n"
        + "    <type>hiking</type>\n"
        + "    <trkseg>\n"
        + "      <trkpt lat='56.100000' lon='-4.100000'><ele>120.5</ele><time>2024-05-03T09:00:00Z</time></trkpt>\n"
        + "      <trkpt lat='56.101000' lon='-4.101000'><ele>135.0</ele><time>2024-05-03T09:05:00Z</time></trkpt>\n"
        + "    </trkseg>\n"
        + "  </trk>\n"
        + "</gpx>\n"
    )
    # Nested folder, uppercase extension, and macOS AppleDouble junk file
    _write(in_dir / "nested" / "sub" / "walk1.GPX", gpx_a)
    _write(in_dir / "nested" / "sub" / "._walk1.gpx", "not xml garbage")
    # Exact duplicate file in another folder
    _write(in_dir / "backup" / "copy.gpx", gpx_a)

    stats = import_gpx.run_import(in_dir, out_dir)
    assert stats.files_found == 2
    assert stats.files_identical_skipped == 1
    assert stats.waypoints_ignored == 1
    assert stats.routes_ignored == 1
    assert stats.days_written == 1
    assert stats.files_written == 1

    daily = out_dir / "2024" / "2024-05" / "2024-05-03.gpx"
    assert daily.is_file()

    xml_text = daily.read_text(encoding="utf-8")
    # Default GPX 1.1 namespace without ns0: prefix
    assert "<gpx " in xml_text
    assert "ns0:" not in xml_text
    assert "<wpt" not in xml_text
    assert "<rte" not in xml_text
    assert "<name>Morning Walk</name>" in xml_text
    assert "<type>hiking</type>" in xml_text
    assert "<author>" in xml_text
    assert "<bounds " in xml_text

    assert len(_parse_trksegs(daily)) == 1
    assert len(_parse_trkpts(daily)) == 2

    # Output must also parse cleanly with walks-blog prebuild.parse_gpx when pyyaml is available
    try:
        import prebuild
    except ModuleNotFoundError:
        pass
    else:
        parsed = prebuild.parse_gpx(daily)
        assert len(parsed["raw_segments"]) == 1
        assert len(parsed["raw_segments"][0]) == 2


def test_dedupes_segments_across_files_prefers_richer_and_preserves_extensions(tmp_path: Path):
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"

    # Bare version (e.g. re-exported without extensions, using +01:00 and .000Z)
    bare = (
        GPX11_HEADER
        + "  <trk><name>Bare Export</name><trkseg>\n"
        + "    <trkpt lat='56.2000' lon='-4.2000'><time>2024-06-10T10:00:00+01:00</time></trkpt>\n"
        + "    <trkpt lat='56.2010' lon='-4.2010'><time>2024-06-10T09:05:00.000Z</time><hdop>1.2</hdop></trkpt>\n"
        + "  </trkseg></trk>\n</gpx>\n"
    )
    # Rich Garmin version with elevation, HR, temp, cadence
    rich = (
        GPX11_HEADER
        + "  <trk><name>Garmin Original</name><desc>Sunny</desc><trkseg>\n"
        + "    <trkpt lat='56.200000' lon='-4.200000'><ele>250.2</ele><time>2024-06-10T09:00:00Z</time>"
        + "<extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>132</gpxtpx:hr><gpxtpx:atemp>14.5</gpxtpx:atemp></gpxtpx:TrackPointExtension></extensions></trkpt>\n"
        + "    <trkpt lat='56.201000' lon='-4.201000'><ele>265.8</ele><time>2024-06-10T09:05:00Z</time>"
        + "<extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>140</gpxtpx:hr><gpxtpx:cad>84</gpxtpx:cad></gpxtpx:TrackPointExtension></extensions></trkpt>\n"
        + "  </trkseg></trk>\n</gpx>\n"
    )
    # Write bare alphabetically BEFORE rich so richness preference is actually tested
    _write(in_dir / "a_bare.gpx", bare)
    _write(in_dir / "b_rich.gpx", rich)

    stats = import_gpx.run_import(in_dir, out_dir)
    assert stats.segments_read == 2
    assert stats.segments_exact_dupes_dropped == 1
    assert stats.segments_kept == 1

    daily = out_dir / "2024" / "2024-06" / "2024-06-10.gpx"
    text = daily.read_text(encoding="utf-8")
    assert "Garmin Original" in text
    assert "<gpxtpx:hr>132</gpxtpx:hr>" in text
    assert "<gpxtpx:atemp>14.5</gpxtpx:atemp>" in text
    assert "<gpxtpx:cad>84</gpxtpx:cad>" in text
    # Enriched from bare donor too (<hdop> was only on bare)
    assert "<hdop>1.2</hdop>" in text
    assert len(_parse_trksegs(daily)) == 1


def test_subset_segment_dedup_and_enrichment(tmp_path: Path):
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"

    full_seg = (
        GPX11_HEADER
        + "  <trk><name>Full Day</name><trkseg>\n"
        + "    <trkpt lat='56.300000' lon='-4.300000'><ele>100</ele><time>2024-07-01T08:00:00Z</time></trkpt>\n"
        + "    <trkpt lat='56.301000' lon='-4.301000'><ele>110</ele><time>2024-07-01T08:05:00Z</time></trkpt>\n"
        + "    <trkpt lat='56.302000' lon='-4.302000'><ele>120</ele><time>2024-07-01T08:10:00Z</time></trkpt>\n"
        + "    <trkpt lat='56.303000' lon='-4.303000'><ele>130</ele><time>2024-07-01T08:15:00Z</time></trkpt>\n"
        + "  </trkseg></trk>\n</gpx>\n"
    )
    # Subset of the first two points, carrying an extra <extensions> tag
    sub_seg = (
        GPX11_HEADER
        + "  <trk><name>First Half</name><trkseg>\n"
        + "    <trkpt lat='56.300000' lon='-4.300000'><time>2024-07-01T08:00:00Z</time>"
        + "<extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>118</gpxtpx:hr></gpxtpx:TrackPointExtension></extensions></trkpt>\n"
        + "    <trkpt lat='56.301000' lon='-4.301000'><time>2024-07-01T08:05:00Z</time></trkpt>\n"
        + "  </trkseg></trk>\n</gpx>\n"
    )
    _write(in_dir / "full.gpx", full_seg)
    _write(in_dir / "part.gpx", sub_seg)

    stats = import_gpx.run_import(in_dir, out_dir)
    assert stats.segments_subset_dupes_dropped == 1
    assert stats.segments_kept == 1

    daily = out_dir / "2024" / "2024-07" / "2024-07-01.gpx"
    assert len(_parse_trkpts(daily)) == 4
    assert "<gpxtpx:hr>118</gpxtpx:hr>" in daily.read_text(encoding="utf-8")


def test_midnight_crossing_and_timezone_bucketing(tmp_path: Path):
    in_dir = tmp_path / "in"
    out_utc = tmp_path / "out_utc"
    out_uk = tmp_path / "out_uk"

    # 23:30 UTC in July is 00:30 BST (next day in Europe/London!)
    overnight = (
        GPX11_HEADER
        + "  <trk><name>Late Walk</name><trkseg>\n"
        + "    <trkpt lat='56.400000' lon='-4.400000'><time>2024-07-15T23:30:00Z</time></trkpt>\n"
        + "    <trkpt lat='56.401000' lon='-4.401000'><time>2024-07-16T00:15:00Z</time></trkpt>\n"
        + "  </trkseg></trk>\n</gpx>\n"
    )
    _write(in_dir / "night.gpx", overnight)

    # In UTC: split across 2024-07-15 and 2024-07-16
    stats_utc = import_gpx.run_import(in_dir, out_utc, timezone_name="UTC")
    assert stats_utc.days_written == 2
    assert (out_utc / "2024" / "2024-07" / "2024-07-15.gpx").is_file()
    assert (out_utc / "2024" / "2024-07" / "2024-07-16.gpx").is_file()

    # In Europe/London (BST = UTC+1): both points belong to 2024-07-16
    stats_uk = import_gpx.run_import(in_dir, out_uk, timezone_name="Europe/London")
    assert stats_uk.days_written == 1
    assert not (out_uk / "2024" / "2024-07" / "2024-07-15.gpx").exists()
    uk_file = out_uk / "2024" / "2024-07" / "2024-07-16.gpx"
    assert uk_file.is_file()
    assert len(_parse_trkpts(uk_file)) == 2


def test_split_tracks_and_suffix_on_collision(tmp_path: Path):
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"

    two_walks = (
        GPX11_HEADER
        + "  <trk><name>Walk 1</name><trkseg>\n"
        + "    <trkpt lat='56.500000' lon='-4.500000'><time>2024-08-01T09:15:05Z</time></trkpt>\n"
        + "  </trkseg></trk>\n"
        + "  <trk><name>Walk 2</name><trkseg>\n"
        + "    <trkpt lat='56.600000' lon='-4.600000'><time>2024-08-01T15:30:42Z</time></trkpt>\n"
        + "  </trkseg></trk>\n"
        + "</gpx>\n"
    )
    _write(in_dir / "day.gpx", two_walks)

    stats = import_gpx.run_import(in_dir, out_dir, split_tracks=True)
    assert stats.files_written == 2
    assert (out_dir / "2024" / "2024-08" / "2024-08-01_091505.gpx").is_file()
    assert (out_dir / "2024" / "2024-08" / "2024-08-01_153042.gpx").is_file()

    # Without --overwrite, running again into non-empty out_dir should fail
    with pytest.raises(FileExistsError):
        import_gpx.run_import(in_dir, out_dir)

    # With --overwrite, existing _HHMMSS files are not clobbered; _2 fallback is allocated
    stats2 = import_gpx.run_import(in_dir, out_dir, split_tracks=True, overwrite=True)
    assert stats2.files_written == 2
    assert (out_dir / "2024" / "2024-08" / "2024-08-01_091505_2.gpx").is_file()
    assert (out_dir / "2024" / "2024-08" / "2024-08-01_153042_2.gpx").is_file()


def test_gpx10_undated_malformed_and_dry_run(tmp_path: Path):
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"

    gpx10 = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<gpx version="1.0" creator="old-gps" xmlns="http://www.topografix.com/GPX/1/0">\n'
        "  <trk><name>Legacy GPX 1.0</name><trkseg>\n"
        "    <trkpt lat='55.900000' lon='-3.200000'><ele>85.0</ele><time>2022-03-12T11:00:00Z</time></trkpt>\n"
        "  </trkseg></trk>\n"
        "</gpx>\n"
    )
    undated = (
        '<gpx version="1.1">\n'
        "  <trk><name>No Timestamps</name><trkseg>\n"
        "    <trkpt lat='55.910000' lon='-3.210000'><ele>90.0</ele></trkpt>\n"
        "    <trkpt lat='55.920000' lon='-3.220000'><ele>95.0</ele></trkpt>\n"
        "  </trkseg></trk>\n"
        "</gpx>\n"
    )
    _write(in_dir / "old.gpx", gpx10)
    _write(in_dir / "undated1.gpx", undated)
    _write(in_dir / "undated2.gpx", undated.replace("No Timestamps", "Duplicate Untimed"))
    _write(in_dir / "broken.gpx", "<gpx><trk><unclosed>")

    # Dry run creates nothing
    dry_stats = import_gpx.run_import(in_dir, out_dir, dry_run=True)
    assert not out_dir.exists()
    assert dry_stats.files_parse_errors == 1
    assert dry_stats.days_written == 1
    assert dry_stats.undated_segments == 1
    assert dry_stats.segments_exact_dupes_dropped == 1

    # Real run writes both dated GPX 1.1 and undated/undated.gpx
    stats = import_gpx.run_import(in_dir, out_dir)
    assert stats.files_written == 2
    dated_out = out_dir / "2022" / "2022-03" / "2022-03-12.gpx"
    undated_out = out_dir / "undated" / "undated.gpx"
    assert dated_out.is_file()
    assert undated_out.is_file()
    assert 'xmlns="http://www.topografix.com/GPX/1/1"' in dated_out.read_text(encoding="utf-8")
    assert len(_parse_trkpts(undated_out)) == 2


def test_trkpt_time_and_ele_attributes_promoted_and_deduped(tmp_path: Path):
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"

    attr_gpx = (
        GPX11_HEADER
        + "  <trk><name>Attr Timestamps</name><trkseg>\n"
        + '    <trkpt lat="51.719314455986" lon="0.824350118637085" ele="12.5" time="2000-10-21 11:19:34Z" />\n'
        + '    <trkpt lat="51.720000" lon="0.825000" time="2000-10-21 11:20:34Z" />\n'
        + "  </trkseg></trk>\n</gpx>\n"
    )
    # Same segment in standard GPX 1.1 element form -> should deduplicate cleanly
    elem_gpx = (
        GPX11_HEADER
        + "  <trk><name>Element Timestamps</name><trkseg>\n"
        + '    <trkpt lat="51.719314" lon="0.824350"><time>2000-10-21T11:19:34Z</time></trkpt>\n'
        + '    <trkpt lat="51.720000" lon="0.825000"><time>2000-10-21T11:20:34Z</time></trkpt>\n'
        + "  </trkseg></trk>\n</gpx>\n"
    )
    _write(in_dir / "a_attr.gpx", attr_gpx)
    _write(in_dir / "b_elem.gpx", elem_gpx)

    stats = import_gpx.run_import(in_dir, out_dir)
    assert stats.undated_segments == 0
    assert stats.days_written == 1
    assert stats.segments_exact_dupes_dropped == 1
    assert stats.segments_kept == 1

    daily = out_dir / "2000" / "2000-10" / "2000-10-21.gpx"
    assert daily.is_file()
    text = daily.read_text(encoding="utf-8")
    assert 'time="' not in text
    assert 'ele="' not in text
    assert "<ele>12.5</ele>" in text
    assert "<time>2000-10-21T11:19:34Z</time>" in text
    assert "<time>2000-10-21T11:20:34Z</time>" in text


def test_truncated_gpx_is_recovered_with_warning(tmp_path: Path):
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"

    # Truncated mid-trackpoint (like a Garmin device losing power mid-write)
    truncated = (
        GPX11_HEADER
        + "  <trk><name>Truncated Walk</name><trkseg>\n"
        + "    <trkpt lat='52.879757' lon='-4.667512'><ele>24.65</ele><time>2011-04-30T08:38:40Z</time>"
        + "<extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>109</gpxtpx:hr></gpxtpx:TrackPointExtension></extensions></trkpt>\n"
        + "    <trkpt lat='52.879728' lon='-4.667597'><ele>"
    )
    _write(in_dir / "truncated.gpx", truncated)

    stats = import_gpx.run_import(in_dir, out_dir)
    assert stats.files_recovered == 1
    assert stats.files_parse_errors == 0
    assert stats.days_written == 1
    assert any("Recovered truncated GPX" in w for w in stats.warnings)

    daily = out_dir / "2011" / "2011-04" / "2011-04-30.gpx"
    assert daily.is_file()
    assert len(_parse_trkpts(daily)) == 1
    assert "<gpxtpx:hr>109</gpxtpx:hr>" in daily.read_text(encoding="utf-8")


def test_pre_1990_timestamps_stripped_and_filename_date_fallback(tmp_path: Path):
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"

    # 1. Mixed segment: first point has Garmin epoch 1989-12-31, rest are valid 2015-05-01
    mixed = (
        GPX11_HEADER
        + "  <trk><name>Mixed</name><trkseg>\n"
        + "    <trkpt lat='56.100000' lon='-4.100000'><time>1989-12-31T00:00:00Z</time></trkpt>\n"
        + "    <trkpt lat='56.101000' lon='-4.101000'><time>2015-05-01T10:00:00Z</time></trkpt>\n"
        + "  </trkseg></trk>\n</gpx>\n"
    )
    # 2. All points have Unix epoch 1970-01-01 -> should strip bogus times and date from filename
    epoch_unix = (
        GPX11_HEADER
        + "  <trk><name>Epoch Walk</name><trkseg>\n"
        + "    <trkpt lat='56.200000' lon='-4.200000'><time>1970-01-01T00:00:00Z</time></trkpt>\n"
        + "    <trkpt lat='56.201000' lon='-4.201000'><time>1970-01-01T00:00:10Z</time></trkpt>\n"
        + "  </trkseg></trk>\n</gpx>\n"
    )
    # 3. Compact YYYYMMDD filename & Garmin DD-MMM-YY filename
    garmin_epoch = (
        GPX11_HEADER
        + "  <trk><name>Garmin Epoch</name><trkseg>\n"
        + "    <trkpt lat='56.300000' lon='-4.300000'><time>1989-12-31T00:00:00Z</time></trkpt>\n"
        + "  </trkseg></trk>\n</gpx>\n"
    )
    # 4. Ambiguous date-range filename -> should stay undated rather than guessing
    ambiguous = (
        GPX11_HEADER
        + "  <trk><name>Multi-day Range</name><trkseg>\n"
        + "    <trkpt lat='56.400000' lon='-4.400000'><time>1970-01-01T00:00:00Z</time></trkpt>\n"
        + "  </trkseg></trk>\n</gpx>\n"
    )

    _write(in_dir / "mixed.gpx", mixed)
    _write(in_dir / "2015-06-14_walk.gpx", epoch_unix)
    _write(in_dir / "26-APR-11.gpx", garmin_epoch)
    _write(in_dir / "20110422-20110502.gpx", ambiguous)

    stats = import_gpx.run_import(in_dir, out_dir)
    assert stats.bogus_timestamps_stripped == 5
    assert stats.segments_dated_from_filename == 2
    assert stats.days_written == 3
    assert stats.undated_segments == 1

    # No 1970 or 1989 directories created!
    assert not (out_dir / "1970").exists()
    assert not (out_dir / "1989").exists()

    # Mixed segment went to 2015-05-01 with bogus 1989 timestamp stripped
    f_mixed = out_dir / "2015" / "2015-05" / "2015-05-01.gpx"
    assert f_mixed.is_file()
    assert "1989-12-31" not in f_mixed.read_text(encoding="utf-8")
    assert len(_parse_trkpts(f_mixed)) == 2

    # Filename-dated segments
    f_unix = out_dir / "2015" / "2015-06" / "2015-06-14.gpx"
    assert f_unix.is_file()
    assert "1970-01-01" not in f_unix.read_text(encoding="utf-8")
    assert (out_dir / "2011" / "2011-04" / "2011-04-26.gpx").is_file()

    # Ambiguous range went to undated/
    assert (out_dir / "undated" / "undated.gpx").is_file()


def test_posts_dir_routing_and_unposted_fallback(tmp_path: Path):
    in_dir = tmp_path / "in"
    site_dir = tmp_path / "site"
    posts_dir = site_dir / "content" / "posts"
    unposted_dir = tmp_path / "unposted"

    # Set up taxonomy_tree.yaml with a nested walk category ("West Highland Way")
    _write(
        site_dir / "data" / "taxonomy_tree.yaml",
        "categories:\n"
        "- name: Tech\n"
        "- name: Walks\n"
        "  children:\n"
        "  - name: West Highland Way\n",
    )

    # Day 1 (2024-05-01): 1 walk post (via taxonomy) + 1 non-walk Tech post -> should match walk post
    p1_walk = posts_dir / "2024" / "05" / "01" / "whw-stage-1"
    _write(
        p1_walk / "index.md",
        "---\ntitle: Milngavie to Drymen\ncategories:\n- West Highland Way\n---\nWalk report.\n",
    )
    _write(
        posts_dir / "2024" / "05" / "01" / "book-review" / "index.md",
        "---\ntitle: Book Review\ncategories:\n- Tech\n---\nNot a walk.\n",
    )

    # Day 2 (2024-05-02): Only a non-walk Tech post -> goes to unposted by default
    p2_tech = posts_dir / "2024" / "05" / "02" / "coding-notes"
    _write(p2_tech / "index.md", "---\ntitle: Coding\ncategories:\n- Tech\n---\n")

    # Day 3 (2024-05-03): Two walk posts -> ambiguous, goes to unposted with warning
    _write(
        posts_dir / "2024" / "05" / "03" / "walk-a" / "index.md",
        "---\ntitle: Walk A\ndistance_mi: 10.2\n---\n",
    )
    _write(
        posts_dir / "2024" / "05" / "03" / "walk-b" / "index.md",
        "---\ntitle: Walk B\ndistance_mi: 2.5\n---\n",
    )

    # Day 4 (2024-05-04): Walk post that ALREADY has a .fit track -> skipped by default
    p4_existing = posts_dir / "2024" / "05" / "04" / "already-tracked"
    _write(p4_existing / "index.md", "---\ntitle: Tracked\ndistance_mi: 5.0\n---\n")
    _write(p4_existing / "existing.fit", "fake-fit-bytes")

    # Day 5 (2024-05-05): No post at all -> goes to unposted
    for day in ("2024-05-01", "2024-05-02", "2024-05-03", "2024-05-04", "2024-05-05"):
        _write(
            in_dir / f"{day}.gpx",
            GPX11_HEADER
            + f"  <trk><name>{day}</name><trkseg>\n"
            + f"    <trkpt lat='56.100000' lon='-4.100000'><time>{day}T10:00:00Z</time></trkpt>\n"
            + "  </trkseg></trk>\n</gpx>\n",
        )

    rc = import_gpx.main([str(in_dir), "--posts-dir", str(posts_dir), "--unposted-dir", str(unposted_dir)])
    assert rc == 0

    # Day 1 written directly into the matching walk post bundle
    assert (p1_walk / "2024-05-01.gpx").is_file()
    assert not (unposted_dir / "2024" / "2024-05" / "2024-05-01.gpx").exists()

    # Day 2 (non-walk post only), Day 3 (ambiguous), Day 5 (no post) -> unposted
    assert (unposted_dir / "2024" / "2024-05" / "2024-05-02.gpx").is_file()
    assert not (p2_tech / "2024-05-02.gpx").exists()
    assert (unposted_dir / "2024" / "2024-05" / "2024-05-03.gpx").is_file()
    assert (unposted_dir / "2024" / "2024-05" / "2024-05-05.gpx").is_file()

    # Day 4 (already has .fit track) -> skipped (neither written to post nor to unposted)
    assert not (p4_existing / "2024-05-04.gpx").exists()
    assert not (unposted_dir / "2024" / "2024-05" / "2024-05-04.gpx").exists()

    # With --match-any-post and --include-existing-tracks, Day 2 and Day 4 also match
    unposted_dir2 = tmp_path / "unposted2"
    stats2 = import_gpx.run_import(
        in_dir,
        unposted_dir2,
        posts_dir=posts_dir,
        match_any_post=True,
        include_existing_tracks=True,
    )
    assert (p2_tech / "2024-05-02.gpx").is_file()
    assert (p4_existing / "2024-05-04.gpx").is_file()
    assert stats2.days_skipped_existing_track == 0
    assert stats2.days_ambiguous_posts == 1



