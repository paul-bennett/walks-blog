"""Layer 1 unit tests: GPX/track parsing, merging, gaps, ferries, exclusions, hills, and helpers."""

from __future__ import annotations

from pathlib import Path

import prebuild
from conftest import make_gpx


def test_duration_and_slug_helpers():
    from walks_lib.utils import parse_iso_duration_minutes

    assert parse_iso_duration_minutes("9m 53s") == 10
    assert parse_iso_duration_minutes("P9M53S") == 10
    assert parse_iso_duration_minutes("PT9M53S") == 10
    assert parse_iso_duration_minutes("9h 53m") == 593
    assert parse_iso_duration_minutes("1d 2h 30m") == 1590
    assert parse_iso_duration_minutes("P1DT2H30M") == 1590
    assert parse_iso_duration_minutes("45m") == 45
    assert parse_iso_duration_minutes("2h") == 120
    assert parse_iso_duration_minutes("20s") == 1
    assert parse_iso_duration_minutes("3:45") == 0
    assert parse_iso_duration_minutes("P") == 0
    assert parse_iso_duration_minutes("invalid") == 0

    assert prebuild.duration_to_minutes("3h 45m") == 225
    assert prebuild.duration_to_minutes("3:45") == 225
    assert prebuild.duration_to_minutes("0:15") == 15
    assert prebuild.duration_to_minutes("invalid") == 0
    assert prebuild.duration_to_minutes(None) == 0
    assert prebuild.format_duration_human(225) == "3 hours 45 minutes"
    assert prebuild.format_duration_human(60) == "1 hour"
    assert prebuild.slugify("Ben Nevis & Glen Nevis!") == "ben-nevis-glen-nevis"


def test_should_ignore_maintenance_modes():
    assert prebuild.should_ignore_maintenance({"maintenance_ignore": ["missing-subtitle"]}, "missing-subtitle")
    assert prebuild.should_ignore_maintenance({"maintenance_ignore": "missing_subtitles"}, "missing-subtitle")
    assert prebuild.should_ignore_maintenance({"maintenance_ignore": "all"}, "broken-links")
    assert prebuild.should_ignore_maintenance({"maintenance_ignore": True}, "ascent-discrepancy")
    assert prebuild.should_ignore_maintenance({"hills_reviewed": True}, "near-misses")
    assert not prebuild.should_ignore_maintenance({"maintenance_ignore": ["missing-track"]}, "missing-subtitle")
    assert not prebuild.should_ignore_maintenance({}, "missing-track")


def test_parse_gpx_distance_ascent_and_segments(tmp_path: Path):
    seg1 = [
        (56.0000 + i * 0.001, -5.0000, 100.0 + i * 10.0, f"2025-05-01T09:{i:02d}:00Z")
        for i in range(15)
    ]
    gpx_path = tmp_path / "walk.gpx"
    gpx_path.write_text(make_gpx([seg1]), encoding="utf-8")

    parsed = prebuild.parse_gpx(gpx_path)
    assert len(parsed["raw_segments"]) == 1
    assert parsed["distance_km"] > 1.4
    assert parsed["ascent_m"] >= 100


def test_clean_and_group_tracks_merges_close_files_and_splits_disjoint():
    # Two files whose endpoints meet within 20m -> should merge into 1 segment
    f1 = [(56.0000, -5.0000, 10.0, "2025-05-01T09:00:00Z"), (56.0050, -5.0000, 20.0, "2025-05-01T09:10:00Z")]
    f2 = [(56.0051, -5.0000, 21.0, "2025-05-01T09:11:00Z"), (56.0100, -5.0000, 30.0, "2025-05-01T09:20:00Z")]
    merged, gaps = prebuild.clean_and_group_tracks([("a.fit", [f1]), ("b.fit", [f2])])
    assert len(merged) == 1
    assert len(merged[0]) == 4
    assert gaps == []

    # Two files separated by ~5 km -> should stay 2 separate segments
    f3 = [(56.0500, -5.0000, 40.0, "2025-05-01T11:00:00Z"), (56.0550, -5.0000, 50.0, "2025-05-01T11:10:00Z")]
    grouped, _ = prebuild.clean_and_group_tracks([("a.fit", [f1]), ("c.fit", [f3])])
    assert len(grouped) == 2


def test_split_segment_on_gps_jump():
    # Normal step ~111m, then a huge 2 km jump, then normal step
    pts = [
        (56.000, -5.000, 10.0, "2025-05-01T09:00:00Z"),
        (56.001, -5.000, 12.0, "2025-05-01T09:02:00Z"),
        (56.020, -5.000, 15.0, "2025-05-01T09:03:00Z"),  # >2 km jump
        (56.021, -5.000, 18.0, "2025-05-01T09:05:00Z"),
    ]
    segs = prebuild._split_segment_on_jumps(pts)
    assert len(segs) == 2
    assert len(segs[0]) == 2
    assert len(segs[1]) == 2


def test_extract_ferries_from_segments_gap_and_coords():
    seg1 = [
        (57.000, -5.700, 10.0, "2025-05-01T09:00:00Z"),
        (57.010, -5.700, 15.0, "2025-05-01T09:30:00Z"),
    ]
    seg2 = [
        (57.040, -5.700, 12.0, "2025-05-01T10:30:00Z"),
        (57.050, -5.700, 20.0, "2025-05-01T11:00:00Z"),
    ]
    walk_segs, ferries, gap_labels, rem_gaps = prebuild._extract_ferries_from_segments(
        [seg1, seg2],
        ferry_specs=[{"name": "Sound Ferry", "gap": 1}],
        ferry_files=[],
        track_gaps=[prebuild._gap_record(seg1[-1], seg2[0])],
    )
    assert len(walk_segs) == 2
    assert len(ferries) == 1
    assert ferries[0]["name"] == "Sound Ferry"
    assert ferries[0]["distance_m"] > 2500
    assert len(ferries[0]["coords"]) >= 2
    assert gap_labels == ["Sound Ferry"]
    assert len(rem_gaps) == 1 and rem_gaps[0].get("is_ferry") is True

    # Explicit coords ferry
    walk_segs2, ferries2, _, _ = prebuild._extract_ferries_from_segments(
        [seg1],
        ferry_specs=[{"name": "Harbour Ferry", "coords": [[57.01, -5.70], [57.02, -5.71]]}],
        ferry_files=[],
        track_gaps=[],
    )
    assert len(walk_segs2) == 1
    assert len(ferries2) == 1
    assert ferries2[0]["name"] == "Harbour Ferry"


def test_process_track_exclusions_trim_vs_warn():
    # Track starts right at (56.8000, -5.1000) and walks north 2 km
    pts = [
        (56.8000 + i * 0.001, -5.1000, 50.0, f"2025-05-01T09:{i:02d}:00Z")
        for i in range(20)
    ]
    trim_zone = [
        {
            "label": "Home",
            "lat": 56.8000,
            "lon": -5.1000,
            "strip_radius_m": 250.0,
            "warn_radius_m": 1000.0,
            "track_policy": "trim",
        }
    ]
    pub_pts, events = prebuild.process_track_exclusions(pts, trim_zone, default_policy="trim")
    assert len(pub_pts) < len(pts)
    assert any(ev["action"] == "trimmed" for ev in events)
    # First published point must be outside the 250 m strip radius
    assert prebuild.haversine_m(pub_pts[0][0], pub_pts[0][1], 56.8000, -5.1000) > 250.0

    # Warn policy keeps all points intact and emits a warn event
    warn_zone = [{**trim_zone[0], "track_policy": "warn"}]
    pub_pts_w, events_w = prebuild.process_track_exclusions(pts, warn_zone, default_policy="warn")
    assert len(pub_pts_w) == len(pts)
    assert any(ev["action"] == "warn" for ev in events_w)


def test_match_gpx_to_hills_hit_nearmiss_and_far():
    assert prebuild.HILL_MATCH_ELEV_TOLERANCE_M == 30.0
    hills = {
        1: {"name": "Direct Hit", "metres": 900.0, "lat": 56.80000, "lon": -5.10000, "classes": ["M"]},
        2: {"name": "Near Miss", "metres": 890.0, "lat": 56.80050, "lon": -5.10000, "classes": ["C"]},  # ~55m north
        3: {"name": "Far Away", "metres": 800.0, "lat": 56.81000, "lon": -5.10000, "classes": ["Ma"]},  # ~1.1km north
        4: {"name": "Within 30m Elev", "metres": 925.0, "lat": 56.80000, "lon": -5.10000, "classes": ["M"]},  # 20m above 905m
        5: {"name": "Over 30m Elev", "metres": 945.0, "lat": 56.80000, "lon": -5.10000, "classes": ["M"]},  # 40m above 905m
    }
    pts = [
        (56.7990, -5.1000, 850.0),
        (56.8000, -5.1000, 905.0),  # 0m from hills 1/4/5, ~55m from hill 2
        (56.7995, -5.1000, 870.0),
    ]
    hits, near_misses, order = prebuild.match_gpx_to_hills(pts, hills)
    assert hits == [1, 4]
    nm_by_id = {nm["id"]: nm["reason"] for nm in near_misses}
    assert nm_by_id == {2: "25-100m", 5: "elevation"}
    assert "1" in order and "2" in order and "4" in order and "5" in order and "3" not in order


def test_nearby_closest_approach_for_long_linear_walks():
    # Walk A: 20 km south-to-north ending at lat 56.20, lon -5.00 (midpoint ~56.11)
    seg_a = [[-5.0, 56.02 + i * 0.01] for i in range(19)]
    # Walk B: 20 km south-to-north starting at lat 56.20, lon -5.00 (midpoint ~56.29 — ~20 km from A's midpoint!)
    seg_b = [[-5.0, 56.20 + i * 0.01] for i in range(19)]
    # Walk C: far away (~50 km east)
    seg_c = [[-4.2, 56.20 + i * 0.01] for i in range(5)]

    pts_a = prebuild.sample_track_points([seg_a], step_m=500.0)
    pts_b = prebuild.sample_track_points([seg_b], step_m=500.0)
    pts_c = prebuild.sample_track_points([seg_c], step_m=500.0)
    bbox = lambda pts: (min(p[0] for p in pts), max(p[0] for p in pts), min(p[1] for p in pts), max(p[1] for p in pts))

    d_ab = prebuild.min_points_distance_km(pts_a, bbox(pts_a), pts_b, bbox(pts_b), max_km=5.0)
    assert d_ab is not None and d_ab < 0.1, f"Expected touching linear walks to match at ~0 km, got {d_ab}"

    # Walk ~7 km east should be excluded by the 5 km radius
    seg_mid = [[-4.88, 56.20 + i * 0.01] for i in range(5)]
    pts_mid = prebuild.sample_track_points([seg_mid], step_m=500.0)
    assert prebuild.min_points_distance_km(pts_a, bbox(pts_a), pts_mid, bbox(pts_mid), max_km=5.0) is None

    d_ac = prebuild.min_points_distance_km(pts_a, bbox(pts_a), pts_c, bbox(pts_c), max_km=5.0)
    assert d_ac is None


def test_derive_moving_and_elapsed_time_from_gpx(tmp_path: Path):
    assert prebuild.minutes_to_duration(0) == ""
    assert prebuild.minutes_to_duration(65) == "1h 5m"
    assert prebuild.minutes_to_duration(180) == "3h"
    assert prebuild.minutes_to_duration(1500) == "1d 1h"

    # 10 min walking (~80m/min), 10 min stationary break, 10 min walking -> elapsed 30m, moving 20m
    gpx = tmp_path / "walk.gpx"
    pts_xml = []
    for i in range(11):
        lat = 56.8000 + i * 0.00072  # ~80m per minute (~1.33 m/s)
        pts_xml.append(f'<trkpt lat="{lat:.5f}" lon="-5.1000"><ele>{100 + i * 10}</ele><time>2025-05-01T10:{i:02d}:00Z</time></trkpt>')
    # Stationary for 10 minutes at same spot (1-min intervals, 0 m moved)
    end_lat = 56.8000 + 10 * 0.00072
    for i in range(11, 21):
        pts_xml.append(f'<trkpt lat="{end_lat:.5f}" lon="-5.1000"><ele>200</ele><time>2025-05-01T10:{i:02d}:00Z</time></trkpt>')
    # Walk another 10 minutes
    for j in range(1, 11):
        lat = end_lat + j * 0.00072
        pts_xml.append(f'<trkpt lat="{lat:.5f}" lon="-5.1000"><ele>{200 + j * 10}</ele><time>2025-05-01T10:{20 + j:02d}:00Z</time></trkpt>')
    gpx.write_text(
        '<?xml version="1.0"?><gpx version="1.1"><trk><trkseg>' + "".join(pts_xml) + "</trkseg></trk></gpx>",
        encoding="utf-8",
    )
    res = prebuild.parse_gpx(gpx)
    assert res["elapsed_min"] == 30
    assert res["moving_min"] == 20
    assert res["ascent_m"] == 200
    assert res["distance_km"] > 1.4


def test_match_gpx_to_hills_scales_with_spatial_grid():
    """Issue #166: 5,000 hills x 20,000 trackpoints must finish well under 2s with exact hits/near-misses."""
    import time

    hills = {
        i: {
            "id": i,
            "name": f"Hill {i}",
            "lat": 55.0 + (i % 100) * 0.03,
            "lon": -6.0 + (i // 100) * 0.05,
            "metres": 600.0,
            "classes": ["M"],
        }
        for i in range(1, 5001)
    }
    # Target hit on Hill 100 (exact summit) and near-miss on Hill 200 (~60m off), plus far manual extra_id 300
    h100 = hills[100]
    h200 = hills[200]
    pts = [(55.0 + (i % 1000) * 0.0029, -5.99 + (i // 1000) * 0.1, 400.0) for i in range(20000)]
    pts[5000] = (h100["lat"], h100["lon"], h100["metres"])
    pts[12000] = (h200["lat"] + 0.00055, h200["lon"], h200["metres"])  # ~61 m north

    t0 = time.monotonic()
    hits, nears, order = prebuild.match_gpx_to_hills(pts, hills, extra_ids=[300])
    elapsed = time.monotonic() - t0

    assert elapsed < 2.0, f"Expected spatial grid match < 2s, took {elapsed:.2f}s"
    assert 100 in hits
    assert any(n["id"] == 200 and n["reason"] == "25-100m" for n in nears)
    assert order["100"] == 5000
    assert order["200"] == 12000
    assert "300" in order


def test_infer_photo_gps_from_track_interpolation_bst_and_bounds():
    from datetime import datetime, timedelta, timezone
    from walks_lib.tracks import collect_timed_track_segments, infer_photo_gps_from_track

    # Summer walk (July = UK BST = UTC+1): 10:00Z to 12:00Z
    seg = [
        (56.8000, -5.1000, 100.0, "2024-07-14T10:00:00Z"),
        (56.8040, -5.1040, 120.0, "2024-07-14T10:04:00Z"),
        (56.8200, -5.1200, 300.0, "2024-07-14T11:00:00Z"),
        (56.8240, -5.1240, 320.0, "2024-07-14T11:04:00Z"),
    ]
    timed = collect_timed_track_segments([seg])

    # Naive local BST 11:02:00 -> 10:02:00Z (halfway between 10:00Z and 10:04Z, NOT 11:02Z!)
    bst_hit = infer_photo_gps_from_track(datetime(2024, 7, 14, 11, 2, 0), False, timed)
    assert bst_hit is not None
    assert abs(bst_hit[0] - 56.8020) < 1e-5
    assert abs(bst_hit[1] - (-5.1020)) < 1e-5

    # Explicit offset (+02:00): 12:02:00+02:00 -> 10:02:00Z
    tz2 = timezone(timedelta(hours=2))
    explicit_hit = infer_photo_gps_from_track(datetime(2024, 7, 14, 12, 2, 0, tzinfo=tz2), True, timed)
    assert explicit_hit == bst_hit

    # Explicit UTC offset (+00:00): 10:02:00+00:00 -> 10:02:00Z
    explicit_utc = infer_photo_gps_from_track(datetime(2024, 7, 14, 10, 2, 0, tzinfo=timezone.utc), True, timed)
    assert explicit_utc == bst_hit

    # Naive BST photo taken before the walk (10:02:00 BST = 09:02Z) must NOT silently fall back to 10:02Z UTC
    assert infer_photo_gps_from_track(datetime(2024, 7, 14, 10, 2, 0), False, timed) is None

    # Endpoint snap within 180s before track start (10:58:00 BST -> 09:58:00Z, 120s before 10:00Z)
    snap_hit = infer_photo_gps_from_track(datetime(2024, 7, 14, 10, 58, 0), False, timed)
    assert snap_hit == (56.8, -5.1)

    # Too far outside track (>180s before start) -> None
    assert infer_photo_gps_from_track(datetime(2024, 7, 14, 10, 50, 0), False, timed) is None


