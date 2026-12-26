"""Layer 3 headless browser UI smoke tests (Playwright)."""

from __future__ import annotations

import functools
import http.server
import socketserver
import threading
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        pass


@pytest.fixture(scope="module")
def staging_server_url(built_sites):
    staging_out: Path = built_sites["staging_out"]
    handler = functools.partial(_QuietHandler, directory=str(staging_out))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def _new_page(browser):
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()

    # Allow localhost and Leaflet CDN (unpkg.com); stub external map tile requests for fast deterministic tests
    def _route_external(route):
        url = route.request.url
        if url.startswith("http://127.0.0.1") or "unpkg.com/leaflet" in url:
            route.continue_()
        else:
            route.fulfill(status=200, content_type="image/png", body=b"")

    page.route("**/*", _route_external)
    page_errors = []
    console_errors = []
    page.on("pageerror", lambda err: page_errors.append(str(err)))
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    return ctx, page, page_errors, console_errors


def test_key_pages_load_without_js_errors(browser, staging_server_url):
    paths = [
        "/",
        "/2025/05/01/harbour-to-summit/",
        "/map/",
        "/categories/",
        "/archives/",
        "/hills/",
        "/maintenance/lint/",
    ]
    for path in paths:
        ctx, page, page_errors, console_errors = _new_page(browser)
        try:
            resp = page.goto(f"{staging_server_url}{path}", wait_until="load")
            page.wait_for_timeout(300)
            assert resp is not None and resp.status == 200, f"GET {path} failed with {resp}"
            assert page_errors == [], f"JS pageerror on {path}: {page_errors}"
            local_console = [e for e in console_errors if "tile." not in e and "favicon" not in e]
            assert local_console == [], f"Console errors on {path}: {local_console}"
        finally:
            ctx.close()


def test_walk_post_map_expand_and_elevation(browser, staging_server_url):
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        page.goto(f"{staging_server_url}/2025/05/01/harbour-to-summit/", wait_until="load")
        assert page_errors == []

        # Map container and full-window expand button
        expand_btn = page.locator(".walk-map-fs-btn").first
        expand_btn.wait_for(state="visible", timeout=8000)
        expand_btn.click()
        assert page.locator(".walk-map-fullscreen").count() >= 1
        page.keyboard.press("Escape")
        assert page.locator(".walk-map-fullscreen").count() == 0

        # Ferry layer: zoomed in shows rotated tildes in category color (#7b2cbf); zooming out switches to dotted line
        ferry_tildes = page.locator(".map-ferry-layer .map-ferry-tildes").first
        ferry_dotted = page.locator(".map-ferry-layer .map-ferry-dotted").first
        ferry_tildes.wait_for(state="attached", timeout=8000)
        assert float(ferry_tildes.evaluate("el => getComputedStyle(el).opacity")) > 0.5
        assert page.locator('.map-ferry-tildes path[stroke="#7b2cbf"]').count() >= 1
        # Click zoom-out several times to cross the 22 km viewport threshold
        zoom_out = page.locator(".leaflet-control-zoom-out").first
        for _ in range(5):
            zoom_out.click()
            page.wait_for_timeout(120)
        page.wait_for_timeout(300)
        assert float(ferry_dotted.evaluate("el => el.style.opacity || getComputedStyle(el).opacity")) > 0.5
        assert float(ferry_tildes.evaluate("el => el.style.opacity || getComputedStyle(el).opacity")) < 0.5
        assert page.locator('.map-ferry-dotted path[stroke="#7b2cbf"]').count() >= 1

        # Telemetry profile SVG rendered + dual-axis dropdowns work (elevation, speed, pace)
        elev_svg = page.locator('svg[aria-label="Walk telemetry profile"]').first
        elev_svg.wait_for(state="visible", timeout=8000)
        yleft = page.locator('select[data-select="yaxis-left"]').first
        yleft.select_option("ele_ft")
        yright = page.locator('select[data-select="yaxis-right"]').first
        yright.select_option("spd_mph")
        yright.select_option("pace_mi")
        # Issue #176: near-miss hill marker (Meall Near) renders distinctly alongside visited hill
        assert page.locator(".map-hill-marker-near-miss").count() == 1
        assert page_errors == []
    finally:
        ctx.close()


def test_map_year_filter_pills(browser, staging_server_url):
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        page.goto(f"{staging_server_url}/map/", wait_until="load")
        assert page_errors == []

        # Filters start collapsed behind disclosure; expand before clicking year pill
        disc_summary = page.locator("#map-filters-disclosure > summary")
        disc_summary.wait_for(state="visible", timeout=8000)
        disc_summary.click()

        pill_2025 = page.locator('.map-filter-pill[data-year="2025"]').first
        pill_2025.wait_for(state="visible", timeout=8000)

        # Hover over the rendered track path on /map/: emboldens track WITHOUT opening popup
        track_path = page.locator(".leaflet-overlay-pane path.leaflet-interactive").first
        track_path.wait_for(state="attached", timeout=8000)
        rect = track_path.evaluate("el => { const r = el.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height * 0.15 }; }")
        page.mouse.move(rect["x"], rect["y"])
        page.locator('.leaflet-overlay-pane path[stroke-width="5.5"]').first.wait_for(state="attached", timeout=5000)
        assert page.locator(".map-track-hover-popup").count() == 0

        # Click the highlighted track: opens the single unified popup with clickable post link(s) and subtitle
        page.mouse.click(rect["x"], rect["y"])
        popup = page.locator(".map-track-hover-popup").first
        popup.wait_for(state="visible", timeout=5000)
        assert popup.locator(".map-hover-item a").count() >= 1
        assert "Coastal climb and ferry crossing" in popup.locator(".map-hover-subtitle").first.inner_text()

        pill_2025.click()
        assert "is-active" in (pill_2025.get_attribute("class") or "")
        assert page_errors == []
    finally:
        ctx.close()


def test_categories_expand_collapse_tree(browser, staging_server_url):
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        page.goto(f"{staging_server_url}/categories/", wait_until="networkidle")
        assert page_errors == []

        toggle_all = page.locator("button", has_text="Expand all").first
        toggle_all.wait_for(state="visible", timeout=5000)
        toggle_all.click()
        # Nested child category should now be visible
        assert page.locator("a", has_text="Munros").first.is_visible()

        collapse_all = page.locator("button", has_text="Collapse all").first
        collapse_all.click()
    finally:
        ctx.close()


def test_site_lint_modal_inspector_and_stepping(browser, staging_server_url):
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        page.goto(f"{staging_server_url}/maintenance/lint/", wait_until="networkidle")
        assert page_errors == []

        # Open compiler modal for the first post with issues
        inspect_btn = page.locator(".lint-inspect-btn").first
        inspect_btn.wait_for(state="visible", timeout=5000)
        inspect_btn.click()

        modal = page.locator(".lint-modal.open, .lint-modal-backdrop.open, [role='dialog']").first
        modal.wait_for(state="visible", timeout=5000)

        # Press Escape to close modal cleanly
        page.keyboard.press("Escape")
        assert not modal.is_visible()

        # Clicking a staging post's top-right lint badge deep-links to /maintenance/lint/?post=... and opens its modal
        page.goto(f"{staging_server_url}/", wait_until="load")
        badge = page.locator(".post-lint-badge").first
        badge.wait_for(state="visible", timeout=5000)
        tip = badge.get_attribute("title") or ""
        assert "lint issue" in tip and "• [" in tip
        badge.click()
        page.wait_for_url("**/maintenance/lint/?post=*", timeout=5000)
        deep_modal = page.locator(".lint-modal.open, .lint-modal-backdrop.open, [role='dialog']").first
        deep_modal.wait_for(state="visible", timeout=5000)
        page.keyboard.press("Escape")
        assert not deep_modal.is_visible()
        assert page_errors == []
    finally:
        ctx.close()


def test_header_post_nav_fixed_position_and_keyboard(browser, staging_server_url):
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        # Non-post page must not render .header-post-nav
        page.goto(f"{staging_server_url}/", wait_until="load")
        assert page.locator(".header-post-nav").count() == 0

        # Oldest post: prev is disabled, next points to newer post (2026-06-10)
        page.goto(f"{staging_server_url}/2025/05/01/harbour-to-summit/", wait_until="load")
        assert page_errors == []
        assert page.locator(".header-post-nav-btn.is-disabled").count() == 1
        next_btn = page.locator('a[data-post-nav="next"]')
        next_btn.wait_for(state="visible", timeout=5000)
        assert "2026/06/10/summit-to-cove/" in (next_btn.get_attribute("href") or "")
        rect_1 = next_btn.bounding_box()

        # ArrowRight navigates to the newer post
        page.keyboard.press("ArrowRight")
        page.wait_for_url("**/2026/06/10/summit-to-cove/", timeout=5000)
        next_btn_2 = page.locator('a[data-post-nav="next"]')
        next_btn_2.wait_for(state="visible", timeout=5000)
        rect_2 = next_btn_2.bounding_box()
        assert abs(rect_1["x"] - rect_2["x"]) <= 1.0
        assert abs(rect_1["y"] - rect_2["y"]) <= 1.0

        # ArrowLeft navigates back to the older post
        page.keyboard.press("ArrowLeft")
        page.wait_for_url("**/2025/05/01/harbour-to-summit/", timeout=5000)

        # Yearly archive calendar switches weekday labels to single letters when month cards are narrow
        page.set_viewport_size({"width": 540, "height": 800})
        page.goto(f"{staging_server_url}/2025/", wait_until="load")
        assert page.locator(".calendar-month .cal-dow-narrow").first.is_visible()
        assert not page.locator(".calendar-month .cal-dow-short").first.is_visible()
        # Single-month archive card is wider (> 250px) and keeps 3-letter weekday labels
        page.goto(f"{staging_server_url}/2025/05/", wait_until="load")
        assert page.locator(".calendar-month .cal-dow-short").first.is_visible()
        assert not page.locator(".calendar-month .cal-dow-narrow").first.is_visible()

        # .walk-nav always keeps prev/trail/next on row 1 and stage stats below on row 2
        page.goto(f"{staging_server_url}/2025/05/01/harbour-to-summit/", wait_until="load")
        wnav = page.locator(".walk-nav").first
        wnav.wait_for(state="visible", timeout=5000)
        next_box = wnav.locator(".walk-nav-next").bounding_box()
        trail_box = wnav.locator(".walk-trail-name").bounding_box()
        stats_box = wnav.locator(".walk-stage-stats").bounding_box()
        trail_mid = trail_box["y"] + trail_box["height"] / 2
        next_mid = next_box["y"] + next_box["height"] / 2
        assert abs(trail_mid - next_mid) < 4, f"Expected trail name centred on row 1 with next: {trail_box} vs {next_box}"
        assert stats_box["y"] > trail_box["y"], f"Expected stage stats below row 1: {trail_box} vs {stats_box}"
        assert page_errors == []
    finally:
        ctx.close()


def test_responsive_image_lightbox_uses_original(browser, staging_server_url):
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        page.goto(f"{staging_server_url}/2026/06/10/summit-to-cove/", wait_until="load")
        assert page_errors == []

        img = page.locator('.post-content img[alt="Looking back along the cliffs"]').first
        img.wait_for(state="visible", timeout=5000)
        assert ".webp" in (img.get_attribute("src") or "")
        assert ".webp" in (img.get_attribute("srcset") or "")
        assert (img.get_attribute("data-full") or "").endswith("cliff-view.jpg")

        # Clicking the responsive WebP image opens the lightbox with the full-size original JPEG
        img.click()
        lightbox = page.locator(".post-lightbox").first
        lightbox.wait_for(state="visible", timeout=5000)
        lb_img = lightbox.locator(".post-lightbox-img").first
        orig_link = lightbox.locator(".post-lightbox-orig").first
        assert (lb_img.get_attribute("src") or "").endswith("cliff-view.jpg")
        assert (orig_link.get_attribute("href") or "").endswith("cliff-view.jpg")

        page.keyboard.press("Escape")
        assert not lightbox.is_visible()
        assert page_errors == []
    finally:
        ctx.close()


def test_mobile_responsive_tables(browser, staging_server_url):
    """Issue #155: Stages and Hills tables use two-row compact layout at 390px; other data tables scroll with sticky col 1."""
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        page.set_viewport_size({"width": 390, "height": 844})

        # 1. Stages table on chained walk category page
        page.goto(f"{staging_server_url}/categories/example-coast-path/", wait_until="load")
        assert page_errors == []
        stages_tbl = page.locator("#walk-stages-table")
        stages_tbl.wait_for(state="visible", timeout=5000)
        assert not stages_tbl.locator("thead").is_visible()
        assert stages_tbl.locator("td.stage-num-cell").first.evaluate("el => getComputedStyle(el).whiteSpace") == "nowrap"
        title_box = stages_tbl.locator("td.stage-title-cell").first.bounding_box()
        date_box = stages_tbl.locator("td.stage-date-cell").first.bounding_box()
        assert title_box["width"] >= 180, f"Stage title should not be crushed: {title_box}"
        assert date_box["y"] > title_box["y"], f"Stage date should sit on row 2: {title_box} vs {date_box}"
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        # 2. Hills list table with mobile sort bar
        page.goto(f"{staging_server_url}/hills/munros/", wait_until="load")
        assert page_errors == []
        hills_tbl = page.locator("table.hills-table").first
        hills_tbl.wait_for(state="visible", timeout=5000)
        assert not hills_tbl.locator("thead").is_visible()
        sort_bar = page.locator(".mobile-table-sort").first
        sort_bar.wait_for(state="visible", timeout=5000)
        sort_bar.locator(".mobile-sort-select").select_option("5")  # Ascents (numeric count)
        assert sort_bar.locator(".mobile-sort-dir").is_visible()
        sort_bar.locator(".mobile-sort-select").select_option("2")  # Height
        name_box = hills_tbl.locator("td.hill-name-cell").first.bounding_box()
        sec_box = hills_tbl.locator("td.hill-section-cell").first.bounding_box()
        assert name_box["width"] >= 180, f"Hill name should not be crushed: {name_box}"
        assert sec_box["y"] > name_box["y"], f"Hill section/feet should sit on row 2: {name_box} vs {sec_box}"
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        # 3. Non-card data table (/stats/) uses horizontal scroll wrapper + sticky first column
        page.goto(f"{staging_server_url}/stats/", wait_until="load")
        assert page_errors == []
        first_cell = page.locator(".table-scroll > table.data-table td:first-child").first
        first_cell.wait_for(state="visible", timeout=5000)
        assert first_cell.evaluate("el => getComputedStyle(el).position") == "sticky"
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert page_errors == []
    finally:
        ctx.close()


def test_disjoint_segments_dotted_gap_connectors(browser, staging_server_url, tmp_path):
    """Issue #168: adjacent disjoint segments < 5 km apart get a dotted connector; >= 5 km and ferry gaps do not."""
    from conftest import create_rich_site, make_gpx, run_hugo, run_prebuild

    # 1. Ferry-covered gap on harbour-to-summit must NOT draw a land gap connector
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        page.goto(f"{staging_server_url}/2025/05/01/harbour-to-summit/", wait_until="load")
        page.locator(".map-ferry-layer").first.wait_for(state="attached", timeout=8000)
        assert page.locator("path.map-gap-connector").count() == 0
        assert page_errors == []
    finally:
        ctx.close()

    # 2. Post with 3 disjoint segments: gap 1 ~ 1.5 km (< 5 km -> dotted), gap 2 ~ 8 km (>= 5 km -> none)
    site = create_rich_site(tmp_path)
    p_dir = site / "content" / "posts" / "2026" / "07" / "01" / "disjoint-walk"
    p_dir.mkdir(parents=True)
    seg1 = [(57.0000 + i * 0.0005, -5.1000, 100.0, f"2026-07-01T09:0{i}:00Z") for i in range(4)]
    # ~1.5 km north of seg1 end (0.0135 deg lat ≈ 1500 m)
    seg2 = [(57.0150 + i * 0.0005, -5.1000, 110.0, f"2026-07-01T10:0{i}:00Z") for i in range(4)]
    # ~8.0 km north of seg2 end (0.072 deg lat ≈ 8000 m)
    seg3 = [(57.0890 + i * 0.0005, -5.1000, 120.0, f"2026-07-01T11:0{i}:00Z") for i in range(4)]
    (p_dir / "route.gpx").write_text(make_gpx([seg1, seg2, seg3], name="Disjoint Walk"), encoding="utf-8")
    (p_dir / "index.md").write_text(
        """---
title: "Disjoint Walk"
slug: "disjoint-walk"
subtitle: "Three disjoint sections"
date: 2026-07-01T09:00:00Z
categories: ["Walks"]
---
Three sections with one short gap and one long gap.
""",
        encoding="utf-8",
    )
    assert run_prebuild(site).returncode == 0
    out = tmp_path / "public"
    assert run_hugo(site, out).returncode == 0

    handler = functools.partial(_QuietHandler, directory=str(out))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        ctx2, page2, page_errors2, _ = _new_page(browser)
        try:
            page2.goto(f"http://127.0.0.1:{port}/2026/07/01/disjoint-walk/", wait_until="load")
            connector = page2.locator("path.map-gap-connector").first
            connector.wait_for(state="attached", timeout=8000)
            assert page2.locator("path.map-gap-connector").count() == 1
            dash = connector.get_attribute("stroke-dasharray") or ""
            assert dash.strip() != "", f"Expected dotted stroke-dasharray, got {dash!r}"
            assert page_errors2 == []
        finally:
            ctx2.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_hill_map_status_and_year_filters(browser, staging_server_url):
    """Issue #177: hill list maps filter markers by All / Bagged / Unbagged and per-year pills."""
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        page.goto(f"{staging_server_url}/hills/marilyns/", wait_until="load")
        assert page_errors == []

        all_btn = page.locator('#hill-status-filters .map-filter-pill[data-status="all"]')
        bagged_btn = page.locator('#hill-status-filters .map-filter-pill[data-status="bagged"]')
        unbagged_btn = page.locator('#hill-status-filters .map-filter-pill[data-status="unbagged"]')
        all_btn.wait_for(state="visible", timeout=8000)

        # Default (All): 1 bagged + 1 unbagged marker
        assert page.locator(".map-hill-marker-bagged").count() == 1
        assert page.locator(".map-hill-marker-unbagged").count() == 1

        # Bagged only
        bagged_btn.click()
        assert page.locator(".map-hill-marker-bagged").count() == 1
        assert page.locator(".map-hill-marker-unbagged").count() == 0

        # Unbagged only
        unbagged_btn.click()
        assert page.locator(".map-hill-marker-bagged").count() == 0
        assert page.locator(".map-hill-marker-unbagged").count() == 1

        # Expand collapsed year disclosure and click year pill (2025)
        year_summary = page.locator("#hill-year-disclosure > summary")
        year_summary.wait_for(state="visible", timeout=5000)
        year_summary.click()
        year_btn = page.locator('#hill-year-filters .map-filter-pill[data-year="2025"]')
        year_btn.wait_for(state="visible", timeout=5000)
        year_btn.click()
        assert "is-active" in (bagged_btn.get_attribute("class") or "")
        assert page.locator(".map-hill-marker-bagged").count() == 1
        assert page.locator(".map-hill-marker-unbagged").count() == 0

        # Back to All restores both markers
        all_btn.click()
        assert page.locator(".map-hill-marker-bagged").count() == 1
        assert page.locator(".map-hill-marker-unbagged").count() == 1
        assert page_errors == []
    finally:
        ctx.close()


def test_category_page_map_and_subcategories(browser, staging_server_url):
    """Issue #178: category pages render prominent Sub-categories table and interactive route map."""
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        page.goto(f"{staging_server_url}/categories/walks/", wait_until="load")
        assert page_errors == []
        assert page.locator("h2", has_text="Sub-categories").is_visible()
        assert page.locator("table.data-table a", has_text="Example Coast Path").is_visible()
        page.locator(".leaflet-overlay-pane path.leaflet-interactive").first.wait_for(state="attached", timeout=8000)
        assert page_errors == []
    finally:
        ctx.close()


def test_custom_search_page_loads_cleanly(browser, staging_server_url):
    """Issue #175: custom search page renders search input without JS errors."""
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        page.goto(f"{staging_server_url}/search/", wait_until="load")
        assert page_errors == []
        assert page.locator("#search-query").count() == 1
    finally:
        ctx.close()


def test_multileg_elevation_ribbon_badges_and_changeover_markers(browser, tmp_path):
    """Issue #204 / #202: multi-leg posts render elevation chart, ribbon S/E + changeover badges, and map markers with no JS errors."""
    from conftest import create_rich_site, make_gpx, run_hugo, run_prebuild

    site = create_rich_site(tmp_path)
    p_dir = site / "content" / "posts" / "2026" / "07" / "10" / "multileg-changeover"
    p_dir.mkdir(parents=True)

    legs = [
        ("2026-07-10-1-approach.gpx", 57.0000, 100.0, "2026-07-10T08:0"),
        ("2026-07-10-2-walk.gpx", 57.0050, 140.0, "2026-07-10T09:0"),
        ("2026-07-11-1-walk.gpx", 57.0100, 220.0, "2026-07-11T08:0"),
        ("2026-07-11-2-cycle.gpx", 57.0150, 180.0, "2026-07-11T10:0"),
        ("2026-07-11-3-walk.gpx", 57.0200, 150.0, "2026-07-11T11:0"),
        ("2026-07-11-4-retreat.gpx", 57.0250, 110.0, "2026-07-11T12:0"),
    ]
    for fname, base_lat, base_ele, ts_prefix in legs:
        pts = [(base_lat + i * 0.001, -5.1000, base_ele + i * 5.0, f"{ts_prefix}{i}:00Z") for i in range(4)]
        (p_dir / fname).write_text(make_gpx([pts], name=fname), encoding="utf-8")

    (p_dir / "index.md").write_text(
        """---
title: "Multi-leg Changeover Walk"
slug: "multileg-changeover"
subtitle: "Approach, overnight, cycle, walk, retreat"
date: 2026-07-10T09:00:00Z
categories: ["Walks"]
---
A multi-leg, multi-day walk with mode changes.
""",
        encoding="utf-8",
    )
    assert run_prebuild(site).returncode == 0
    out = tmp_path / "public"
    assert run_hugo(site, out).returncode == 0

    handler = functools.partial(_QuietHandler, directory=str(out))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        ctx, page, page_errors, _ = _new_page(browser)
        try:
            page.goto(f"http://127.0.0.1:{port}/2026/07/10/multileg-changeover/", wait_until="load")
            page.locator('svg[aria-label="Walk elevation profile"]').wait_for(state="visible", timeout=8000)
            assert page_errors == [], f"Unexpected JS errors: {page_errors}"

            # Ghost S & E + solid S & E + changeover badges on the elevation ribbon
            assert page.locator(".elev-ribbon-badge-ghost").count() == 2
            assert page.locator('.elev-ribbon-changeover[data-changeover="tent"]').count() == 1
            assert page.locator('.elev-ribbon-changeover[data-changeover="cycle"]').count() == 1
            assert page.locator('.elev-ribbon-changeover[data-changeover="boot"]').count() == 1

            # Matching changeover markers on the Leaflet map
            assert page.locator(".map-changeover-marker.map-changeover-tent").count() == 1
            assert page.locator(".map-changeover-marker.map-changeover-cycle").count() == 1
            assert page.locator(".map-changeover-marker.map-changeover-boot").count() == 1
            assert page_errors == []
        finally:
            ctx.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_url_fragment_map_and_hill_filters(browser, staging_server_url):
    """Issue #208: URL fragment pre-filters /hills/ and /map/ and stays synced as pills are clicked."""
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        # 1. Pre-filter /hills/marilyns/ to unbagged via fragment
        page.goto(f"{staging_server_url}/hills/marilyns/#status=unbagged", wait_until="load")
        unbagged_btn = page.locator('#hill-status-filters .map-filter-pill[data-status="unbagged"]')
        unbagged_btn.wait_for(state="visible", timeout=8000)
        assert "is-active" in (unbagged_btn.get_attribute("class") or "")
        assert page.locator(".map-hill-marker-bagged").count() == 0
        assert page.locator(".map-hill-marker-unbagged").count() == 1

        # Clicking Bagged updates the URL hash live; clicking All clears it
        page.locator('#hill-status-filters .map-filter-pill[data-status="bagged"]').click()
        assert page.evaluate("window.location.hash") == "#status=bagged"
        assert page.locator(".map-hill-marker-bagged").count() == 1
        assert page.locator(".map-hill-marker-unbagged").count() == 0

        page.locator('#hill-status-filters .map-filter-pill[data-status="all"]').click()
        assert page.evaluate("window.location.hash") == ""
        assert page.locator(".map-hill-marker-bagged").count() == 1
        assert page.locator(".map-hill-marker-unbagged").count() == 1

        # hashchange dynamically applies #years=2025, activates Bagged, and opens year disclosure
        page.evaluate("window.location.hash = '#years=2025'")
        page.wait_for_timeout(150)
        assert page.locator(".map-hill-marker-bagged").count() == 1
        assert page.locator(".map-hill-marker-unbagged").count() == 0
        assert page.locator("#hill-year-disclosure").evaluate("el => el.open") is True

        # 2. Pre-filter /map/ by year via fragment -> auto-opens disclosure and marks pill active
        page.goto(f"{staging_server_url}/map/#years=2025", wait_until="load")
        pill_2025 = page.locator('.map-filter-pill[data-year="2025"]').first
        pill_2025.wait_for(state="visible", timeout=8000)
        assert page.locator("#map-filters-disclosure").evaluate("el => el.open") is True
        assert "is-active" in (pill_2025.get_attribute("class") or "")

        # Clicking All years clears the URL hash; clicking 2025 sets #years=2025
        page.locator('.map-filter-pill[data-year="all"]').first.click()
        assert page.evaluate("window.location.hash") == ""
        pill_2025.click()
        assert page.evaluate("window.location.hash") == "#years=2025"

        # Plain anchor fragments (without "=") are preserved untouched
        page.goto(f"{staging_server_url}/hills/marilyns/#some-section", wait_until="load")
        page.locator('#hill-status-filters .map-filter-pill[data-status="all"]').wait_for(state="visible", timeout=8000)
        assert page.evaluate("window.location.hash") == "#some-section"
        assert page.locator(".map-hill-marker-bagged").count() == 1
        assert page.locator(".map-hill-marker-unbagged").count() == 1
        assert page_errors == []
    finally:
        ctx.close()


def test_multicategory_map_filtering_and_dynamic_colors(browser, tmp_path):
    """Issue #210: multi-category walks appear under any selected category, coloured by the selected category (favouring Coastwalk)."""
    import json
    from conftest import create_rich_site, make_gpx, run_hugo, run_prebuild

    site = create_rich_site(tmp_path)
    (site / "data" / "taxonomy_tree.yaml").write_text(
        """categories:
  - name: Walks
    colour: "#be185d"
    colour_priority: 10
    children:
      - name: Coastwalk
        colour: "#7c3aed"
        colour_priority: 100
      - name: National Trails
        colour: "#0891b2"
        colour_priority: 50
        children:
          - name: Example Trail
      - name: Hills
        colour: "#ea580c"
        colour_priority: 30
""",
        encoding="utf-8",
    )

    p1 = site / "content" / "posts" / "2026" / "08" / "01" / "coastal-trail"
    p1.mkdir(parents=True)
    pts1 = [(57.1000 + i * 0.002, -5.2000, 50.0 + i * 5.0, f"2026-08-01T09:0{i}:00Z") for i in range(4)]
    (p1 / "route.gpx").write_text(make_gpx([pts1], name="Coastal Trail"), encoding="utf-8")
    (p1 / "index.md").write_text(
        """---
title: "Coastal Trail Stage"
slug: "coastal-trail"
date: 2026-08-01T09:00:00Z
categories: ["Walks", "Coastwalk", "Example Trail"]
---
A walk on both Coastwalk and National Trails.
""",
        encoding="utf-8",
    )

    p2 = site / "content" / "posts" / "2026" / "08" / "02" / "hill-day"
    p2.mkdir(parents=True)
    pts2 = [(57.2000 + i * 0.002, -5.3000, 400.0 + i * 20.0, f"2026-08-02T09:0{i}:00Z") for i in range(4)]
    (p2 / "route.gpx").write_text(make_gpx([pts2], name="Hill Day"), encoding="utf-8")
    (p2 / "index.md").write_text(
        """---
title: "Hill Day"
slug: "hill-day"
date: 2026-08-02T09:00:00Z
categories: ["Hills"]
---
A hill walk.
""",
        encoding="utf-8",
    )

    assert run_prebuild(site).returncode == 0
    all_routes = json.loads((site / "static" / "generated" / "all_routes.geojson").read_text(encoding="utf-8"))
    coastal_feats = [f for f in all_routes["features"] if f["properties"].get("title") == "Coastal Trail Stage"]
    assert len(coastal_feats) == 1
    cg = coastal_feats[0]["properties"].get("color_groups") or []
    assert [g["label"] for g in cg] == ["Coastwalk", "National Trails"]

    out = tmp_path / "public"
    assert run_hugo(site, out).returncode == 0

    handler = functools.partial(_QuietHandler, directory=str(out))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        ctx, page, page_errors, _ = _new_page(browser)
        try:
            # 1. National Trails only -> Coastal Trail appears in National Trails teal (#0891b2)
            page.goto(f"http://127.0.0.1:{port}/map/#cats=national-trails", wait_until="load")
            page.locator('.leaflet-overlay-pane path.leaflet-interactive[stroke="#0891b2"]').first.wait_for(state="attached", timeout=8000)
            assert page.locator('.leaflet-overlay-pane path.leaflet-interactive[stroke="#7c3aed"]').count() == 0

            # 2. Coastwalk + National Trails -> Coastwalk colour (#7c3aed) is favoured
            page.goto(f"http://127.0.0.1:{port}/map/#cats=coastwalk,national-trails", wait_until="load")
            page.locator('.leaflet-overlay-pane path.leaflet-interactive[stroke="#7c3aed"]').first.wait_for(state="attached", timeout=8000)
            assert page.locator('.leaflet-overlay-pane path.leaflet-interactive[stroke="#0891b2"]').count() == 0

            # 3. Hills only -> Hill Day appears in Hills orange (#ea580c), Coastal Trail omitted
            page.goto(f"http://127.0.0.1:{port}/map/#cats=hills", wait_until="load")
            page.locator('.leaflet-overlay-pane path.leaflet-interactive[stroke="#ea580c"]').first.wait_for(state="attached", timeout=8000)
            assert page.locator('.leaflet-overlay-pane path.leaflet-interactive[stroke="#7c3aed"]').count() == 0
            assert page.locator('.leaflet-overlay-pane path.leaflet-interactive[stroke="#0891b2"]').count() == 0
            assert page_errors == []
        finally:
            ctx.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_map_loading_indicator_shown_during_fetch(browser, staging_server_url):
    """Issue #212: GeoJSON maps display a loading indicator while fetching routes and remove it once rendered."""
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        held_routes = []

        def handle_geojson(route):
            held_routes.append(route)

        page.route("**/generated/all_routes.geojson", handle_geojson)
        page.goto(f"{staging_server_url}/map/", wait_until="domcontentloaded")

        indicator = page.locator(".map-loading-indicator")
        indicator.wait_for(state="visible", timeout=8000)
        assert "Loading routes" in indicator.inner_text()
        assert len(held_routes) == 1

        for r in held_routes:
            r.continue_()
        indicator.wait_for(state="detached", timeout=8000)
        page.locator(".leaflet-overlay-pane path.leaflet-interactive").first.wait_for(state="attached", timeout=8000)
        assert page_errors == []
    finally:
        ctx.close()


def test_url_fragment_filters_on_lint_and_stats(browser, staging_server_url):
    """Issue #214: /maintenance/lint/ and /stats/ support URL fragment pre-filtering, live hash sync, and hashchange."""
    ctx, page, page_errors, _ = _new_page(browser)
    try:
        # 1. /maintenance/lint/ pre-filtered by #sev=warning
        page.goto(f"{staging_server_url}/maintenance/lint/#sev=warning", wait_until="load")
        warn_pill = page.locator('#lint-sev-filters .map-filter-pill[data-sev="warning"]')
        warn_pill.wait_for(state="visible", timeout=8000)
        assert "is-active" in (warn_pill.get_attribute("class") or "")

        # Clicking a rule pill appends &rule=... to the hash; typing in search appends &q=...
        first_rule = page.locator('#lint-rule-filters .map-filter-pill:not([data-rule="all"])').first
        rule_name = first_rule.get_attribute("data-rule")
        first_rule.click()
        assert page.evaluate("window.location.hash") == f"#sev=warning&rule={rule_name}"

        page.locator("#lint-search").fill("cove")
        assert page.evaluate("window.location.hash") == f"#sev=warning&rule={rule_name}&q=cove"

        # Clearing filters resets hash to ""
        page.locator('#lint-sev-filters .map-filter-pill[data-sev="all"]').click()
        page.locator('#lint-rule-filters .map-filter-pill[data-rule="all"]').click()
        page.locator("#lint-search").fill("")
        assert page.evaluate("window.location.hash") == ""

        # hashchange applies #rule=... dynamically
        page.evaluate(f"window.location.hash = '#rule={rule_name}'")
        page.wait_for_timeout(120)
        assert "is-active" in (first_rule.get_attribute("class") or "")

        # 2. /stats/ pre-selected via #metric=ascent_m
        page.goto(f"{staging_server_url}/stats/#metric=ascent_m", wait_until="load")
        ascent_btn = page.locator('.stats-chart-tabs button[data-metric="ascent_m"]')
        ascent_btn.wait_for(state="visible", timeout=8000)
        assert "is-active" in (ascent_btn.get_attribute("class") or "")
        assert "Ascent by year" in page.locator("#stats-chart-readout").inner_text()

        # Clicking Walks updates hash; clicking Distance (default) clears hash
        page.locator('.stats-chart-tabs button[data-metric="walks"]').click()
        assert page.evaluate("window.location.hash") == "#metric=walks"
        page.locator('.stats-chart-tabs button[data-metric="distance_mi"]').click()
        assert page.evaluate("window.location.hash") == ""
        assert page_errors == []
    finally:
        ctx.close()







