"""Unit tests for tools/split_gpx.py (in-place transport & >5 km gap GPX splitter)."""

from __future__ import annotations

import datetime
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import split_gpx

GPX11_HEADER = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<gpx version="1.1" creator="test" '
    'xmlns="http://www.topografix.com/GPX/1/1" '
    'xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">\n'
)


def _make_leg_pts(
    start_lat: float,
    start_lon: float,
    speed_kmh: float,
    n_pts: int,
    step_sec: int,
    start_dt: datetime.datetime,
    hr: int = 115,
) -> tuple[list[str], float, float, datetime.datetime]:
    """Generate north-moving <trkpt> XML lines at a given speed_kmh."""
    # ~111,320 m per degree latitude
    step_m = (speed_kmh * 1000.0 / 3600.0) * step_sec
    dlat = step_m / 111320.0
    lines: list[str] = []
    lat, lon, dt = start_lat, start_lon, start_dt
    for _ in range(n_pts):
        ts = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(
            f'      <trkpt lat="{lat:.6f}" lon="{lon:.6f}">'
            f"<ele>50.0</ele><time>{ts}</time>"
            f"<extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>{hr}</gpxtpx:hr></gpxtpx:TrackPointExtension></extensions>"
            f"</trkpt>"
        )
        lat += dlat
        dt += datetime.timedelta(seconds=step_sec)
    return lines, lat, lon, dt


def _write_gpx(path: Path, segments_xml: list[list[str]], name: str = "Walk") -> Path:
    body = [GPX11_HEADER, f"  <trk><name>{name}</name>"]
    for seg in segments_xml:
        body.append("    <trkseg>")
        body.extend(seg)
        body.append("    </trkseg>")
    body.append("  </trk>\n</gpx>\n")
    path.write_text("\n".join(body), encoding="utf-8")
    return path


def _count_trkpts(path: Path) -> int:
    root = ET.parse(path).getroot()
    return sum(1 for el in root.iter() if el.tag.endswith("}trkpt") or el.tag == "trkpt")


def test_pure_walk_is_left_untouched(tmp_path: Path):
    t0 = datetime.datetime(2024, 5, 1, 9, 0, 0, tzinfo=datetime.timezone.utc)
    pts, _, _, _ = _make_leg_pts(56.0, -5.0, speed_kmh=4.5, n_pts=40, step_sec=10, start_dt=t0)
    gpx = _write_gpx(tmp_path / "2024-05-01.gpx", [pts])

    res = split_gpx.split_gpx_file(gpx, ferry_ways=[])
    assert not res.changed
    assert res.backup_path is None
    assert not (tmp_path / "2024-05-01.gpx.orig").exists()
    assert not (tmp_path / "2024-05-01-transport.gpx").exists()


def test_walk_plus_car_with_traffic_stop_splits_in_place(tmp_path: Path):
    t0 = datetime.datetime(2024, 5, 1, 9, 0, 0, tzinfo=datetime.timezone.utc)
    # 10 min walking at 4.5 km/h
    walk_pts, lat, lon, dt = _make_leg_pts(56.0, -5.0, speed_kmh=4.5, n_pts=60, step_sec=10, start_dt=t0, hr=122)
    # 3 min driving at 50 km/h
    car1_pts, lat, lon, dt = _make_leg_pts(lat, lon, speed_kmh=50.0, n_pts=18, step_sec=10, start_dt=dt, hr=75)
    # 1 min stopped at traffic lights (0.2 km/h)
    stop_pts, lat, lon, dt = _make_leg_pts(lat, lon, speed_kmh=0.2, n_pts=6, step_sec=10, start_dt=dt, hr=72)
    # 3 min driving at 55 km/h
    car2_pts, _, _, _ = _make_leg_pts(lat, lon, speed_kmh=55.0, n_pts=18, step_sec=10, start_dt=dt, hr=74)

    gpx = _write_gpx(tmp_path / "2024-05-01.gpx", [walk_pts + car1_pts + stop_pts + car2_pts])

    # Dry run must not touch anything
    dry_res = split_gpx.split_gpx_file(gpx, ferry_ways=[], dry_run=True)
    assert dry_res.changed
    assert not (tmp_path / "2024-05-01.gpx.orig").exists()
    assert not (tmp_path / "2024-05-01-transport.gpx").exists()

    # Real run splits in place and preserves extensions
    res = split_gpx.split_gpx_file(gpx, ferry_ways=[])
    assert res.changed
    backup = tmp_path / "2024-05-01.gpx.orig"
    transport = tmp_path / "2024-05-01-transport.gpx"
    assert backup.is_file()
    assert gpx.is_file()
    assert transport.is_file()

    # Traffic-light stop should be bridged into a single transport segment
    assert res.transport_segments == 1
    assert _count_trkpts(gpx) >= 55
    assert _count_trkpts(transport) >= 38
    assert "<gpxtpx:hr>122</gpxtpx:hr>" in gpx.read_text(encoding="utf-8")
    assert "<gpxtpx:hr>75</gpxtpx:hr>" in transport.read_text(encoding="utf-8")

    # Re-running on the now-clean walking file is a no-op
    res_again = split_gpx.split_gpx_file(gpx, ferry_ways=[])
    assert not res_again.changed

    # Refuses to overwrite existing .orig backup without --overwrite when a split is needed
    gpx.write_bytes(backup.read_bytes())
    with pytest.raises(FileExistsError):
        split_gpx.split_gpx_file(gpx, ferry_ways=[])


def test_ferry_crossing_is_preserved_in_walking_file(tmp_path: Path):
    t0 = datetime.datetime(2024, 5, 2, 10, 0, 0, tzinfo=datetime.timezone.utc)
    # Walk to pier (4.5 km/h), then 10 min ferry at 24 km/h, then walk off pier
    w1, lat, lon, dt = _make_leg_pts(56.4100, -5.4700, speed_kmh=4.5, n_pts=20, step_sec=10, start_dt=t0)
    ferry_start_lat = lat
    f_pts, lat, lon, dt = _make_leg_pts(lat, lon, speed_kmh=24.0, n_pts=40, step_sec=15, start_dt=dt)
    ferry_end_lat = lat
    w2, _, _, _ = _make_leg_pts(lat, lon, speed_kmh=4.5, n_pts=20, step_sec=10, start_dt=dt)

    gpx = _write_gpx(tmp_path / "2024-05-02.gpx", [w1 + f_pts + w2])

    # Write a local OSM ferry cache covering the ferry leg
    cache_path = tmp_path / "osm_ferries.json"
    cache_path.write_text(
        json.dumps(
            [
                {
                    "id": 12345,
                    "name": "Oban - Craignure",
                    "pts": [[ferry_start_lat, -5.4700], [ferry_end_lat, -5.4700]],
                }
            ]
        ),
        encoding="utf-8",
    )
    ferry_ways = split_gpx.load_ferry_ways(cache_path=cache_path, fetch_if_missing=False)

    res = split_gpx.split_gpx_file(gpx, ferry_ways=ferry_ways)
    assert not res.changed
    assert res.ferry_segments_kept == 1
    assert res.transport_segments == 0
    assert not (tmp_path / "2024-05-02-transport.gpx").exists()


def test_splits_walking_file_when_adjacent_segments_exceed_5km(tmp_path: Path):
    t1 = datetime.datetime(2024, 5, 3, 9, 0, 0, tzinfo=datetime.timezone.utc)
    t2 = datetime.datetime(2024, 5, 3, 14, 0, 0, tzinfo=datetime.timezone.utc)
    # Walk 1 at lat 56.0, Walk 2 at lat 56.1 (~11.1 km north -> > 5 km gap!)
    w1, _, _, _ = _make_leg_pts(56.0000, -5.0, speed_kmh=4.5, n_pts=20, step_sec=10, start_dt=t1)
    w2, _, _, _ = _make_leg_pts(56.1000, -5.0, speed_kmh=4.5, n_pts=20, step_sec=10, start_dt=t2)

    gpx = _write_gpx(tmp_path / "2024-05-03.gpx", [w1, w2])

    res = split_gpx.split_gpx_file(gpx, ferry_ways=[], split_gap_km=5.0)
    assert res.changed
    assert res.walk_groups == 2
    assert res.transport_file is None
    assert (tmp_path / "2024-05-03.gpx.orig").is_file()
    assert (tmp_path / "2024-05-03.gpx").is_file()
    assert (tmp_path / "2024-05-03_140000.gpx").is_file()
    assert _count_trkpts(tmp_path / "2024-05-03.gpx") == 20
    assert _count_trkpts(tmp_path / "2024-05-03_140000.gpx") == 20


def test_entirely_transport_file_moves_to_transport_only(tmp_path: Path):
    t0 = datetime.datetime(2024, 5, 4, 8, 0, 0, tzinfo=datetime.timezone.utc)
    train_pts, _, _, _ = _make_leg_pts(55.9, -3.2, speed_kmh=95.0, n_pts=30, step_sec=10, start_dt=t0)
    gpx = _write_gpx(tmp_path / "2024-05-04.gpx", [train_pts])

    rc = split_gpx.main([str(gpx), "--no-ferries"])
    assert rc == 0
    assert (tmp_path / "2024-05-04.gpx.orig").is_file()
    assert (tmp_path / "2024-05-04-transport.gpx").is_file()
    assert not gpx.exists()
    assert _count_trkpts(tmp_path / "2024-05-04-transport.gpx") == 30


def test_lazy_ferry_loader_and_empty_overpass_error(tmp_path: Path, monkeypatch):
    """Issue #170: pure walks never invoke ferry_loader; transport runs pass a tight bbox; empty Overpass body fails clearly."""
    t0 = datetime.datetime(2024, 5, 5, 9, 0, 0, tzinfo=datetime.timezone.utc)
    walk_pts, _, _, _ = _make_leg_pts(56.5, -5.2, speed_kmh=4.5, n_pts=20, step_sec=15, start_dt=t0)
    walk_gpx = _write_gpx(tmp_path / "2024-05-05-walk.gpx", [walk_pts])

    calls = []

    def fake_loader(bbox):
        calls.append(bbox)
        return []

    split_gpx.split_gpx_file(walk_gpx, ferry_ways=[], dry_run=True, ferry_loader=fake_loader)
    assert calls == [], "Pure walk should not trigger any Overpass ferry lookup"

    car_pts, _, _, _ = _make_leg_pts(56.5, -5.2, speed_kmh=60.0, n_pts=25, step_sec=10, start_dt=t0)
    car_gpx = _write_gpx(tmp_path / "2024-05-05-car.gpx", [car_pts])
    split_gpx.split_gpx_file(car_gpx, ferry_ways=[], dry_run=True, ferry_loader=fake_loader)
    assert len(calls) == 1
    s, w, n, e = calls[0]
    assert (n - s) < 0.3 and (e - w) < 0.3, f"Expected tight bbox around transport segment, got {calls[0]}"

    # Empty Overpass body produces a clear error message rather than raw JSONDecodeError
    class _EmptyResp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return b""

    monkeypatch.setattr(split_gpx.urllib.request, "urlopen", lambda req, timeout=20: _EmptyResp())
    import pytest

    with pytest.raises(RuntimeError, match="empty response body"):
        split_gpx.load_ferry_ways(cache_path=None, bbox=(56.4, -5.3, 56.6, -5.1), fetch_if_missing=True)


def test_bundled_uk_ferries_offline_in_split_gpx_and_find_ferries(monkeypatch):
    """Issue #172: bundled tools/data/osm_ferries_uk.json loads offline with zero network calls."""
    import find_ferries

    def _forbid_network(*args, **kwargs):
        raise AssertionError("Network call attempted despite bundled UK ferry dataset")

    monkeypatch.setattr(split_gpx.urllib.request, "urlopen", _forbid_network)
    monkeypatch.setattr(find_ferries.urllib.request, "urlopen", _forbid_network)

    assert split_gpx.BUNDLED_FERRIES_PATH.is_file(), "Bundled tools/data/osm_ferries_uk.json missing"
    assert find_ferries.BUNDLED_FERRIES_PATH == split_gpx.BUNDLED_FERRIES_PATH

    split_ways = split_gpx.load_ferry_ways(cache_path=split_gpx.BUNDLED_FERRIES_PATH, fetch_if_missing=False)
    assert len(split_ways) > 100
    assert all(w.pts and len(w.pts) >= 2 for w in split_ways)

    # find_ferries default call loads the bundled dataset without touching Overpass
    ff_ways = find_ferries.fetch_osm_ferries(find_ferries.DEFAULT_BBOX)
    assert len(ff_ways) == len(split_ways)
    assert any("woolwich" in w["name"].lower() or "ferry" in w["name"].lower() for w in ff_ways)


