"""Layer 2 integration tests: all 20 Site Lint rules, route caching, live vs staging isolation, and Hugo HTML."""

from __future__ import annotations

import json
import re
from pathlib import Path

import exif_gps
from conftest import create_rich_site, make_gpx, make_jpeg_with_gps, run_hugo, run_prebuild


def test_all_20_site_lint_rules_and_suppression(tmp_path: Path):
    """Verify every Site Lint rule triggers cleanly with exact behaviour and respects maintenance_ignore."""
    site = create_rich_site(tmp_path)

    # 1. Malformed front matter + schema + ignore typo + ferry spec + implausible stats + legacy link + broken link
    p_fm = site / "content" / "posts" / "2026" / "05" / "01" / "lint-fm-test"
    p_fm.mkdir(parents=True)
    long_prefix = chr(0x1F6B6) * 80
    (p_fm / "index.md").write_text(
        f"""---
title: "Lint FM Test"
date: 2026-05-01
slug: "lint-fm-test"
subtitle: "Testing front matter"
categories: Walks
subtile: "typo key"
distance_mi: "5 mi"
ascent_m: 100
moving_duration: 4h
elapsed_duration: 2h
maintenance_ignore:
  - bogus-rule-name
ferries:
  - name: "Bad Ferry"
    start_km: 5
    end_km: 2
---
Check [old link](https://old.example.org/2020/01/01/hello/) and [dead link](/2020/01/01/does-not-exist/).
{long_prefix} [long dead link](/2026/01/01/missing-long-target/).
""",
        encoding="utf-8",
    )

    # 2. Duplicate permalink with p_fm + missing-walk-data + unknown-category
    p_dup = site / "content" / "posts" / "2026" / "05" / "01" / "lint-dup-test"
    p_dup.mkdir(parents=True)
    (p_dup / "index.md").write_text(
        """---
title: "Lint Dup Test"
date: 2026-05-01
slug: "lint-fm-test"
subtitle: "Duplicate permalink"
categories: ["Walks", "Not A Real Category"]
---
Duplicate!
""",
        encoding="utf-8",
    )

    # 3. Uncategorised post
    p_uncat = site / "content" / "posts" / "2026" / "05" / "02" / "lint-uncat"
    p_uncat.mkdir(parents=True)
    (p_uncat / "index.md").write_text(
        """---
title: "Uncategorised Post"
subtitle: "No category"
date: 2026-05-02
---
Just notes.
""",
        encoding="utf-8",
    )

    # 4. Media hygiene + ascent-discrepancy + distance-discrepancy + GPX/FIT exclusion from unused-bundle-file
    p_media = site / "content" / "posts" / "2026" / "05" / "03" / "lint-media-test"
    p_media.mkdir(parents=True)
    pts = [
        (56.9000 + i * 0.00033, -5.2000, 10.0 + i * 3.2, f"2026-05-03T09:{i:02d}:00Z")
        for i in range(60)
    ]  # ~2.2 km (~1.35 mi), ~190m ascent, 59 min moving/elapsed -> triggers distance, ascent, and duration discrepancies
    (p_media / "track.gpx").write_text(make_gpx([pts]), encoding="utf-8")
    (p_media / "extra.fit").write_bytes(b"\x0e\x10\x00\x00")
    (p_media / "empty-alt.jpg").write_bytes(b"x" * 100)
    (p_media / "my_cliff_photo.jpg").write_bytes(b"x" * 100)
    (p_media / "good_photo.jpg").write_bytes(b"x" * 30000)  # > 0.02 MB -> oversized-image
    (p_media / "orphan_img.png").write_bytes(b"x" * 100)  # -> unused-bundle-file
    (p_media / "index.md").write_text(
        """---
title: "Lint Media Test"
subtitle: "Media, ascent, distance, pace"
date: 2026-05-03
categories: ["Walks"]
tags: ["Coast", "Munros", "coast"]
distance_mi: 5.0
ascent_m: 2500
duration: 20m
---
![](empty-alt.jpg)
![my_cliff_photo.jpg](my_cliff_photo.jpg)
![my cliff photo](my_cliff_photo.jpg)
![Sunlight on the sea cliffs](good_photo.jpg)
""",
        encoding="utf-8",
    )

    # 5. Suppressed post: would trigger missing-subtitle + missing-track + uncategorised, all ignored
    p_ign = site / "content" / "posts" / "2026" / "05" / "04" / "lint-ignored"
    p_ign.mkdir(parents=True)
    (p_ign / "index.md").write_text(
        """---
title: "Ignored Walk"
date: 2026-05-04
distance_mi: 3.0
maintenance_ignore: all
---
Suppressed.
""",
        encoding="utf-8",
    )

    res = run_prebuild(site, "--staging", "--lint")
    assert res.returncode == 0, f"prebuild --lint crashed:\n{res.stderr}"
    assert "DoBIH near misses" not in res.stdout
    assert "Site lint:" in res.stdout
    assert "errors" in res.stdout and "warnings" in res.stdout and "info" in res.stdout
    # Verify Site lint summary prints one rule per line, aligned at column 11
    summary_idx = next(i for i, ln in enumerate(res.stdout.splitlines()) if ln.startswith("Site lint:"))
    summary_lines = res.stdout.splitlines()[summary_idx + 1 :]
    assert len(summary_lines) == 22, f"Expected 1 line per triggered rule (22), got {len(summary_lines)}:\n{summary_lines}"
    assert any(ln.startswith(" " * 11) for ln in summary_lines)
    for ln in summary_lines:
        assert "," not in ln, f"Expected one rule per line without commas: {ln!r}"
        assert len(ln) <= 80, f"Summary line exceeded 80 chars ({len(ln)}): {ln!r}"

    maint = json.loads((site / "data" / "generated" / "maintenance.json").read_text(encoding="utf-8"))

    def find_lint_diagnostic(file_path: str, rule: str, message_fragment: str):
        post = next(p for p in maint["lint_posts"] if p["file"] == file_path)
        return next(
            (row, diagnostic)
            for row in post["hunks"]
            for diagnostic in row.get("diags") or []
            if diagnostic["rule"] == rule and message_fragment in diagnostic["message"]
        )

    def selected_text(file_path: str, rule: str, message_fragment: str) -> str:
        row, diagnostic = find_lint_diagnostic(file_path, rule, message_fragment)
        start, end = diagnostic["hl"]
        return row["t"][start:end]

    by_rule = {}
    files_with_issues = set()
    for p in maint["lint_posts"]:
        files_with_issues.add(p["file"])
        for row in p["hunks"]:
            for d in row.get("diags") or []:
                by_rule.setdefault(d["rule"], []).append((p["file"], row["n"], d["message"]))
                assert "hl" in d, f"Diagnostic has no selection: {p['file']}:{row['n']} {d['rule']}"
                start, end = d["hl"]
                assert 0 <= start <= end <= len(row["t"]), (
                    f"Invalid selection for {d['rule']}: {d['hl']} in {row['t']!r}"
                )

    fm_test_file = "content/posts/2026/05/01/lint-fm-test/index.md"
    assert selected_text(fm_test_file, "unknown-frontmatter-key", "subtile") == "subtile"
    assert selected_text(fm_test_file, "invalid-frontmatter-type", "`categories`") == "Walks"
    assert selected_text(fm_test_file, "invalid-maintenance-ignore", "bogus-rule-name") == "bogus-rule-name"
    assert selected_text(fm_test_file, "invalid-ferry-spec", "start_km`/`end_km") == "2"
    assert selected_text(fm_test_file, "duplicate-permalink", "Duplicate permalink") == "lint-fm-test"
    assert selected_text(fm_test_file, "implausible-walk-stats", "moving_duration") == "4h"
    assert selected_text(fm_test_file, "broken-links", "does-not-exist") == "/2020/01/01/does-not-exist/"
    long_target = "/2026/01/01/missing-long-target/"
    fm_lines = (p_fm / "index.md").read_text(encoding="utf-8").splitlines()
    long_link_line_number = next(index for index, line in enumerate(fm_lines, 1) if long_target in line)
    long_link_line = fm_lines[long_link_line_number - 1]
    long_target_start = long_link_line.index(long_target)
    expected_start_column = len(long_link_line[:long_target_start].encode("utf-16-le")) // 2 + 1
    expected_end_column = len(
        long_link_line[: long_target_start + len(long_target)].encode("utf-16-le")
    ) // 2 + 1
    assert (
        f"lint-fm-test/index.md:{long_link_line_number}:"
        f"{expected_start_column}-{expected_end_column}: error[broken-links]: "
        f"Dead internal link: `{long_target}`"
    ) in res.stdout
    assert selected_text(
        "content/posts/2026/05/03/lint-media-test/index.md",
        "distance-discrepancy",
        "Front matter",
    ) == "5.0"
    assert selected_text(
        "content/posts/2026/05/03/lint-media-test/index.md",
        "ascent-discrepancy",
        "Front matter",
    ) == "2500"
    assert selected_text(
        "content/posts/2026/05/03/lint-media-test/index.md",
        "duration-discrepancy",
        "Front matter",
    ) == "20m"
    assert selected_text(
        "content/posts/2026/05/01/lint-dup-test/index.md",
        "unknown-category",
        "Not A Real Category",
    ) == "Not A Real Category"
    assert selected_text(
        "content/posts/2026/05/01/lint-fm-test/index.md",
        "legacy-self-links",
        "https://old.example.org/2020/01/01/hello/",
    ) == "https://old.example.org/2020/01/01/hello/"
    assert selected_text(
        "content/posts/2026/05/03/lint-media-test/index.md",
        "oversized-image",
        "good_photo.jpg",
    ) == "good_photo.jpg"
    assert selected_text(
        "content/posts/2025/05/01/harbour-to-summit/index.md",
        "location-warning",
        "warn-photo.jpg",
    ) == "warn-photo.jpg"
    assert selected_text(
        fm_test_file,
        "missing-track",
        "no `.gpx` or `.fit`",
    ) == "Lint FM Test"
    _, missing_subtitle = find_lint_diagnostic(
        "content/posts/2026/06/10/summit-to-cove/index.md",
        "missing-subtitle",
        "Missing front-matter subtitle",
    )
    assert missing_subtitle["hl"][0] == missing_subtitle["hl"][1]
    _, near_miss = find_lint_diagnostic(
        "content/posts/2025/05/01/harbour-to-summit/index.md",
        "near-misses",
        "Passed",
    )
    assert near_miss["hl"][0] == near_miss["hl"][1]
    _, unused_bundle_file = find_lint_diagnostic(
        "content/posts/2026/05/03/lint-media-test/index.md",
        "unused-bundle-file",
        "orphan_img.png",
    )
    assert unused_bundle_file["hl"][0] == unused_bundle_file["hl"][1]
    _, uncategorised = find_lint_diagnostic(
        "content/posts/2026/05/02/lint-uncat/index.md",
        "uncategorised",
        "no assigned categories",
    )
    assert uncategorised["hl"][0] == uncategorised["hl"][1]
    missing_walk_file = by_rule["missing-walk-data"][0][0]
    _, missing_walk_data = find_lint_diagnostic(
        missing_walk_file,
        "missing-walk-data",
        "Missing walk front matter",
    )
    assert missing_walk_data["hl"][0] == missing_walk_data["hl"][1]
    assert selected_text(
        "content/posts/2026/05/03/lint-media-test/index.md",
        "duplicate-tags",
        "Duplicate tag",
    ) == "coast"

    expected_all_22 = {
        "unknown-frontmatter-key",
        "invalid-frontmatter-type",
        "invalid-maintenance-ignore",
        "duplicate-permalink",
        "duplicate-tags",
        "broken-links",
        "unknown-category",
        "uncategorised",
        "invalid-ferry-spec",
        "distance-discrepancy",
        "ascent-discrepancy",
        "duration-discrepancy",
        "implausible-walk-stats",
        "missing-walk-data",
        "missing-subtitle",
        "missing-track",
        "near-misses",
        "location-warning",
        "legacy-self-links",
        "unused-bundle-file",
        "missing-image-alt",
        "oversized-image",
    }
    missing = expected_all_22 - set(by_rule.keys())
    assert not missing, f"Expected all 22 lint rules to trigger; missing: {missing}"

    # Duplicate permalink must be reported on BOTH distinct files
    dup_files = sorted(fp for fp, _, _ in by_rule["duplicate-permalink"])
    assert dup_files == [
        "content/posts/2026/05/01/lint-dup-test/index.md",
        "content/posts/2026/05/01/lint-fm-test/index.md",
    ]

    # unused-bundle-file must flag orphan_img.png and NEVER .gpx or .fit
    unused_msgs = [m for _, _, m in by_rule["unused-bundle-file"]]
    assert any("orphan_img.png" in m for m in unused_msgs)
    assert not any(".gpx" in m or ".fit" in m for m in unused_msgs)

    # missing-image-alt must catch empty + filename + stem, NOT descriptive alt
    alt_msgs = [m for _, _, m in by_rule["missing-image-alt"]]
    assert len(alt_msgs) == 3
    assert not any("good_photo.jpg" in m for m in alt_msgs)
    media_post = next(
        p for p in maint["lint_posts"]
        if p["file"] == "content/posts/2026/05/03/lint-media-test/index.md"
    )
    empty_alt = next(
        d
        for row in media_post["hunks"]
        for d in row.get("diags") or []
        if d["rule"] == "missing-image-alt" and "empty-alt.jpg" in d["message"]
    )
    assert empty_alt["hl"] == [2, 2]
    assert "lint-media-test/index.md:11:3-3: info[missing-image-alt]:" in res.stdout
    filename_alt = next(
        d
        for row in media_post["hunks"]
        for d in row.get("diags") or []
        if d["rule"] == "missing-image-alt" and "my_cliff_photo.jpg" in d["message"]
    )
    assert filename_alt["hl"] == [2, 20]
    assert "lint-media-test/index.md:12:3-21: info[missing-image-alt]:" in res.stdout

    # maintenance_ignore: all must suppress p_ign completely
    assert "content/posts/2026/05/04/lint-ignored/index.md" not in files_with_issues


def test_route_caching_and_rebuild_flag(tmp_path: Path):
    site = create_rich_site(tmp_path)

    r1 = run_prebuild(site)
    assert r1.returncode == 0, r1.stderr
    assert "Prebuild complete:\n" in r1.stdout
    assert "\n  3 GPX routes (0 cached, 2 rebuilt)\n" in r1.stdout
    assert "0 cached, 2 rebuilt" in r1.stdout

    r2 = run_prebuild(site)
    assert r2.returncode == 0, r2.stderr
    assert "2 cached, 0 rebuilt" in r2.stdout

    # Issue #196: touching a global config file without changing its content must NOT trigger rebuilds
    ts_path = site / "data" / "track_styles.yaml"
    ts_path.write_text("styles: {}\n", encoding="utf-8")
    assert "0 cached, 2 rebuilt" in run_prebuild(site).stdout  # first time file was added
    import os, time
    future_t = time.time() + 3600
    os.utime(ts_path, (future_t, future_t))
    r_touch = run_prebuild(site)
    assert r_touch.returncode == 0, r_touch.stderr
    assert "2 cached, 0 rebuilt" in r_touch.stdout

    # Issue #196: editing a GPX file even with an OLDER mtime MUST invalidate and rebuild that route
    post_dir = site / "content" / "posts" / "2025" / "05" / "01" / "harbour-to-summit"
    gpx_file = next(post_dir.glob("*.gpx"))
    gpx_file.write_text(gpx_file.read_text(encoding="utf-8") + "\n<!-- revised -->\n", encoding="utf-8")
    old_t = time.time() - 86400 * 365
    os.utime(gpx_file, (old_t, old_t))
    r_old_mtime = run_prebuild(site, "-vv")
    assert r_old_mtime.returncode == 0, r_old_mtime.stderr
    assert "1 cached, 1 rebuilt" in r_old_mtime.stdout
    assert "track/ferry file content changed" in r_old_mtime.stdout

    # Issue #196: editing distance_mi in front matter MUST invalidate that route's elevation scaling cache
    md_file = post_dir / "index.md"
    md_file.write_text(
        re.sub(r"distance_mi:\s*[0-9.]+", "distance_mi: 9.9", md_file.read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    r_fm = run_prebuild(site, "-vv")
    assert r_fm.returncode == 0, r_fm.stderr
    assert "1 cached, 1 rebuilt" in r_fm.stdout
    assert "front-matter track/ferry/distance/hills changed" in r_fm.stdout

    r3 = run_prebuild(site, "--rebuild-routes")
    assert r3.returncode == 0, r3.stderr
    assert "0 cached, 2 rebuilt" in r3.stdout

    # Running staging then live must clean up stale maintenance.json and staging-only exports on live
    assert run_prebuild(site, "--staging").returncode == 0
    assert (site / "data" / "generated" / "maintenance.json").is_file()
    assert (site / "static" / "maintenance" / "exports" / "hill-bagging.csv").is_file()
    assert run_prebuild(site).returncode == 0
    assert not (site / "data" / "generated" / "maintenance.json").exists()
    assert not (site / "static" / "maintenance" / "exports" / "hill-bagging.csv").exists()


def test_live_vs_staging_isolation_and_privacy(built_sites):
    live_out: Path = built_sites["live_out"]
    staging_out: Path = built_sites["staging_out"]
    live_site: Path = built_sites["live_site"]

    # Live build must NEVER emit maintenance pages, export files, all_photos.json, or draft posts
    assert not (live_out / "maintenance").exists()
    assert not (live_out / "exports").exists()
    assert not (live_out / "generated" / "all_photos.json").exists()
    assert not (live_out / "2026" / "07" / "01" / "draft-walk").exists()

    # /hills/ page should not show DoBIH intro text or hill-bagging.csv download link
    hills_html = (live_out / "hills" / "index.html").read_text(encoding="utf-8")
    assert "hill-bagging.csv" not in hills_html
    assert "hills-database.co.uk" not in hills_html

    # Live build must emit core pages + fingerprinted CSS/JS
    assert (live_out / "index.html").is_file()
    assert (live_out / "sidebar.html").is_file()
    assert list((live_out / "css").glob("main.min.*.css"))
    assert list((live_out / "js").glob("walk-map.min.*.js"))
    assert list((live_out / "js").glob("gallery.min.*.js"))

    # Privacy: published home-photo.jpg (inside 250m strip radius) has GPS stripped; source is untouched
    pub_home = live_out / "2025" / "05" / "01" / "harbour-to-summit" / "home-photo.jpg"
    src_home = live_site / "content" / "posts" / "2025" / "05" / "01" / "harbour-to-summit" / "home-photo.jpg"
    pub_safe = live_out / "2025" / "05" / "01" / "harbour-to-summit" / "safe-photo.jpg"
    assert pub_home.is_file()
    assert exif_gps.extract_jpeg_gps(pub_home) is None, "Published photo inside strip_radius_m still has GPS!"
    assert exif_gps.extract_jpeg_gps(src_home) is not None, "Source photo in content/posts/ was mutated!"
    assert exif_gps.extract_jpeg_gps(pub_safe) is not None, "Safe photo outside exclusion zone lost GPS!"

    # Staging build MUST emit maintenance/lint, maintenance/exports, maintenance/photo-map, draft posts, and post lint badges
    assert (staging_out / "maintenance" / "lint" / "index.html").is_file()
    assert (staging_out / "maintenance" / "exports" / "index.html").is_file()
    assert (staging_out / "maintenance" / "exports" / "hill-bagging.csv").is_file()
    assert "hill-bagging.csv" in (staging_out / "maintenance" / "exports" / "index.html").read_text(encoding="utf-8")
    assert (staging_out / "maintenance" / "photo-map" / "index.html").is_file()
    assert (staging_out / "2026" / "07" / "01" / "draft-walk" / "index.html").is_file()
    assert "post-lint-badge" in (staging_out / "index.html").read_text(encoding="utf-8")
    assert "post-lint-badge" not in (live_out / "index.html").read_text(encoding="utf-8")


def test_rendered_html_features(built_sites):
    staging_out: Path = built_sites["staging_out"]
    staging_site: Path = built_sites["staging_site"]

    # 1. Track color priority: post 1 is in Example Coast Path (priority 100, #7b2cbf) + Munros (priority 20, #d97706)
    route_json = json.loads(
        (staging_site / "static" / "generated" / "routes" / "2025-05-01-harbour-to-summit.json").read_text(encoding="utf-8")
    )
    assert route_json["properties"]["color"] == "#7b2cbf"
    assert route_json["properties"]["ferries"], "Expected ferry crossing in route JSON"
    all_routes = json.loads((staging_site / "static" / "generated" / "all_routes.geojson").read_text(encoding="utf-8"))
    ferry_feats = [f for f in all_routes["features"] if f["properties"].get("kind") == "ferry"]
    assert ferry_feats and ferry_feats[0]["properties"]["color"] == "#7b2cbf"

    # 2. Walk post HTML: author color, hill match (Ben Example), ferry badge/map data, nearby walk
    post1_html = (staging_out / "2025" / "05" / "01" / "harbour-to-summit" / "index.html").read_text(encoding="utf-8")
    assert "--post-bg:#f6f8f4" in post1_html
    assert "Ben Example" in post1_html
    assert "walk-map" in post1_html
    nearby_data = json.loads((staging_site / "data" / "generated" / "nearby.json").read_text(encoding="utf-8"))
    p1_nearby = nearby_data.get("/2025/05/01/harbour-to-summit/") or []
    assert p1_nearby and p1_nearby[0]["url"] == "/2026/06/10/summit-to-cove/"
    assert p1_nearby[0]["distance_km"] == 0.0

    # 3. Category page: chained stage table includes both stages and cumulative totals
    cat_html = (staging_out / "categories" / "example-coast-path" / "index.html").read_text(encoding="utf-8")
    assert "Harbour Town" in cat_html
    assert "Summit Point" in cat_html
    assert 'data-route-cum="3 mi"' in cat_html

    # 4. Archives page & yearly archive pages (/2025/, /2026/)
    arch_html = (staging_out / "archives" / "index.html").read_text(encoding="utf-8")
    assert "2025" in arch_html and "2026" in arch_html
    y2025_html = (staging_out / "2025" / "index.html").read_text(encoding="utf-8")
    assert "Entries in 2025" in y2025_html
    assert "archive-entry-list" in y2025_html
    assert "Harbour Town → Summit Point" in y2025_html
    assert "Summit Point → Cove Bay" not in y2025_html
    y2026_html = (staging_out / "2026" / "index.html").read_text(encoding="utf-8")
    assert "Entries in 2026" in y2026_html
    assert "Summit Point → Cove Bay" in y2026_html
    assert "Harbour Town → Summit Point" not in y2026_html

    # 5. Categories tree page: expandable tree markup present
    cats_html = (staging_out / "categories" / "index.html").read_text(encoding="utf-8")
    assert "Expand all" in cats_html

    # 6. Site Lint page & Maintenance sidebar subsections
    lint_html = (staging_out / "maintenance" / "lint" / "index.html").read_text(encoding="utf-8")
    assert "lint-table" in lint_html or "Site lint" in lint_html
    sidebar_html = (staging_out / "sidebar.html").read_text(encoding="utf-8")
    for heading in ("Tools", "Page lists", "Temporary"):
        assert f">{heading}</h4>" in sidebar_html


def test_derived_walk_stats_suppress_missing_walk_data_and_render(tmp_path: Path):
    site = create_rich_site(tmp_path)
    p_dir = site / "content" / "posts" / "2026" / "06" / "15" / "track-only-walk"
    p_dir.mkdir(parents=True)
    pts_xml = []
    for i in range(11):
        lat = 56.7500 + i * 0.0010  # ~111m per minute
        pts_xml.append(
            f'<trkpt lat="{lat:.5f}" lon="-5.2000"><ele>{100 + i * 15}</ele><time>2026-06-15T09:{i:02d}:00Z</time></trkpt>'
        )
    # 5-min stationary break
    top_lat = 56.7500 + 10 * 0.0010
    for i in range(11, 16):
        pts_xml.append(
            f'<trkpt lat="{top_lat:.5f}" lon="-5.2000"><ele>250</ele><time>2026-06-15T09:{i:02d}:00Z</time></trkpt>'
        )
    (p_dir / "route.gpx").write_text(
        '<?xml version="1.0"?><gpx version="1.1"><trk><trkseg>' + "".join(pts_xml) + "</trkseg></trk></gpx>",
        encoding="utf-8",
    )
    (p_dir / "index.md").write_text(
        """---
title: "Track Only Walk"
slug: "track-only-walk"
subtitle: "Stats derived automatically from GPX"
date: 2026-06-15T09:00:00Z
categories: ["Walks"]
---

All stats should be derived from the GPX track without triggering missing-walk-data.
""",
        encoding="utf-8",
    )

    # First run (rebuilt) + second run (cached) must both suppress missing-walk-data and populate routes.json
    for _ in range(2):
        res = run_prebuild(site, "--staging")
        assert res.returncode == 0, res.stderr
        maint = json.loads((site / "data" / "generated" / "maintenance.json").read_text(encoding="utf-8"))
        mwd_urls = {x["url"] for x in maint.get("missing_walk_data_posts") or []}
        assert "/2026/06/15/track-only-walk/" not in mwd_urls

        routes = json.loads((site / "data" / "generated" / "routes.json").read_text(encoding="utf-8"))
        rt = routes["/2026/06/15/track-only-walk/"]
        assert rt["distance_mi"] > 0.5
        assert rt["ascent_m"] == 150
        assert rt["moving_duration"] == "10m"
        assert rt["elapsed_duration"] == "15m"

    # Build with Hugo and confirm walk summary renders derived stats spelled out in days/hours/minutes
    out = tmp_path / "public"
    hres = run_hugo(site, out)
    assert hres.returncode == 0, hres.stderr
    html = (out / "2026" / "06" / "15" / "track-only-walk" / "index.html").read_text(encoding="utf-8")
    assert "Distance:" in html
    assert "150 m" in html
    assert "Moving time:" in html and "10 minutes" in html
    assert "Elapsed time:" in html and "15 minutes" in html


def test_chronological_hill_bag_numbers(built_sites):
    """Issue #133: posts show per-list bag numbers for first ascents; hill pages show each hill's number."""
    import json

    live_site: Path = built_sites["live_site"]
    live_out: Path = built_sites["live_out"]
    hills = json.loads((live_site / "data" / "generated" / "hills.json").read_text(encoding="utf-8"))

    post_url = "/2025/05/01/harbour-to-summit/"
    counts = {c["code"]: c for c in hills["post_counts"][post_url]}
    assert counts["M"]["numbers"] == [1] and counts["M"]["total"] == 1 and counts["M"]["label"] == "#1"
    assert counts["Ma"]["numbers"] == [1] and counts["Ma"]["total"] == 2
    assert "C" not in counts  # Meall Near (the only Corbett) was not climbed
    assert [c["code"] for c in hills["post_counts"][post_url]] == ["M", "Ma"]  # hill_lists.yaml order

    slug, ben = next((s, h) for s, h in hills["bagged"].items() if h["name"] == "Ben Example")
    assert {(b["code"], b["name"], b["number"], b["total"]) for b in ben["bag_numbers"]} == {
        ("M", "Munro", 1, 1),
        ("Ma", "Marilyn", 1, 2),
    }

    post_html = (live_out / "2025" / "05" / "01" / "harbour-to-summit" / "index.html").read_text(encoding="utf-8")
    assert re.search(r'class="?post-hill-counts"?', post_html)
    assert re.search(r'>Munros</a>:\s*<span class="?post-hill-count-nums"?>#1</span>\s*of 1<', post_html)
    assert re.search(r'>Marilyns</a>:\s*<span class="?post-hill-count-nums"?>#1</span>\s*of 2<', post_html)

    hill_html = (live_out / "hills" / slug / "index.html").read_text(encoding="utf-8")
    assert re.search(r'class="?hill-bag-numbers"?', hill_html)
    assert re.search(r">Munro</a>\s*#1 of 1<", hill_html)
    assert re.search(r">Marilyn</a>\s*#1 of 2<", hill_html)

    # A post with no hills has no counts line.
    p2_html = (live_out / "2026" / "06" / "10" / "summit-to-cove" / "index.html").read_text(encoding="utf-8")
    assert "post-hill-counts" not in p2_html


def test_responsive_webp_post_images_and_exif_privacy(built_sites, tmp_path: Path):
    """Issue #152: raster bundle photos emit responsive WebP srcset while keeping originals for lightbox and dropping EXIF."""
    import exif_gps
    from conftest import make_real_jpeg_with_gps, run_postbuild

    live_out: Path = built_sites["live_out"]
    post_dir = live_out / "2026" / "06" / "10" / "summit-to-cove"
    post_html = (post_dir / "index.html").read_text(encoding="utf-8")

    # Responsive WebP srcset with 480/800/1000w (capped at 1000px original width) and data-full pointing to original
    m = re.search(r'<img\b[^>]*alt="Looking back along the cliffs"[^>]*>', post_html)
    assert m, "Expected cliff-view.jpg <img> tag in post HTML"
    tag = m.group(0)
    assert re.search(r'src="?[^"\s>]+\.webp"?', tag), f"Expected .webp default src in {tag}"
    assert "srcset=" in tag and "480w" in tag and "800w" in tag and "1000w" in tag, f"Missing srcset widths in {tag}"
    assert "1200w" not in tag and "1600w" not in tag, f"Should not upscale beyond 1000px in {tag}"
    assert "sizes=" in tag and "width=" in tag and "height=" in tag, f"Missing responsive attrs in {tag}"
    assert re.search(r'decoding="?async"?', tag), f"Missing decoding=async in {tag}"
    assert re.search(r'data-full="?[^"\s>]*cliff-view\.jpg"?', tag), f"Missing data-full original in {tag}"

    # Original JPEG is still published alongside WebP derivatives
    assert (post_dir / "cliff-view.jpg").is_file()
    webps = sorted(post_dir.glob("cliff-view*.webp"))
    assert len(webps) == 3, f"Expected 3 WebP derivatives (480, 800, 1000), got {webps}"
    for wp in webps:
        raw = wp.read_bytes()
        assert raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
        # Hugo strips EXIF from processed derivatives even though the source JPEG had GPS
        assert b"EXIF" not in raw and b"Exif" not in raw, f"Unexpected EXIF data in WebP derivative {wp.name}"

    # Strip-location post with a real GPS-tagged JPEG: original is GPS-stripped by postbuild and WebP has no EXIF
    site = create_rich_site(tmp_path)
    sp = site / "content" / "posts" / "2026" / "06" / "20" / "private-photo-walk"
    sp.mkdir(parents=True)
    (sp / "secret.jpg").write_bytes(make_real_jpeg_with_gps(56.8123, -5.1234))
    (sp / "index.md").write_text(
        """---
title: "Private Photo Walk"
slug: "private-photo-walk"
date: 2026-06-20T09:00:00Z
categories: ["Walks"]
strip_location: true
---

{{< gallery >}}
![Garden gate](secret.jpg)
{{< /gallery >}}
""",
        encoding="utf-8",
    )
    assert run_prebuild(site).returncode == 0
    out = tmp_path / "public"
    assert run_hugo(site, out).returncode == 0
    assert run_postbuild(site, out, "--no-search").returncode == 0

    sp_out = out / "2026" / "06" / "20" / "private-photo-walk"
    assert exif_gps.extract_jpeg_gps((sp_out / "secret.jpg").read_bytes()) is None
    sp_webps = sorted(sp_out.glob("secret*.webp"))
    assert len(sp_webps) == 3
    for wp in sp_webps:
        assert b"EXIF" not in wp.read_bytes()


def test_hill_list_multi_ascent_dropdown(tmp_path: Path):
    """Issue #159: hills with multiple ascents show first ascent date + compact +N details dropdown."""
    site = create_rich_site(tmp_path)
    # Add two extra ascents for Ben Example (DoBIH #1001, already climbed in 2025-05-01 post)
    (site / "data" / "ascents_extra.yaml").write_text(
        """ascents:
  - dobih: 1001
    date: "2020-07-04"
    note: "Pre-blog ascent"
  - dobih: 1001
    date: "2023-08-12"
    note: "Summer return"
""",
        encoding="utf-8",
    )
    res = run_prebuild(site, "--verbose")
    assert res.returncode == 0, res.stderr
    assert "Scanning" in res.stdout and "Building nearby posts index" in res.stdout
    out = tmp_path / "public"
    assert run_hugo(site, out).returncode == 0

    munros_html = (out / "hills" / "munros" / "index.html").read_text(encoding="utf-8")
    assert ">First ascent</th>" in munros_html
    assert re.search(r'data-sort-type="?num"?[^>]*>Ascents</th>', munros_html)
    assert re.search(r'class="?hill-ascent-first"?>2020-07-04<', munros_html)
    assert re.search(r'class="?hill-ascents-cell"?[^>]*data-sort="?3"?', munros_html)
    assert re.search(r'class="?hill-ascents-more"?', munros_html)
    assert re.search(r'>3</summary>', munros_html)
    assert "2023-08-12" in munros_html and "2025-05-01" in munros_html
    # Issue #177: hill map filter containers and per-hill ascent years
    assert 'id="hill-status-filters"' in munros_html or "id=hill-status-filters" in munros_html
    assert 'id="hill-year-filters"' in munros_html or "id=hill-year-filters" in munros_html
    assert 'data-status-filter-id="hill-status-filters"' in munros_html or "data-status-filter-id=hill-status-filters" in munros_html
    assert 'data-year-filter-id="hill-year-filters"' in munros_html or "data-year-filter-id=hill-year-filters" in munros_html
    assert '"years":["2020","2023","2025"]' in munros_html


def test_category_maps_and_prominent_subcategories(tmp_path: Path):
    """Issue #178: both group-only and direct-post category pages render prominent subcategory tables and route maps."""
    site = create_rich_site(tmp_path)
    # Add a direct post in Walks so /categories/walks/ is rendered via term.html (like the live blog)
    direct = site / "content" / "posts" / "2026" / "06" / "15" / "direct-walk"
    direct.mkdir(parents=True)
    pts = [(56.85 + i * 0.001, -5.05, 100.0 + i * 5.0, f"2026-06-15T10:0{i}:00Z") for i in range(6)]
    (direct / "route.gpx").write_text(make_gpx([pts], name="Direct Walk"), encoding="utf-8")
    (direct / "index.md").write_text(
        """---
title: "Direct Walk"
slug: "direct-walk"
subtitle: "Direct post in Walks"
date: 2026-06-15T10:00:00Z
categories: ["Walks"]
distance_mi: 2.0
ascent_m: 30
---
A walk categorised directly under Walks.
""",
        encoding="utf-8",
    )

    assert run_prebuild(site).returncode == 0
    out = tmp_path / "public"
    assert run_hugo(site, out).returncode == 0

    # Generated category GeoJSONs exist and contain features
    for slug in ("walks", "hill-walks", "munros"):
        gj_path = out / "generated" / "categories" / f"{slug}.geojson"
        assert gj_path.is_file(), f"Missing generated category map: {gj_path}"
        gj = json.loads(gj_path.read_text(encoding="utf-8"))
        assert gj["type"] == "FeatureCollection" and len(gj["features"]) >= 1

    # Chained walk (example-coast-path) uses walks/<slug>.geojson, not duplicated under categories/
    assert (out / "generated" / "walks" / "example-coast-path.geojson").is_file()
    assert not (out / "generated" / "categories" / "example-coast-path.geojson").exists()

    # Non-walk category without tracks (General) should not emit a category map
    assert not (out / "generated" / "categories" / "general.geojson").exists()

    # /categories/walks/ (term.html with direct posts + children) shows Sub-categories table and category map
    walks_html = (out / "categories" / "walks" / "index.html").read_text(encoding="utf-8")
    assert "<h2>Sub-categories</h2>" in walks_html
    assert "data-table" in walks_html
    assert "Example Coast Path" in walks_html and "Hill Walks" in walks_html
    assert "generated/categories/walks.geojson" in walks_html

    # /categories/hill-walks/ (group.html) shows Sub-categories table and category map
    hill_walks_html = (out / "categories" / "hill-walks" / "index.html").read_text(encoding="utf-8")
    assert "<h2>Sub-categories</h2>" in hill_walks_html
    assert "data-table" in hill_walks_html
    assert "Munros" in hill_walks_html
    assert "generated/categories/hill-walks.geojson" in hill_walks_html


def test_near_miss_hills_in_route_json(tmp_path: Path):
    """Issue #176: hills within near-miss distance of the track are emitted in per-post route JSON."""
    site = create_rich_site(tmp_path)
    assert run_prebuild(site).returncode == 0

    rj_path = site / "static" / "generated" / "routes" / "2025-05-01-harbour-to-summit.json"
    rj = json.loads(rj_path.read_text(encoding="utf-8"))
    props = rj["properties"]
    # Ben Example (1001) is a hit; Meall Near (1002) is a near miss (~74m from track)
    assert [h["id"] for h in props.get("hills") or []] == [1001]
    near_misses = props.get("near_miss_hills") or []
    assert [h["id"] for h in near_misses] == [1002]
    nm = near_misses[0]
    assert nm["name"] == "Meall Near"
    assert nm["dist_m"] > 25.0 and nm["dist_m"] <= 100.0
    assert "hill-bagging.co.uk" in nm["url"]

    # Second run (cache hit) preserves near_miss_hills identically
    assert run_prebuild(site).returncode == 0
    rj2 = json.loads(rj_path.read_text(encoding="utf-8"))
    assert [h["id"] for h in rj2["properties"].get("near_miss_hills") or []] == [1002]


def test_track_styles_filename_frontmatter_and_overview(tmp_path: Path):
    """Issue #174: track_styles.yaml, filename convention, front-matter overrides, and overview exclusion."""
    site = create_rich_site(tmp_path)
    (site / "data" / "track_styles.yaml").write_text(
        """default: walk
styles:
  cycle:
    label: "Bike leg"
    pattern: cycle
    colour: category
    overview: true
  approach:
    label: "Approach"
    pattern: dashed
    colour: "#8a8680"
    overview: false
  return:
    label: "Return"
    pattern: dashed
    color: "#8a8680"
    overview: false
""",
        encoding="utf-8",
    )
    pdir = site / "content" / "posts" / "2026" / "07" / "05" / "bike-and-hike"
    pdir.mkdir(parents=True)
    seg_app = [(56.9000 + i * 0.0005, -5.1000, 50.0, f"2026-07-05T08:0{i}:00Z") for i in range(4)]
    seg_cyc = [(56.9020 + i * 0.0010, -5.1000, 60.0, f"2026-07-05T08:1{i}:00Z") for i in range(4)]
    seg_wlk = [(56.9060 + i * 0.0008, -5.1000, 120.0 + i * 20.0, f"2026-07-05T09:0{i}:00Z") for i in range(4)]
    seg_ret = [(56.9090 - i * 0.0008, -5.1020, 80.0, f"2026-07-05T11:0{i}:00Z") for i in range(4)]
    (pdir / "01-car-approach.gpx").write_text(make_gpx([seg_app], name="Approach"), encoding="utf-8")
    (pdir / "02-glen-cycle.gpx").write_text(make_gpx([seg_cyc], name="Cycle"), encoding="utf-8")
    (pdir / "03-main.gpx").write_text(make_gpx([seg_wlk], name="Main"), encoding="utf-8")
    (pdir / "04-back.gpx").write_text(make_gpx([seg_ret], name="Back"), encoding="utf-8")
    (pdir / "index.md").write_text(
        """---
title: "Bike and Hike"
slug: "bike-and-hike"
subtitle: "Styled multi-leg day"
date: 2026-07-05T08:00:00Z
start: "Glen Start"
end: "Summit End"
categories: ["Example Coast Path"]
tracks:
  - file: 04-back.gpx
    style: return
    label: "Return to car"
---
Multi-style GPX test.
""",
        encoding="utf-8",
    )

    res = run_prebuild(site, "--staging")
    assert res.returncode == 0, res.stderr

    # Per-post route JSON has walk geometry + styled_tracks for approach, cycle, return + legend
    rj_path = site / "static" / "generated" / "routes" / "2026-07-05-bike-and-hike.json"
    rj = json.loads(rj_path.read_text(encoding="utf-8"))
    assert rj["geometry"] is not None
    styled = {st["style"]: st for st in rj["properties"].get("styled_tracks") or []}
    assert set(styled.keys()) == {"approach", "cycle", "return"}
    assert styled["cycle"]["pattern"] == "cycle"
    assert styled["cycle"]["label"] == "Bike leg"
    assert styled["cycle"]["colour"] == "#7b2cbf"  # inherited from Example Coast Path category
    assert styled["return"]["colour"] == "#8a8680"  # US `color` fallback accepted
    assert styled["return"]["label"] == "Return to car"
    assert len(rj["properties"].get("track_legend") or []) == 4
    elev_styles = rj["properties"].get("elevation_segment_styles") or []
    elev_segs = rj["properties"].get("elevation_segments") or []
    assert len(elev_styles) == 4
    assert len(elev_segs) == 4
    assert [s["style"] for s in elev_styles] == ["approach", "cycle", "walk", "return"]
    assert [s["is_default"] for s in elev_styles] == [False, False, True, False]
    assert elev_styles[1]["pattern"] == "cycle"
    assert elev_styles[1]["colour"] == "#7b2cbf"

    # Downloadable GPX emits <wpt> transition waypoints and separate named/typed <trk> elements per leg
    import xml.etree.ElementTree as ET
    gpx_path = site / "static" / "generated" / "routes" / "2026-07-05-bike-and-hike.gpx"
    gpx_root = ET.fromstring(gpx_path.read_text(encoding="utf-8"))
    ns = {"gpx": "http://www.topografix.com/GPX/1/1"}
    child_tags = [c.tag.rsplit("}", 1)[-1] for c in list(gpx_root)]
    assert child_tags == ["wpt", "wpt", "wpt", "trk", "trk", "trk", "trk"]
    wpts = gpx_root.findall("gpx:wpt", ns)
    assert [w.findtext("gpx:name", default="", namespaces=ns) for w in wpts] == [
        "Approach \u2192 Bike leg",
        "Bike leg \u2192 Walk",
        "Walk \u2192 Return to car",
    ]
    assert all(w.findtext("gpx:type", default="", namespaces=ns) == "Transition" for w in wpts)
    trks = gpx_root.findall("gpx:trk", ns)
    assert [t.findtext("gpx:type", default="", namespaces=ns) for t in trks] == [
        "hiking",
        "cycling",
        "hiking",
        "hiking",
    ]
    assert [t.findtext("gpx:name", default="", namespaces=ns) for t in trks] == [
        "Bike and Hike \u2014 Approach",
        "Bike and Hike \u2014 Bike leg",
        "Bike and Hike \u2014 Walk",
        "Bike and Hike \u2014 Return to car",
    ]

    # Overview maps (all_routes.geojson & walks/example-coast-path.geojson) exclude approach & return, include cycle
    for gj_path in (
        site / "static" / "generated" / "all_routes.geojson",
        site / "static" / "generated" / "walks" / "example-coast-path.geojson",
    ):
        gj = json.loads(gj_path.read_text(encoding="utf-8"))
        bike_feats = [f for f in gj["features"] if f["properties"].get("url") == "/2026/07/05/bike-and-hike/"]
        styles_in_overview = {f["properties"].get("style", "walk") for f in bike_feats}
        assert "approach" not in styles_in_overview
        assert "return" not in styles_in_overview
        assert "cycle" in styles_in_overview
        assert "walk" in styles_in_overview

    # Site Lint accepts front-matter `tracks:` cleanly without unknown-frontmatter-key
    maint = json.loads((site / "data" / "generated" / "maintenance.json").read_text(encoding="utf-8"))
    for lp in maint.get("lint_posts") or []:
        if "bike-and-hike" in lp.get("file", ""):
            for h in lp.get("hunks") or []:
                for d in h.get("diags") or []:
                    assert d["rule"] != "unknown-frontmatter-key"

    # Cached second run preserves styled_tracks, elevation_segment_styles, and overview filtering identically
    assert run_prebuild(site).returncode == 0
    rj2 = json.loads(rj_path.read_text(encoding="utf-8"))
    assert {st["style"] for st in rj2["properties"].get("styled_tracks") or []} == {"approach", "cycle", "return"}
    assert [s["style"] for s in rj2["properties"].get("elevation_segment_styles") or []] == [
        "approach",
        "cycle",
        "walk",
        "return",
    ]


def test_custom_search_page_and_metadata(built_sites):
    """Issue #175: /search/ uses custom Pagefind JS API UI (no stock pagefind-ui.css) and posts emit date/subtitle meta."""
    live_out: Path = built_sites["live_out"]
    search_html = (live_out / "search" / "index.html").read_text(encoding="utf-8")
    assert "pagefind-ui.css" not in search_html
    assert "pagefind-ui.js" not in search_html
    assert "site-search-ui" in search_html
    assert "search.min." in search_html
    assert list((live_out / "js").glob("search.min.*.js"))

    post_html = (live_out / "2025" / "05" / "01" / "harbour-to-summit" / "index.html").read_text(encoding="utf-8")
    assert 'data-pagefind-meta="date"' in post_html or "data-pagefind-meta=date" in post_html
    assert 'data-pagefind-meta="subtitle"' in post_html or "data-pagefind-meta=subtitle" in post_html


def test_composable_track_styles_and_aliases(tmp_path: Path):
    """Issue #174: filenames scan all tokens + aliases (bike, retreat) and compose styles order-independently."""
    from walks_lib.track_styles import detect_styles_from_filename, load_track_styles, resolve_style_spec

    site = create_rich_site(tmp_path)
    theme_root = Path(__file__).resolve().parent.parent
    styles = load_track_styles(site, theme_root)

    # Filename token scanning + aliases
    assert detect_styles_from_filename("my-file-approach-bike.gpx", styles) == ["approach", "cycle"]
    assert detect_styles_from_filename("my-trip-retreat-cycle.gpx", styles) == ["approach", "cycle"]
    assert detect_styles_from_filename("my-trip-bike-approach.gpx", styles) == ["cycle", "approach"]
    assert detect_styles_from_filename("my-trip.gpx", styles) == []

    # Composed style (sum of approach + cycle) is order-independent:
    # muted colour + low opacity + overview=False from approach, bicycle pattern from cycle
    ab = resolve_style_spec(["approach", "bike"], styles, "#7b2cbf")
    ba = resolve_style_spec(["bike", "approach"], styles, "#7b2cbf")
    rc = resolve_style_spec("retreat cycle", styles, "#7b2cbf")
    for spec in (ab, ba, rc):
        assert spec["style"] == "approach+cycle"
        assert spec["pattern"] == "cycle"
        assert spec["colour"] == "#8a8680"
        assert spec["opacity"] == 0.65
        assert spec["overview"] is False

    # End-to-end prebuild with my-trip-approach-bike.gpx, my-trip.gpx, my-trip-retreat-cycle.gpx
    pdir = site / "content" / "posts" / "2026" / "07" / "10" / "composed-trip"
    pdir.mkdir(parents=True)
    seg1 = [(56.9200 + i * 0.0005, -5.1200, 50.0, f"2026-07-10T08:0{i}:00Z") for i in range(4)]
    seg2 = [(56.9230 + i * 0.0008, -5.1200, 140.0 + i * 15.0, f"2026-07-10T09:0{i}:00Z") for i in range(4)]
    seg3 = [(56.9260 - i * 0.0005, -5.1220, 60.0, f"2026-07-10T11:0{i}:00Z") for i in range(4)]
    (pdir / "my-trip-approach-bike.gpx").write_text(make_gpx([seg1], name="In"), encoding="utf-8")
    (pdir / "my-trip.gpx").write_text(make_gpx([seg2], name="Walk"), encoding="utf-8")
    (pdir / "my-trip-retreat-cycle.gpx").write_text(make_gpx([seg3], name="Out"), encoding="utf-8")
    (pdir / "index.md").write_text(
        """---
title: "Composed Trip"
slug: "composed-trip"
subtitle: "Approach and retreat by bike"
date: 2026-07-10T08:00:00Z
categories: ["Walks"]
---
Bike in, walk, bike out.
""",
        encoding="utf-8",
    )

    assert run_prebuild(site).returncode == 0
    rj = json.loads((site / "static" / "generated" / "routes" / "2026-07-10-composed-trip.json").read_text(encoding="utf-8"))
    assert rj["geometry"] is not None  # main walk leg
    styled = rj["properties"].get("styled_tracks") or []
    assert len(styled) == 1
    assert styled[0]["style"] == "approach+cycle"
    assert styled[0]["pattern"] == "cycle"
    assert styled[0]["colour"] == "#8a8680"
    assert styled[0]["opacity"] == 0.65
    assert styled[0]["overview"] is False
    assert len(styled[0]["coords"]) == 2  # both approach-bike and retreat-cycle grouped cleanly

    # Overview map excludes both approach-bike and retreat-cycle, keeping only the main walk leg
    all_gj = json.loads((site / "static" / "generated" / "all_routes.geojson").read_text(encoding="utf-8"))
    trip_feats = [f for f in all_gj["features"] if f["properties"].get("url") == "/2026/07/10/composed-trip/"]
    assert len(trip_feats) == 1
    assert trip_feats[0]["properties"].get("style") is None

    # Configurable top-level `default:` key (resolving via alias `bike` -> `cycle`)
    from walks_lib.track_styles import load_track_styles_config
    (site / "data" / "track_styles.yaml").write_text("default: bike\nstyles: {}\n", encoding="utf-8")
    styles2, def_key = load_track_styles_config(site, theme_root)
    assert def_key == "cycle"
    assert detect_styles_from_filename("plain-ride-cycle.gpx", styles2, default_style=def_key) == []
    assert detect_styles_from_filename("plain-ride-walk.gpx", styles2, default_style=def_key) == ["walk"]


def test_branching_trail_navigation_and_badges(tmp_path: Path):
    """Issue #185: T-junctions, parallel alternatives, inline branch badges, and walk_nav overrides."""
    site = create_rich_site(tmp_path)
    # Add a dedicated chained trail "Branching Way" to taxonomy_tree.yaml
    tt_path = site / "data" / "taxonomy_tree.yaml"
    tt_path.write_text(
        tt_path.read_text(encoding="utf-8")
        + "\n  - name: Branching Way\n    chained: true\n",
        encoding="utf-8",
    )

    def _add_stage(date_str: str, slug: str, title: str, extra_fm: str = "", dist: float = 5.0):
        y, m, d = date_str.split("-")
        pdir = site / "content" / "posts" / y / m / d / slug
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "index.md").write_text(
            f"""---
title: "{title}"
slug: "{slug}"
subtitle: "Walk stage"
date: {date_str}T10:00:00Z
categories: ["Branching Way"]
distance_mi: {dist}
ascent_m: 100
duration: 2h
{extra_fm}---
Stage writeup.
""",
            encoding="utf-8",
        )

    # T-junction at Hub:
    # - South -> Hub (Peddars-style southern arm)
    # - West -> Hub (head-to-head arm meeting at Hub!)
    # - Hub -> East (eastward arm)
    _add_stage("2025-08-01", "south-to-hub", "South → Hub", 'branch: "South Arm"\n', dist=6.0)
    _add_stage("2025-08-02", "west-to-hub", "West → Hub", 'branch: "West Arm"\n', dist=4.0)
    _add_stage("2025-08-03", "hub-to-east", "Hub → East", dist=5.0)

    # Parallel alternatives: two stages East -> Coast, followed by Coast -> End
    _add_stage("2025-08-04", "east-to-coast-inland", "East → Coast", 'branch: "Inland"\n', dist=7.0)
    _add_stage("2025-08-05", "east-to-coast-cliff", "East → Coast", 'branch: "Cliff"\n', dist=8.0)
    _add_stage("2025-08-06", "coast-to-end", "Coast → End", dist=5.0)

    # Override test: Coast -> End pins next to South -> Hub (custom escape hatch)
    _add_stage(
        "2025-08-07",
        "override-stage",
        "End → Finish",
        'walk_nav:\n  branching-way:\n    next: []\n',
        dist=3.0,
    )

    res = run_prebuild(site, "--staging")
    assert res.returncode == 0, res.stderr

    walks_json = json.loads((site / "data" / "generated" / "walks.json").read_text(encoding="utf-8"))
    post_nav = walks_json["post_nav"]

    # 1. Total distance reflects ALL walked stages (6+4+5+7+8+5+3 = 38.0 mi)
    bw = walks_json["walks"]["branching-way"]
    assert bw["totals"]["distance_mi"] == 38.0

    # 2. T-junction at Hub:
    # - South -> Hub connects to BOTH East (directed) and West (head-to-head T-arm)
    south_next = post_nav["/2025/08/01/south-to-hub/"]["branching-way"]["next_links"]
    assert {l["url"] for l in south_next} == {"/2025/08/03/hub-to-east/", "/2025/08/02/west-to-hub/"}
    # - Hub -> East has BOTH South and West as prev_links
    hub_prev = post_nav["/2025/08/03/hub-to-east/"]["branching-way"]["prev_links"]
    assert {l["url"] for l in hub_prev} == {"/2025/08/01/south-to-hub/", "/2025/08/02/west-to-hub/"}

    # 3. Parallel alternatives East -> Coast:
    # - Neither links to its parallel twin as next
    inland_next = post_nav["/2025/08/04/east-to-coast-inland/"]["branching-way"]["next_links"]
    assert [l["url"] for l in inland_next] == ["/2025/08/06/coast-to-end/"]
    cliff_next = post_nav["/2025/08/05/east-to-coast-cliff/"]["branching-way"]["next_links"]
    assert [l["url"] for l in cliff_next] == ["/2025/08/06/coast-to-end/"]
    # - Downstream Coast -> End shows BOTH incoming alternatives, disambiguated by branch label
    coast_prev = post_nav["/2025/08/06/coast-to-end/"]["branching-way"]["prev_links"]
    assert len(coast_prev) == 2
    assert {l["place"] for l in coast_prev} == {"East (Inland)", "East (Cliff)"}

    # 4. walk_nav override suppresses next cleanly
    assert post_nav["/2025/08/07/override-stage/"]["branching-way"]["next_links"] == []

    # 5. No unknown-front-matter-key lint warnings for branch / walk_nav
    maint = json.loads((site / "data" / "generated" / "maintenance.json").read_text(encoding="utf-8"))
    bad_keys = [
        item
        for p in maint.get("lint_posts", [])
        for item in p.get("issues", [])
        if item.get("rule") == "unknown-front-matter-key"
    ]
    assert bad_keys == [], f"Unexpected unknown-front-matter-key warnings: {bad_keys}"

    # 6. Hugo build renders stacked walk-nav links and inline .stage-branch-badge
    out = tmp_path / "public"
    assert run_hugo(site, out).returncode == 0
    coast_html = (out / "2025" / "08" / "06" / "coast-to-end" / "index.html").read_text(encoding="utf-8")
    assert "East (Inland)" in coast_html and "East (Cliff)" in coast_html
    assert "walk-nav-link" in coast_html

    cat_html = (out / "categories" / "branching-way" / "index.html").read_text(encoding="utf-8")
    assert 'class="stage-branch-badge"' in cat_html or "class=stage-branch-badge" in cat_html
    assert ">Inland<" in cat_html and ">Cliff<" in cat_html and ">South Arm<" in cat_html


def test_multiday_post_hill_dates_and_day_styling(tmp_path: Path):
    """Issue #189 / blog-content#44: multi-day posts record per-hill ascent dates and distinguish days on map/elevation/GPX."""
    import xml.etree.ElementTree as ET

    site = create_rich_site(tmp_path)
    # Add 3 distinct hills far from the exclusion zone (56.8000, -5.1000)
    dobih_path = site / "data" / "dobih" / "hillcsv.csv"
    dobih_path.write_text(
        dobih_path.read_text(encoding="utf-8")
        + '2001,An Caisteal Test,995.0,3264,NN378193,56.335000,-4.620000,"M,Ma",S,Crianlarich\n'
        + '2002,Beinn Tulaichean Test,946.0,3104,NN416196,56.338000,-4.618000,"M,Ma",S,Crianlarich\n'
        + '2003,Cruach Ardrain Test,1046.0,3432,NN409212,56.341000,-4.616000,"M,Ma",S,Crianlarich\n'
        + '2004,Manual Override Hill,910.0,2986,NN420220,56.360000,-4.550000,"M,Ma",S,Crianlarich\n',
        encoding="utf-8",
    )

    pdir = site / "content" / "posts" / "2023" / "06" / "04" / "wild-camp-test"
    pdir.mkdir(parents=True)
    day1 = [
        (56.3340, -4.6210, 820.0, "2023-06-02T17:30:00Z"),
        (56.3350, -4.6200, 995.0, "2023-06-02T19:30:00Z"),  # An Caisteal Test on 2023-06-02
        (56.3360, -4.6195, 900.0, "2023-06-02T20:15:00Z"),
    ]
    day2 = [
        (56.3365, -4.6190, 900.0, "2023-06-03T07:00:00Z"),
        (56.3380, -4.6180, 946.0, "2023-06-03T12:00:00Z"),  # Beinn Tulaichean Test on 2023-06-03
        (56.3395, -4.6170, 880.0, "2023-06-03T17:00:00Z"),
    ]
    day3 = [
        (56.3400, -4.6165, 880.0, "2023-06-04T06:45:00Z"),
        (56.3410, -4.6160, 1046.0, "2023-06-04T08:30:00Z"),  # Cruach Ardrain Test on 2023-06-04
        (56.3420, -4.6150, 750.0, "2023-06-04T10:45:00Z"),
    ]
    (pdir / "2023-06-02.gpx").write_text(make_gpx([day1], name="Day 1"), encoding="utf-8")
    (pdir / "2023-06-03.gpx").write_text(make_gpx([day2], name="Day 2"), encoding="utf-8")
    (pdir / "2023-06-04.gpx").write_text(make_gpx([day3], name="Day 3"), encoding="utf-8")
    (pdir / "index.md").write_text(
        """---
title: "Wild Camp Test"
slug: "wild-camp-test"
subtitle: "Three days in the hills"
date: 2023-06-04T18:00:00Z
categories: ["Walks"]
hills: [2004]
hill_dates:
  2004: "2023-06-03"
---
Three days out camping.
""",
        encoding="utf-8",
    )

    res = run_prebuild(site, "--staging")
    assert res.returncode == 0, res.stderr

    # 1. Per-hill ascent dates recorded on their actual climb day in hills.json and hill-bagging.csv
    detail = json.loads((site / "data" / "generated" / "hills.json").read_text(encoding="utf-8"))["bagged"]
    assert detail["an-caisteal-test-2001"]["ascents"][0]["date"] == "2023-06-02"
    assert detail["beinn-tulaichean-test-2002"]["ascents"][0]["date"] == "2023-06-03"
    assert detail["cruach-ardrain-test-2003"]["ascents"][0]["date"] == "2023-06-04"
    assert detail["manual-override-hill-2004"]["ascents"][0]["date"] == "2023-06-03"

    csv_lines = (site / "static" / "maintenance" / "exports" / "hill-bagging.csv").read_text(encoding="utf-8").splitlines()
    assert "2001,2023-06-02,Wild Camp Test" in csv_lines
    assert "2002,2023-06-03,Wild Camp Test" in csv_lines
    assert "2003,2023-06-04,Wild Camp Test" in csv_lines
    assert "2004,2023-06-03,Wild Camp Test" in csv_lines

    # 2. Per-post route JSON distinguishes the 3 days with distinct colours, legend, and elevation styles
    rj_path = site / "static" / "generated" / "routes" / "2023-06-04-wild-camp-test.json"
    rj = json.loads(rj_path.read_text(encoding="utf-8"))
    assert rj["geometry"] is not None  # Day 1 in category colour
    styled = rj["properties"].get("styled_tracks") or []
    assert [st["style"] for st in styled] == ["day-2", "day-3"]
    assert [st["label"] for st in styled] == ["Day 2 (3 Jun)", "Day 3 (4 Jun)"]
    day1_col = rj["properties"]["color"].lower()
    assert styled[0]["colour"].lower() != day1_col
    assert styled[1]["colour"].lower() != day1_col
    assert styled[0]["colour"].lower() != styled[1]["colour"].lower()

    legend = rj["properties"].get("track_legend") or []
    assert [it["label"] for it in legend] == ["Day 1 (2 Jun)", "Day 2 (3 Jun)", "Day 3 (4 Jun)"]
    elev_styles = rj["properties"].get("elevation_segment_styles") or []
    assert [s["style"] for s in elev_styles] == ["day-1", "day-2", "day-3"]
    assert [s["is_default"] for s in elev_styles] == [True, False, False]

    # 3. Overview map keeps all 3 days in the post's category colour
    all_gj = json.loads((site / "static" / "generated" / "all_routes.geojson").read_text(encoding="utf-8"))
    camp_feats = [f for f in all_gj["features"] if f["properties"].get("url") == "/2023/06/04/wild-camp-test/"]
    assert len(camp_feats) == 3
    assert all(f["properties"]["color"].lower() == day1_col for f in camp_feats)

    # 4. Downloadable GPX has 2 overnight transition <wpt>s and 3 named <trk>s
    gpx_root = ET.fromstring((site / "static" / "generated" / "routes" / "2023-06-04-wild-camp-test.gpx").read_text(encoding="utf-8"))
    ns = {"gpx": "http://www.topografix.com/GPX/1/1"}
    wpts = gpx_root.findall("gpx:wpt", ns)
    assert [w.findtext("gpx:name", default="", namespaces=ns) for w in wpts] == [
        "Day 1 (2 Jun) \u2192 Day 2 (3 Jun)",
        "Day 2 (3 Jun) \u2192 Day 3 (4 Jun)",
    ]
    trks = gpx_root.findall("gpx:trk", ns)
    assert [t.findtext("gpx:name", default="", namespaces=ns) for t in trks] == [
        "Wild Camp Test \u2014 Day 1 (2 Jun)",
        "Wild Camp Test \u2014 Day 2 (3 Jun)",
        "Wild Camp Test \u2014 Day 3 (4 Jun)",
    ]

    # 5. Cached second run preserves hill_dates and multi-day styling identically
    assert run_prebuild(site).returncode == 0
    detail2 = json.loads((site / "data" / "generated" / "hills.json").read_text(encoding="utf-8"))["bagged"]
    assert detail2["an-caisteal-test-2001"]["ascents"][0]["date"] == "2023-06-02"
    assert detail2["beinn-tulaichean-test-2002"]["ascents"][0]["date"] == "2023-06-03"
    assert detail2["cruach-ardrain-test-2003"]["ascents"][0]["date"] == "2023-06-04"
    rj2 = json.loads(rj_path.read_text(encoding="utf-8"))
    assert [s["style"] for s in rj2["properties"].get("elevation_segment_styles") or []] == ["day-1", "day-2", "day-3"]


def test_reconstructed_ghost_track_style(tmp_path: Path):
    """Issue #192: composable reconstructed (approx/ghost) track style across walk, cycle, ferry, approach, overview, and GPX."""
    import xml.etree.ElementTree as ET
    from walks_lib.track_styles import detect_styles_from_filename, load_track_styles_config, resolve_style_spec

    site = create_rich_site(tmp_path)
    theme_root = Path(__file__).resolve().parent.parent
    styles, def_style = load_track_styles_config(site, theme_root)
    assert "reconstructed" in styles
    assert styles["reconstructed"]["ghost"] is True

    # Filename alias detection and composition
    assert detect_styles_from_filename("1999-05-01-approx.gpx", styles, default_style=def_style) == ["reconstructed"]
    assert detect_styles_from_filename("1999-05-01-ghost.gpx", styles, default_style=def_style) == ["reconstructed"]
    assert detect_styles_from_filename("1999-05-01-approx-bike.gpx", styles, default_style=def_style) == [
        "reconstructed",
        "cycle",
    ]
    assert detect_styles_from_filename("1999-05-01-approx-ferry.gpx", styles, default_style=def_style) == [
        "reconstructed",
        "ferry",
    ]
    assert detect_styles_from_filename("1999-05-01-approx-approach-bike.gpx", styles, default_style=def_style) == [
        "reconstructed",
        "approach",
        "cycle",
    ]

    # Resolved composed specs preserve pattern, colour, overview, and ghost flag
    sp_walk = resolve_style_spec(["reconstructed"], styles, "#2b6cb0")
    assert sp_walk["style"] == "reconstructed"
    assert sp_walk["pattern"] == "chevrons"
    assert sp_walk["colour"] == "#2b6cb0"
    assert sp_walk["ghost"] is True
    assert sp_walk["overview"] is True

    sp_bike = resolve_style_spec(["approx", "bike"], styles, "#2b6cb0")
    assert sp_bike["style"] == "cycle+reconstructed"
    assert sp_bike["pattern"] == "cycle"
    assert sp_bike["colour"] == "#2b6cb0"
    assert sp_bike["ghost"] is True
    assert sp_bike["overview"] is True

    sp_ferry = resolve_style_spec(["approx", "ferry"], styles, "#2b6cb0")
    assert sp_ferry["style"] == "ferry+reconstructed"
    assert sp_ferry["pattern"] == "ferry"
    assert sp_ferry["ghost"] is True
    assert sp_ferry["overview"] is True

    sp_app_bike = resolve_style_spec(["approx", "approach", "bike"], styles, "#2b6cb0")
    assert sp_app_bike["style"] == "approach+cycle+reconstructed"
    assert sp_app_bike["pattern"] == "cycle"
    assert sp_app_bike["ghost"] is True
    assert sp_app_bike["overview"] is False

    # End-to-end prebuild with reconstructed walk + reconstructed bike + reconstructed approach bike
    pdir = site / "content" / "posts" / "1999" / "05" / "01" / "historic-walk"
    pdir.mkdir(parents=True)
    seg_walk = [(56.9200 + i * 0.0005, -5.1200, 120.0 + i * 20.0, f"1999-05-01T09:0{i}:00Z") for i in range(4)]
    seg_bike = [(56.9225 + i * 0.0005, -5.1200, 180.0 - i * 10.0, f"1999-05-01T10:0{i}:00Z") for i in range(4)]
    seg_app = [(56.9180 + i * 0.0004, -5.1200, 90.0, f"1999-05-01T08:0{i}:00Z") for i in range(4)]
    (pdir / "1999-05-01-approx.gpx").write_text(make_gpx([seg_walk], name="Walk"), encoding="utf-8")
    (pdir / "1999-05-01-approx-bike.gpx").write_text(make_gpx([seg_bike], name="Bike"), encoding="utf-8")
    (pdir / "1999-05-01-approx-approach-bike.gpx").write_text(make_gpx([seg_app], name="Approach"), encoding="utf-8")
    (pdir / "index.md").write_text(
        """---
title: "Historic Walk"
slug: "historic-walk"
subtitle: "Reconstructed from memory"
date: 1999-05-01T09:00:00Z
categories: ["Walks"]
---
A pre-2001 walk with reconstructed GPX tracks.
""",
        encoding="utf-8",
    )

    res = run_prebuild(site)
    assert res.returncode == 0, res.stderr

    rj = json.loads((site / "static" / "generated" / "routes" / "1999-05-01-historic-walk.json").read_text(encoding="utf-8"))
    # Reconstructed tracks are emitted in styled_tracks (not plain default walk geometry)
    assert rj["geometry"] is None
    styled = rj["properties"].get("styled_tracks") or []
    by_style = {st["style"]: st for st in styled}
    assert set(by_style.keys()) == {"reconstructed", "cycle+reconstructed", "approach+cycle+reconstructed"}
    assert by_style["reconstructed"]["pattern"] == "chevrons"
    assert by_style["reconstructed"]["ghost"] is True
    assert by_style["cycle+reconstructed"]["pattern"] == "cycle"
    assert by_style["cycle+reconstructed"]["ghost"] is True
    assert by_style["approach+cycle+reconstructed"]["overview"] is False
    assert by_style["approach+cycle+reconstructed"]["ghost"] is True

    # Legend and elevation metadata carry ghost: True
    legend = rj["properties"].get("track_legend") or []
    assert len(legend) == 3
    assert all(item.get("ghost") is True for item in legend)
    elev_styles = rj["properties"].get("elevation_segment_styles") or []
    assert len(elev_styles) == 3
    assert all(es.get("ghost") is True for es in elev_styles)

    # Overview GeoJSON includes reconstructed walk & bike (excluding approach) and propagates ghost: True
    all_gj = json.loads((site / "static" / "generated" / "all_routes.geojson").read_text(encoding="utf-8"))
    hist_feats = [f for f in all_gj["features"] if f["properties"].get("url") == "/1999/05/01/historic-walk/"]
    assert len(hist_feats) == 2
    assert {f["properties"].get("style") for f in hist_feats} == {"reconstructed", "cycle+reconstructed"}
    assert all(f["properties"].get("ghost") is True for f in hist_feats)

    # Downloadable GPX names include "Reconstructed route"
    gpx_root = ET.fromstring((site / "static" / "generated" / "routes" / "1999-05-01-historic-walk.gpx").read_text(encoding="utf-8"))
    ns = {"gpx": "http://www.topografix.com/GPX/1/1"}
    trk_names = [t.findtext("gpx:name", default="", namespaces=ns) for t in gpx_root.findall("gpx:trk", ns)]
    assert any("Reconstructed route" in n for n in trk_names), f"Unexpected track names: {trk_names}"


def test_prebuild_verbosity_levels(tmp_path: Path):
    """Issue #194: progressive verbosity levels (-v/-vv/-vvv and --verbosity N) log files and cache decisions."""
    site = create_rich_site(tmp_path)

    # Level 0 (default): quiet
    r0 = run_prebuild(site)
    assert r0.returncode == 0, r0.stderr
    assert "WRITE" not in r0.stdout and "CACHED" not in r0.stdout and "REBUILD" not in r0.stdout

    # Level 1 (-v): phase progress without per-file WRITE/CACHED lines
    r1 = run_prebuild(site, "-v")
    assert r1.returncode == 0, r1.stderr
    assert "Starting prebuild" in r1.stdout and "verbosity=1" in r1.stdout
    assert "WRITE" not in r1.stdout and "CACHED" not in r1.stdout

    # Level 2 (--verbosity 2): per-file WRITE/UNCHANGED and route CACHED decisions
    r2 = run_prebuild(site, "--verbosity", "2")
    assert r2.returncode == 0, r2.stderr
    assert "CACHED    route " in r2.stdout
    assert "UNCHANGED static/generated/routes/" in r2.stdout
    assert "WRITE     data/generated/walks.json" in r2.stdout
    assert "mtime " not in r2.stdout

    # Level 3 (-vvv): content hashes, dependencies, and per-post filenames
    r3 = run_prebuild(site, "-vvv")
    assert r3.returncode == 0, r3.stderr
    assert "dep " in r3.stdout and "sha1=" in r3.stdout
    assert "post      content/posts/" in r3.stdout
    assert "sig   " in r3.stdout

    # Forced rebuild at -vv logs REBUILD reason
    r_reb = run_prebuild(site, "-vv", "--rebuild-routes")
    assert r_reb.returncode == 0, r_reb.stderr
    assert "REBUILD   route " in r_reb.stdout and "(--rebuild-routes)" in r_reb.stdout


def test_ghost_start_end_markers_for_approach_and_retreat(tmp_path: Path):
    """Issue #200: solid S/E sit on main walk leg(s); ghost S/E sit on leading/trailing auxiliary legs."""
    site = create_rich_site(tmp_path)

    # 1. Approach bike -> Main walk -> Retreat cycle (distinct ghost start and ghost end)
    p1 = site / "content" / "posts" / "2026" / "08" / "01" / "approach-walk-retreat"
    p1.mkdir(parents=True)
    seg_in = [(56.9000 + i * 0.002, -5.1000, 50.0, f"2026-08-01T08:0{i}:00Z") for i in range(4)]
    seg_walk = [(56.9100 + i * 0.002, -5.1000, 150.0, f"2026-08-01T09:0{i}:00Z") for i in range(4)]
    seg_out = [(56.9200 + i * 0.002, -5.1000, 70.0, f"2026-08-01T11:0{i}:00Z") for i in range(4)]
    (p1 / "trip-approach-bike.gpx").write_text(make_gpx([seg_in], name="Approach"), encoding="utf-8")
    (p1 / "trip.gpx").write_text(make_gpx([seg_walk], name="Walk"), encoding="utf-8")
    (p1 / "trip-retreat-cycle.gpx").write_text(make_gpx([seg_out], name="Retreat"), encoding="utf-8")
    (p1 / "index.md").write_text(
        """---
title: "Approach Walk Retreat"
slug: "approach-walk-retreat"
subtitle: "Bike in, walk, bike out"
date: 2026-08-01T08:00:00Z
categories: ["Walks"]
---
Trip with approach and retreat.
""",
        encoding="utf-8",
    )

    # 2. Same-carpark bike-in / bike-out (ghost start and ghost end collapse to ghost S/E)
    p2 = site / "content" / "posts" / "2026" / "08" / "02" / "same-carpark-approach"
    p2.mkdir(parents=True)
    seg_in2 = [(56.9500 + i * 0.002, -5.1500, 50.0, f"2026-08-02T08:0{i}:00Z") for i in range(4)]
    seg_walk2 = [(56.9600 + i * 0.002, -5.1500, 200.0, f"2026-08-02T09:0{i}:00Z") for i in range(4)]
    seg_out2 = [(56.9560 - i * 0.002, -5.1500, 50.0, f"2026-08-02T11:0{i}:00Z") for i in range(4)]
    (p2 / "loop-approach-bike.gpx").write_text(make_gpx([seg_in2], name="In"), encoding="utf-8")
    (p2 / "loop.gpx").write_text(make_gpx([seg_walk2], name="Walk"), encoding="utf-8")
    (p2 / "loop-retreat-bike.gpx").write_text(make_gpx([seg_out2], name="Out"), encoding="utf-8")
    (p2 / "index.md").write_text(
        """---
title: "Same Carpark Approach"
slug: "same-carpark-approach"
subtitle: "Return to same carpark"
date: 2026-08-02T08:00:00Z
categories: ["Walks"]
---
Circular bike approach.
""",
        encoding="utf-8",
    )

    # 3. Multi-day walk with NO approach/retreat -> solid S on Day 1 start, solid E on Day 2 end, 0 ghost markers
    p3 = site / "content" / "posts" / "2026" / "08" / "03" / "two-day-main-only"
    p3.mkdir(parents=True)
    seg_d1 = [(56.9800 + i * 0.002, -5.2000, 100.0, f"2026-08-03T09:0{i}:00Z") for i in range(4)]
    seg_d2 = [(56.9900 + i * 0.002, -5.2000, 120.0, f"2026-08-04T09:0{i}:00Z") for i in range(4)]
    (p3 / "two-day.gpx").write_text(make_gpx([seg_d1, seg_d2], name="Two Day"), encoding="utf-8")
    (p3 / "index.md").write_text(
        """---
title: "Two Day Main Only"
slug: "two-day-main-only"
subtitle: "Two days on foot"
date: 2026-08-03T09:00:00Z
categories: ["Walks"]
---
Two-day walk.
""",
        encoding="utf-8",
    )

    # 4. Mid-walk mode switch (walk -> cycle -> walk on same day) -> cycle + boot changeover markers
    p4 = site / "content" / "posts" / "2026" / "08" / "05" / "walk-cycle-walk"
    p4.mkdir(parents=True)
    seg_w1 = [(57.0100 + i * 0.002, -5.2500, 80.0, f"2026-08-05T08:0{i}:00Z") for i in range(4)]
    seg_cy = [(57.0200 + i * 0.002, -5.2500, 90.0, f"2026-08-05T09:0{i}:00Z") for i in range(4)]
    seg_w2 = [(57.0300 + i * 0.002, -5.2500, 100.0, f"2026-08-05T10:0{i}:00Z") for i in range(4)]
    (p4 / "01-walk.gpx").write_text(make_gpx([seg_w1], name="W1"), encoding="utf-8")
    (p4 / "02-bike.gpx").write_text(make_gpx([seg_cy], name="Bike"), encoding="utf-8")
    (p4 / "03-walk.gpx").write_text(make_gpx([seg_w2], name="W2"), encoding="utf-8")
    (p4 / "index.md").write_text(
        """---
title: "Walk Cycle Walk"
slug: "walk-cycle-walk"
subtitle: "Mid-route bike section"
date: 2026-08-05T08:00:00Z
categories: ["Walks"]
---
Walk then cycle then walk.
""",
        encoding="utf-8",
    )

    for run_idx in range(2):  # Run twice to verify cached rebuild preserves ghost & changeover markers
        assert run_prebuild(site).returncode == 0

        rj1 = json.loads((site / "static" / "generated" / "routes" / "2026-08-01-approach-walk-retreat.json").read_text(encoding="utf-8"))
        places1 = rj1["properties"]["places"]
        solid1 = [pl for pl in places1 if not pl.get("ghost")]
        ghost1 = [pl for pl in places1 if pl.get("ghost")]
        assert len(solid1) == 2 and len(ghost1) == 2
        s_m = next(pl for pl in solid1 if pl["role"] == "start")
        e_m = next(pl for pl in solid1 if pl["role"] == "end")
        gs_m = next(pl for pl in ghost1 if pl["role"] == "start")
        ge_m = next(pl for pl in ghost1 if pl["role"] == "end")
        assert abs(s_m["lat"] - 56.9100) < 1e-4
        assert abs(e_m["lat"] - 56.9160) < 1e-4
        assert abs(gs_m["lat"] - 56.9000) < 1e-4
        assert abs(ge_m["lat"] - 56.9260) < 1e-4
        # Solid S/E take precedence at main walk boundaries
        assert not rj1["properties"].get("leg_transitions")

        rj2 = json.loads((site / "static" / "generated" / "routes" / "2026-08-02-same-carpark-approach.json").read_text(encoding="utf-8"))
        ghost2 = [pl for pl in rj2["properties"]["places"] if pl.get("ghost")]
        assert len(ghost2) == 1 and ghost2[0]["role"] == "start_end"
        assert abs(ghost2[0]["lat"] - 56.9500) < 1e-4

        rj3 = json.loads((site / "static" / "generated" / "routes" / "2026-08-03-two-day-main-only.json").read_text(encoding="utf-8"))
        places3 = rj3["properties"]["places"]
        assert all(not pl.get("ghost") for pl in places3)
        assert abs(next(pl for pl in places3 if pl["role"] == "start")["lat"] - 56.9800) < 1e-4
        assert abs(next(pl for pl in places3 if pl["role"] == "end")["lat"] - 56.9960) < 1e-4
        # Overnight Day 1 -> Day 2 produces a tent changeover marker
        tr3 = rj3["properties"].get("leg_transitions") or []
        assert len(tr3) == 1 and tr3[0]["kind"] == "tent"
        assert abs(tr3[0]["lat"] - 56.9860) < 1e-4

        rj4 = json.loads((site / "static" / "generated" / "routes" / "2026-08-05-walk-cycle-walk.json").read_text(encoding="utf-8"))
        tr4 = rj4["properties"].get("leg_transitions") or []
        assert [t["kind"] for t in tr4] == ["cycle", "boot"]


def test_post_without_track_log_does_not_render_map(tmp_path: Path):
    """By default only posts with a track log or hills get a post-page map; show_map: true/false overrides."""
    from conftest import make_real_jpeg_with_gps

    site = create_rich_site(tmp_path)

    # 1. Trackless post with geotagged photo only (default: no map)
    p1 = site / "content" / "posts" / "2026" / "09" / "01" / "photo-only-post"
    p1.mkdir(parents=True)
    (p1 / "view.jpg").write_bytes(make_real_jpeg_with_gps(56.8198, -5.1052))
    (p1 / "index.md").write_text(
        """---
title: "Photo Only Post"
slug: "photo-only-post"
date: 2026-09-01T12:00:00Z
categories: ["Walks"]
---

![Summit view](view.jpg)
""",
        encoding="utf-8",
    )

    # 2. Trackless post with geotagged photo + show_map: true (opt-in: shows map)
    p2 = site / "content" / "posts" / "2026" / "09" / "02" / "photo-opt-in"
    p2.mkdir(parents=True)
    (p2 / "view.jpg").write_bytes(make_real_jpeg_with_gps(56.8198, -5.1052))
    (p2 / "index.md").write_text(
        """---
title: "Photo Opt In"
slug: "photo-opt-in"
date: 2026-09-02T12:00:00Z
categories: ["Walks"]
show_map: true
---

![Summit view](view.jpg)
""",
        encoding="utf-8",
    )

    # 3. Trackless post with hills (default: shows map)
    p3 = site / "content" / "posts" / "2026" / "09" / "03" / "hill-only-post"
    p3.mkdir(parents=True)
    (p3 / "index.md").write_text(
        """---
title: "Hill Only Post"
slug: "hill-only-post"
date: 2026-09-03T12:00:00Z
categories: ["Walks"]
hills: [1001]
---

Climbed Ben Example without a GPS.
""",
        encoding="utf-8",
    )

    # 4. Hill post with show_map: false (opt-out: hides map)
    p4 = site / "content" / "posts" / "2026" / "09" / "04" / "hill-opt-out"
    p4.mkdir(parents=True)
    (p4 / "index.md").write_text(
        """---
title: "Hill Opt Out"
slug: "hill-opt-out"
date: 2026-09-04T12:00:00Z
categories: ["Walks"]
hills: [1001]
show_map: false
---

Hiding the map explicitly.
""",
        encoding="utf-8",
    )

    assert run_prebuild(site, "--staging").returncode == 0
    routes = json.loads((site / "data" / "generated" / "routes.json").read_text(encoding="utf-8"))
    assert "/2026/09/01/photo-only-post/" not in routes
    assert "/2026/09/02/photo-opt-in/" in routes
    assert "/2026/09/03/hill-only-post/" in routes
    assert "/2026/09/04/hill-opt-out/" not in routes
    assert not (site / "static" / "generated" / "routes" / "2026-09-01-photo-only-post.json").exists()
    assert (site / "static" / "generated" / "routes" / "2026-09-02-photo-opt-in.json").is_file()

    # Geotagged photos still appear on the staging maintenance photo map
    all_photos = json.loads((site / "static" / "generated" / "all_photos.json").read_text(encoding="utf-8"))
    assert any(ph.get("post_url") == "/2026/09/01/photo-only-post/" for ph in all_photos["photos"])

    # show_map must be recognised by Site Lint (no unknown-frontmatter-key errors)
    maint = json.loads((site / "data" / "generated" / "maintenance.json").read_text(encoding="utf-8"))
    for lp in maint.get("lint_posts") or []:
        if "photo-opt-in" in lp.get("file", "") or "hill-opt-out" in lp.get("file", ""):
            for h in lp.get("hunks") or []:
                for d in h.get("diags") or []:
                    assert d["rule"] != "unknown-frontmatter-key"

    out = tmp_path / "public"
    assert run_hugo(site, out).returncode == 0
    assert "generated/routes/2026-09-01-photo-only-post.json" not in (out / "2026" / "09" / "01" / "photo-only-post" / "index.html").read_text(encoding="utf-8")
    assert "generated/routes/2026-09-02-photo-opt-in.json" in (out / "2026" / "09" / "02" / "photo-opt-in" / "index.html").read_text(encoding="utf-8")
    assert "generated/routes/2026-09-03-hill-only-post.json" in (out / "2026" / "09" / "03" / "hill-only-post" / "index.html").read_text(encoding="utf-8")
    assert "generated/routes/2026-09-04-hill-opt-out.json" not in (out / "2026" / "09" / "04" / "hill-opt-out" / "index.html").read_text(encoding="utf-8")


def test_prebuild_infers_photo_gps_from_track_fresh_and_cached(tmp_path: Path):
    """Untagged photos with EXIF DateTimeOriginal on a tracked post get interpolated GPS on fresh and cached builds."""
    import pytest
    PIL = pytest.importorskip("PIL.Image")

    site = create_rich_site(tmp_path)
    p = site / "content" / "posts" / "2026" / "07" / "14" / "inferred-photo-walk"
    p.mkdir(parents=True)
    # Summer track: 10:00Z to 10:04Z (~253 m apart, below INTRA_SEG_JUMP_M=500m, away from Home Zone)
    seg = [
        (56.9000, -5.2000, 100.0, "2026-07-14T10:00:00Z"),
        (56.9020, -5.2020, 120.0, "2026-07-14T10:04:00Z"),
    ]
    (p / "route.gpx").write_text(make_gpx([seg]), encoding="utf-8")

    # Untagged JPEG with naive UK BST DateTimeOriginal (11:02:00 BST = 10:02:00Z -> midpoint 56.901, -5.201)
    ex = PIL.Exif()
    ex.get_ifd(0x8769)[36867] = "2026:07:14 11:02:00"
    PIL.new("RGB", (64, 48), (80, 120, 160)).save(p / "midway.jpg", format="JPEG", exif=ex.tobytes())
    (p / "index.md").write_text(
        """---
title: "Inferred Photo Walk"
slug: "inferred-photo-walk"
date: 2026-07-14T18:00:00Z
categories: ["Walks"]
---

![Midway view](midway.jpg)
""",
        encoding="utf-8",
    )

    for _ in range(2):  # Fresh build + cached build
        assert run_prebuild(site).returncode == 0
        rj = json.loads((site / "static" / "generated" / "routes" / "2026-07-14-inferred-photo-walk.json").read_text(encoding="utf-8"))
        photos = rj["properties"].get("photos") or []
        assert len(photos) == 1
        assert photos[0]["file"] == "midway.jpg"
        assert abs(photos[0]["lat"] - 56.9010) < 1e-4
        assert abs(photos[0]["lon"] - (-5.2010)) < 1e-4


def test_lint_recognises_escaped_brackets_in_image_alt(tmp_path: Path):
    """Markdown images with escaped brackets in alt text (![\\[Caption\\]](img.jpg)) are recognised as used."""
    from walks_lib.utils import extract_md_image_captions

    site = create_rich_site(tmp_path)
    p = site / "content" / "posts" / "2026" / "08" / "01" / "escaped-alt-post"
    p.mkdir(parents=True)
    (p / "st-govans.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    body = "![\\[St Govan's Chapel\\]](st-govans.jpg)\n"
    (p / "index.md").write_text(
        """---
title: "Escaped Alt Post"
slug: "escaped-alt-post"
date: 2026-08-01T12:00:00Z
categories: ["Walks"]
---

""" + body,
        encoding="utf-8",
    )

    assert extract_md_image_captions(body) == {"st-govans.jpg": "[St Govan's Chapel]"}

    assert run_prebuild(site, "--staging").returncode == 0
    maint = json.loads((site / "data" / "generated" / "maintenance.json").read_text(encoding="utf-8"))
    unused = [
        d
        for lp in (maint.get("lint_posts") or [])
        if "escaped-alt-post" in str(lp.get("file", "")) or "escaped-alt-post" in str(lp.get("url", ""))
        for h in (lp.get("hunks") or [])
        for d in (h.get("diags") or [])
        if d.get("rule") == "unused-bundle-file"
    ]
    assert unused == []


def test_prebuild_omits_distance_discrepancies_and_runs_lint_only_on_staging(tmp_path: Path):
    """Prebuild omits the old Distance discrepancies list; Site lint summary only runs on --staging builds."""
    site = create_rich_site(tmp_path)

    live = run_prebuild(site)
    assert live.returncode == 0
    assert "Distance discrepancies (" not in live.stdout
    assert "Site lint:" not in live.stdout
    assert not (site / "data" / "generated" / "maintenance.json").exists()

    staging = run_prebuild(site, "--staging")
    assert staging.returncode == 0
    assert "Distance discrepancies (" not in staging.stdout
    assert "Site lint:" in staging.stdout
    assert (site / "data" / "generated" / "maintenance.json").is_file()


def test_iso8601_duration_rendering_and_lint(tmp_path: Path):
    """Modified ISO 8601 durations render spelled out in days/hours/minutes; legacy H:MM triggers invalid-frontmatter-type."""
    site = create_rich_site(tmp_path)
    p1 = site / "content" / "posts" / "2026" / "10" / "01" / "short-iso-walk"
    p1.mkdir(parents=True)
    (p1 / "index.md").write_text(
        """---
title: "Short ISO Walk"
slug: "short-iso-walk"
date: 2026-10-01T12:00:00Z
categories: ["Walks"]
distance_mi: 0.9
ascent_m: 10
duration: 9m 53s
---

Short walk.
""",
        encoding="utf-8",
    )

    p2 = site / "content" / "posts" / "2026" / "10" / "02" / "multiday-iso-walk"
    p2.mkdir(parents=True)
    (p2 / "index.md").write_text(
        """---
title: "Multi-day ISO Walk"
slug: "multiday-iso-walk"
date: 2026-10-02T12:00:00Z
categories: ["Walks"]
distance_mi: 30.0
ascent_m: 1200
duration: P1DT2H30M
---

Multi-day walk.
""",
        encoding="utf-8",
    )

    p3 = site / "content" / "posts" / "2026" / "10" / "03" / "legacy-hhmm-walk"
    p3.mkdir(parents=True)
    (p3 / "index.md").write_text(
        """---
title: "Legacy HHMM Walk"
slug: "legacy-hhmm-walk"
date: 2026-10-03T12:00:00Z
categories: ["Walks"]
distance_mi: 4.0
ascent_m: 100
duration: "1:30"
---

Legacy duration walk.
""",
        encoding="utf-8",
    )

    assert run_prebuild(site, "--staging").returncode == 0
    maint = json.loads((site / "data" / "generated" / "maintenance.json").read_text(encoding="utf-8"))
    legacy_diags = [
        d
        for lp in (maint.get("lint_posts") or [])
        if "legacy-hhmm-walk" in str(lp.get("file", ""))
        for h in (lp.get("hunks") or [])
        for d in (h.get("diags") or [])
        if d.get("rule") == "invalid-frontmatter-type"
    ]
    assert len(legacy_diags) == 1

    out = tmp_path / "public"
    hres = run_hugo(site, out)
    assert hres.returncode == 0, hres.stderr
    html1 = (out / "2026" / "10" / "01" / "short-iso-walk" / "index.html").read_text(encoding="utf-8")
    html2 = (out / "2026" / "10" / "02" / "multiday-iso-walk" / "index.html").read_text(encoding="utf-8")
    assert "10 minutes" in html1
    assert "1 day 2 hours 30 minutes" in html2
    stats_html = (out / "stats" / "index.html").read_text(encoding="utf-8")
    assert "<td>3h</td>" in stats_html or ">3h<" in stats_html


def test_auxiliary_tracks_excluded_from_raw_stats_and_discrepancies(tmp_path: Path):
    """Approach/return (overview: false) tracks must not inflate raw stats or trigger discrepancy warnings."""
    site = create_rich_site(tmp_path)
    pdir = site / "content" / "posts" / "2026" / "10" / "05" / "stage-with-return"
    pdir.mkdir(parents=True)

    # Main walk: ~2.0 km eastbound (25 steps of ~80m, 1 min each = 25 min, +100m ascent)
    main_pts = []
    for i in range(26):
        lat = 55.9000
        lon = -4.5000 + i * 0.00128  # ~80m per step at 55.9N
        ele = 10.0 + i * 4.0
        main_pts.append(
            f'      <trkpt lat="{lat:.6f}" lon="{lon:.6f}"><ele>{ele:.1f}</ele><time>2026-10-05T09:{i:02d}:00Z</time></trkpt>'
        )
    (pdir / "2026-10-05.gpx").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">\n'
        '  <trk><name>Main</name><trkseg>\n' + "\n".join(main_pts) + "\n  </trkseg></trk>\n</gpx>\n",
        encoding="utf-8",
    )

    # Return leg: ~2.0 km westbound back to start, another 25 min
    ret_pts = []
    for i in range(26):
        lat = 55.9000
        lon = -4.5000 + (25 - i) * 0.00128
        ele = 110.0 - i * 4.0
        mm = 30 + i
        ret_pts.append(
            f'      <trkpt lat="{lat:.6f}" lon="{lon:.6f}"><ele>{ele:.1f}</ele><time>2026-10-05T09:{mm:02d}:00Z</time></trkpt>'
        )
    (pdir / "2026-10-05-return.gpx").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">\n'
        '  <trk><name>Return</name><trkseg>\n' + "\n".join(ret_pts) + "\n  </trkseg></trk>\n</gpx>\n",
        encoding="utf-8",
    )

    (pdir / "index.md").write_text(
        """---
title: "Point A → Point B"
slug: "stage-with-return"
date: 2026-10-05T12:00:00Z
categories: ["Walks"]
subtitle: "Out and back"
distance_mi: 1.24
ascent_m: 100
moving_duration: 25m
elapsed_duration: 25m
---

Main stage with a return walk.
""",
        encoding="utf-8",
    )

    assert run_prebuild(site, "--staging").returncode == 0
    tc = json.loads((site / "data" / "generated" / "track_cache.json").read_text(encoding="utf-8"))
    entry = tc["routes"]["2026-10-05-stage-with-return"]
    assert 1.8 <= entry["raw_distance_km"] <= 2.2
    assert 23 <= entry["raw_moving_min"] <= 27
    assert 23 <= entry["raw_elapsed_min"] <= 27

    maint = json.loads((site / "data" / "generated" / "maintenance.json").read_text(encoding="utf-8"))
    discrep_diags = [
        d
        for lp in (maint.get("lint_posts") or [])
        if "stage-with-return" in str(lp.get("file", ""))
        for h in (lp.get("hunks") or [])
        for d in (h.get("diags") or [])
        if d.get("rule") in ("distance-discrepancy", "duration-discrepancy", "ascent-discrepancy")
    ]
    assert discrep_diags == []


def test_implausible_pace_uses_moving_duration(tmp_path: Path):
    """Long elapsed_duration with a normal moving_duration must not trigger implausible-walk-stats."""
    site = create_rich_site(tmp_path)
    pdir = site / "content" / "posts" / "2026" / "10" / "06" / "long-pub-stop"
    pdir.mkdir(parents=True)
    (pdir / "index.md").write_text(
        """---
title: "Long Pub Stop"
slug: "long-pub-stop"
date: 2026-10-06T12:00:00Z
categories: ["Walks"]
subtitle: "Three miles and a long lunch"
distance_mi: 3.0
ascent_m: 80
moving_duration: 1h 10m
elapsed_duration: 10h
---

Short walk with a long stop.
""",
        encoding="utf-8",
    )

    assert run_prebuild(site, "--staging").returncode == 0
    maint = json.loads((site / "data" / "generated" / "maintenance.json").read_text(encoding="utf-8"))
    pace_diags = [
        d
        for lp in (maint.get("lint_posts") or [])
        if "long-pub-stop" in str(lp.get("file", ""))
        for h in (lp.get("hunks") or [])
        for d in (h.get("diags") or [])
        if d.get("rule") == "implausible-walk-stats"
    ]
    assert pace_diags == []


def test_missing_subtitle_requires_walk_stats(tmp_path: Path):
    """missing-subtitle must only fire on posts with walk stats (explicit or implied from a track)."""
    site = create_rich_site(tmp_path)

    # 1. Commentary post in Walks category with no walk stats and no track -> should NOT trigger missing-subtitle
    p_comment = site / "content" / "posts" / "2026" / "10" / "07" / "walk-commentary"
    p_comment.mkdir(parents=True)
    (p_comment / "index.md").write_text(
        """---
title: "Walk Commentary"
slug: "walk-commentary"
date: 2026-10-07T12:00:00Z
categories: ["Walks"]
---

Just talking about plans, no walk stats here.
""",
        encoding="utf-8",
    )

    # 2. Walk post with explicit stats and no subtitle -> SHOULD trigger missing-subtitle
    p_stats = site / "content" / "posts" / "2026" / "10" / "08" / "walk-with-stats"
    p_stats.mkdir(parents=True)
    (p_stats / "index.md").write_text(
        """---
title: "Walk With Stats"
slug: "walk-with-stats"
date: 2026-10-08T12:00:00Z
categories: ["Walks"]
distance_mi: 4.5
ascent_m: 120
duration: 1h 30m
---

Actual walk without a subtitle.
""",
        encoding="utf-8",
    )

    assert run_prebuild(site, "--staging").returncode == 0
    maint = json.loads((site / "data" / "generated" / "maintenance.json").read_text(encoding="utf-8"))
    ms_urls = {p["url"] for p in (maint.get("missing_subtitle_posts") or [])}
    assert "/2026/10/07/walk-commentary/" not in ms_urls
    assert "/2026/10/08/walk-with-stats/" in ms_urls


def test_bidirectional_walk_linking_and_ordering(tmp_path: Path):
    """Stages walked in opposite directions (A->B, C->B, C->D) must chain in order and link in walk-nav."""
    site = create_rich_site(tmp_path)
    stages = [
        ("2026/10/10/alpha-to-beta", "Alpha → Beta", "Alpha", "Beta", "2026-10-10T10:00:00Z"),
        ("2026/10/11/gamma-to-beta", "Gamma → Beta", "Gamma", "Beta", "2026-10-11T10:00:00Z"),
        ("2026/10/12/gamma-to-delta", "Gamma → Delta", "Gamma", "Delta", "2026-10-12T10:00:00Z"),
    ]
    for rel, title, st, en, dt in stages:
        d = site / "content" / "posts" / rel
        d.mkdir(parents=True)
        (d / "index.md").write_text(
            f"""---
title: "{title}"
slug: "{rel.split('/')[-1]}"
date: {dt}
categories: ["Walks"]
walks: ["Bidirectional Trail"]
subtitle: "Stage {st} to {en}"
start: "{st}"
end: "{en}"
distance_mi: 8.0
ascent_m: 200
duration: 3h
---

Walked {st} to {en}.
""",
            encoding="utf-8",
        )

    assert run_prebuild(site, "--staging").returncode == 0
    walks = json.loads((site / "data" / "generated" / "walks.json").read_text(encoding="utf-8"))
    kw = walks["walks"]["bidirectional-trail"]
    assert [s["title"] for s in kw["stages"]] == ["Alpha → Beta", "Gamma → Beta", "Gamma → Delta"]

    pnav = walks["post_nav"]
    nav1 = pnav["/2026/10/10/alpha-to-beta/"]["bidirectional-trail"]
    nav2 = pnav["/2026/10/11/gamma-to-beta/"]["bidirectional-trail"]
    nav3 = pnav["/2026/10/12/gamma-to-delta/"]["bidirectional-trail"]

    assert [x["raw_place"] for x in nav1["next_links"]] == ["Gamma"]
    assert [x["raw_place"] for x in nav2["prev_links"]] == ["Delta"]
    assert [x["raw_place"] for x in nav2["next_links"]] == ["Alpha"]
    assert [x["raw_place"] for x in nav3["prev_links"]] == ["Beta"]

    # Verify post_topo emits clickable neighbour edges (hit_d + paths + url)
    topo2 = walks["post_topo"]["/2026/10/11/gamma-to-beta/"]
    assert topo2["start_place"] == "Gamma"
    assert topo2["end_place"] == "Beta"
    assert len(topo2["current_rails"]) == 1
    assert len(topo2["prev_branches"]) == 1
    assert topo2["prev_branches"][0]["url"] == "/2026/10/12/gamma-to-delta/"
    assert topo2["prev_branches"][0]["hit_d"].startswith("M ")
    assert len(topo2["next_branches"]) == 1
    assert topo2["next_branches"][0]["url"] == "/2026/10/10/alpha-to-beta/"
    assert topo2["next_branches"][0]["hit_d"].startswith("M ")

    # Add a second trail crossing at Beta (North -> Beta -> South) and verify 3-way crossing layout
    for rel, title, st, en, dt in [
        ("2026/10/13/north-to-beta", "North → Beta", "North", "Beta", "2026-10-13T10:00:00Z"),
        ("2026/10/14/beta-to-south", "Beta → South", "Beta", "South", "2026-10-14T10:00:00Z"),
    ]:
        d = site / "content" / "posts" / rel
        d.mkdir(parents=True)
        (d / "index.md").write_text(
            f"""---
title: "{title}"
slug: "{rel.split('/')[-1]}"
date: {dt}
categories: ["Walks"]
walks: ["Crossing Trail"]
subtitle: "Crossing {st} to {en}"
start: "{st}"
end: "{en}"
distance_mi: 6.0
ascent_m: 150
duration: 2h
---

Walked {st} to {en}.
""",
            encoding="utf-8",
        )

    assert run_prebuild(site, "--staging").returncode == 0
    walks2 = json.loads((site / "data" / "generated" / "walks.json").read_text(encoding="utf-8"))
    topo1 = walks2["post_topo"]["/2026/10/10/alpha-to-beta/"]
    assert [b["place"] for b in topo1["next_branches"]] == ["North", "Gamma", "South"]
    assert topo1["next_branches"][0]["is_cross"] is True
    assert topo1["next_branches"][1]["is_cross"] is False
    assert topo1["next_branches"][2]["is_cross"] is True
    assert topo1["connecting_lines"][0]["walk_name"] == "Crossing Trail"
    assert topo1["connecting_lines"][0]["at"] == "Beta"


def test_mid_stage_via_branch_linking_and_topo(tmp_path: Path):
    """Mid-stage `via:` junctions link in both directions, order branches cleanly, and emit mid_branches + T-junctions."""
    site = create_rich_site(tmp_path)
    stages = [
        ("2026/11/01/wells-to-burnham", "Wells-next-the-Sea → Burnham Overy Staithe", "Wells-next-the-Sea", "Burnham Overy Staithe", None, "2026-11-01T10:00:00Z"),
        ("2026/11/02/burnham-to-hunstanton", "Burnham Overy Staithe → Hunstanton", "Burnham Overy Staithe", "Hunstanton", "Holme next the Sea", "2026-11-02T10:00:00Z"),
        ("2026/11/03/holme-to-castle-acre", "Holme next the Sea → Castle Acre", "Holme next the Sea", "Castle Acre", None, "2026-11-03T10:00:00Z"),
        ("2026/11/04/castle-acre-to-stonebridge", "Castle Acre → Stonebridge", "Castle Acre", "Stonebridge", None, "2026-11-04T10:00:00Z"),
    ]
    for rel, title, st, en, via, dt in stages:
        d = site / "content" / "posts" / rel
        d.mkdir(parents=True)
        via_line = f'via: "{via}"\n' if via else ""
        (d / "index.md").write_text(
            f"""---
title: "{title}"
slug: "{rel.split('/')[-1]}"
date: {dt}
categories: ["Walks"]
walks: ["T-Junction Trail"]
subtitle: "Stage {st} to {en}"
start: "{st}"
end: "{en}"
{via_line}distance_mi: 10.0
ascent_m: 120
duration: 3h 30m
---

Walked {st} to {en}.
""",
            encoding="utf-8",
        )

    assert run_prebuild(site, "--staging").returncode == 0
    maint = json.loads((site / "data" / "generated" / "maintenance.json").read_text(encoding="utf-8"))
    unknown_via = [
        item for item in (maint.get("lint", {}).get("issues") or [])
        if item.get("rule") == "unknown-frontmatter-key" and "via" in (item.get("message") or "")
    ]
    assert unknown_via == []

    walks = json.loads((site / "data" / "generated" / "walks.json").read_text(encoding="utf-8"))
    tj = walks["walks"]["t-junction-trail"]
    assert [s["title"] for s in tj["stages"]] == [
        "Wells-next-the-Sea → Burnham Overy Staithe",
        "Burnham Overy Staithe → Hunstanton",
        "Holme next the Sea → Castle Acre",
        "Castle Acre → Stonebridge",
    ]

    # Parent stage has mid-stage place marker and clickable mid_branch to Castle Acre
    topo_parent = walks["post_topo"]["/2026/11/02/burnham-to-hunstanton/"]
    assert [n["label"] for n in topo_parent["current_nodes"]] == [
        "Burnham Overy Staithe",
        "Hunstanton",
        "Holme next the Sea",
    ]
    assert len(topo_parent["mid_branches"]) == 1
    mb = topo_parent["mid_branches"][0]
    assert mb["side"] == "mid"
    assert mb["place"] == "Castle Acre"
    assert mb["url"] == "/2026/11/03/holme-to-castle-acre/"
    assert " Q " in mb["hit_d"]

    # Branch stage has perpendicular T-junction arms to both Burnham Overy Staithe and Hunstanton
    topo_branch = walks["post_topo"]["/2026/11/03/holme-to-castle-acre/"]
    assert [b["place"] for b in topo_branch["prev_branches"]] == [
        "Burnham Overy Staithe",
        "Hunstanton",
    ]
    assert all(b["url"] == "/2026/11/02/burnham-to-hunstanton/" for b in topo_branch["prev_branches"])
    assert all(" Q " in b["hit_d"] for b in topo_branch["prev_branches"])
    assert [b["place"] for b in topo_branch["next_branches"]] == ["Stonebridge"]


def test_auto_track_crossings_and_shared_corridors(tmp_path: Path):
    """GPX tracks that cross mid-stage emit X-crossing arms; tracks running concurrently emit parallel corridor_edges."""
    site = create_rich_site(tmp_path)

    # Main Trail: West -> East along lat 56.000, lon -4.100 -> -4.000 (~6.2 km)
    main_pts = [(56.000, -4.100 + i * 0.002, 100.0, f"2026-12-01T09:{i:02d}:00Z") for i in range(51)]
    # Crossing Trail: South -> North along lon -4.050, lat 55.980 -> 56.020 (~4.4 km), crossing Main at (-4.050, 56.000)
    cross_pts = [(55.980 + i * 0.001, -4.050, 100.0, f"2026-12-02T09:{i:02d}:00Z") for i in range(41)]
    # Adjacent Trail: approaches from north, runs along Main from lon -4.080 to -4.020 (~3.7 km), exits north
    adj_pts = (
        [(56.015 - i * 0.0015, -4.080, 100.0, f"2026-12-03T09:{i:02d}:00Z") for i in range(10)]
        + [(56.0001, -4.080 + i * 0.002, 100.0, f"2026-12-03T09:{10 + i:02d}:00Z") for i in range(31)]
        + [(56.0001 + i * 0.0015, -4.020, 100.0, f"2026-12-03T09:{41 + i:02d}:00Z") for i in range(1, 11)]
    )

    specs = [
        ("2026/12/01/west-to-east", "West → East", "West", "East", "Main Trail", "2026-12-01T09:00:00Z", main_pts),
        ("2026/12/02/south-to-north", "South → North", "South", "North", "Cross Trail", "2026-12-02T09:00:00Z", cross_pts),
        ("2026/12/03/north-west-to-north-east", "North West → North East", "North West", "North East", "Adjacent Trail", "2026-12-03T09:00:00Z", adj_pts),
    ]
    for rel, title, st, en, walk, dt, pts in specs:
        d = site / "content" / "posts" / rel
        d.mkdir(parents=True)
        (d / "track.gpx").write_text(make_gpx([pts], name=title), encoding="utf-8")
        (d / "index.md").write_text(
            f"""---
title: "{title}"
slug: "{rel.split('/')[-1]}"
date: {dt}
categories: ["Walks"]
walks: ["{walk}"]
subtitle: "Stage {st} to {en}"
start: "{st}"
end: "{en}"
distance_mi: 4.0
ascent_m: 100
duration: 1h 30m
---

Walked {st} to {en}.
""",
            encoding="utf-8",
        )

    assert run_prebuild(site, "--staging").returncode == 0
    walks = json.loads((site / "data" / "generated" / "walks.json").read_text(encoding="utf-8"))
    topo_main = walks["post_topo"]["/2026/12/01/west-to-east/"]

    # Point crossing -> 2 clickable mid_branches arms (South and North) passing under the main line (no crossing blob)
    assert {b["place"] for b in topo_main["mid_branches"]} == {"South", "North"}
    assert all(b["url"] == "/2026/12/02/south-to-north/" for b in topo_main["mid_branches"])
    assert [n["label"] for n in topo_main["current_nodes"]] == ["West", "East"]

    # Shared corridor -> 1 parallel corridor_edge with North West and North East nodes
    assert len(topo_main["corridor_edges"]) == 1
    ce = topo_main["corridor_edges"][0]
    assert ce["url"] == "/2026/12/03/north-west-to-north-east/"
    assert [n["place"] for n in ce["nodes"]] == ["North West", "North East"]
    assert {cl["walk_name"] for cl in topo_main["connecting_lines"]} == {"Cross Trail", "Adjacent Trail"}


def test_ferry_only_stage_emits_map_and_topo(tmp_path: Path):
    """A ferry-only stage whose sole track segment is marked as a ferry still emits a route map and post_topo."""
    site = create_rich_site(tmp_path)
    ferry_pts = [(57.0370 - i * 0.005, -5.6800 - i * 0.02, 0.0, f"2026-11-09T11:{i:02d}:00Z") for i in range(6)]
    d = site / "content" / "posts" / "2026" / "11" / "09" / "inverie-to-mallaig"
    d.mkdir(parents=True)
    (d / "2026-11-09-10-58-33.gpx").write_text(make_gpx([ferry_pts], name="Inverie to Mallaig"), encoding="utf-8")
    (d / "index.md").write_text(
        """---
title: "Inverie → Mallaig"
slug: "inverie-to-mallaig"
date: 2026-11-09T22:25:17Z
categories: ["Walks"]
walks: ["Ferry Trail"]
start: "Inverie"
end: "Mallaig"
ferries:
  - name: "Inverie – Mallaig Ferry"
    from: "Inverie"
    to: "Mallaig"
    segment: 1
---

Boat across Loch Nevis.
""",
        encoding="utf-8",
    )

    assert run_prebuild(site, "--staging").returncode == 0
    routes = json.loads((site / "data" / "generated" / "routes.json").read_text(encoding="utf-8"))
    url = "/2026/11/09/inverie-to-mallaig/"
    assert url in routes
    assert routes[url].get("ferry_count") == 1
    walks = json.loads((site / "data" / "generated" / "walks.json").read_text(encoding="utf-8"))
    assert url in walks["post_topo"]
    assert walks["post_topo"][url]["start_place"] == "Inverie"
    assert walks["post_topo"][url]["end_place"] == "Mallaig"


def test_hills_ignored_dismisses_specific_near_misses_and_auto_matches(tmp_path: Path):
    """hills_ignored dismisses only the listed DoBIH IDs (near-misses & false auto-matches) on both rebuild and cached runs."""
    site = create_rich_site(tmp_path)
    dobih_path = site / "data" / "dobih" / "hillcsv.csv"
    dobih_path.write_text(
        dobih_path.read_text(encoding="utf-8")
        + '3001,Ignored Near Miss,800.0,2625,NN378193,56.335550,-4.620000,"M,Ma",S,Crianlarich\n'
        + '3002,Kept Near Miss,810.0,2657,NN379193,56.335550,-4.615000,"M,Ma",S,Crianlarich\n'
        + '3003,Ignored Auto Match,820.0,2690,NN380193,56.335000,-4.610000,"M,Ma",S,Crianlarich\n',
        encoding="utf-8",
    )

    pdir = site / "content" / "posts" / "2026" / "12" / "15" / "ridge-traverse"
    pdir.mkdir(parents=True)
    # Track passes ~61 m south of 3001 & 3002 (near misses) and directly over 3003 (auto-match)
    pts = [
        (56.335000, -4.622000, 780.0, "2026-12-15T09:00:00Z"),
        (56.335000, -4.620000, 790.0, "2026-12-15T09:05:00Z"),
        (56.335000, -4.615000, 800.0, "2026-12-15T09:10:00Z"),
        (56.335000, -4.610000, 820.0, "2026-12-15T09:15:00Z"),
        (56.335000, -4.608000, 770.0, "2026-12-15T09:20:00Z"),
    ]
    (pdir / "2026-12-15-ridge.gpx").write_text(make_gpx([pts], name="Ridge Traverse"), encoding="utf-8")
    (pdir / "index.md").write_text(
        """---
title: "Ridge Traverse"
slug: "ridge-traverse"
subtitle: "Testing hills_ignored"
date: 2026-12-15T09:00:00Z
categories: ["Walks"]
hills_ignored: [3001, 3003]
---

Skirted two tops and ignored an auto-match.
""",
        encoding="utf-8",
    )

    url = "/2026/12/15/ridge-traverse/"
    for _run in range(2):  # 1st = rebuild, 2nd = cached
        assert run_prebuild(site, "--staging").returncode == 0
        maint = json.loads((site / "data" / "generated" / "maintenance.json").read_text(encoding="utf-8"))
        # No unknown-frontmatter-key for hills_ignored
        unknown = [
            it for it in (maint.get("lint", {}).get("issues") or [])
            if it.get("rule") == "unknown-frontmatter-key" and "hills_ignored" in (it.get("message") or "")
        ]
        assert unknown == []

        # Only 3002 remains in near-misses report & route map markers; 3001 is ignored
        nm_ids = [nm["hill_id"] for nm in (maint.get("dobih_near_misses") or []) if nm.get("post_url") == url]
        assert nm_ids == [3002]
        rj = json.loads((site / "static" / "generated" / "routes" / "2026-12-15-ridge-traverse.json").read_text(encoding="utf-8"))
        map_nm_ids = [nm["id"] for nm in (rj["properties"].get("near_miss_hills") or [])]
        assert map_nm_ids == [3002]

        # 3003 was NOT bagged despite track passing directly over its summit
        hills_json = json.loads((site / "data" / "generated" / "hills.json").read_text(encoding="utf-8"))
        bagged_ids = {int(h["id"]) for h in (hills_json.get("bagged") or {}).values()}
        assert 3003 not in bagged_ids














