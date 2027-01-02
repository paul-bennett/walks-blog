"""Staging maintenance audit, update checks, and unified Site Lint engine."""

from __future__ import annotations

import collections
import json
import os
import re
import time
import urllib.request
from datetime import date as dt_date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import yaml

from .constants import (
    ASCENT_DISCREPANCY_MIN_M,
    ASCENT_DISCREPANCY_MIN_RATIO,
    DEFAULT_MAX_IMAGE_MB,
    DURATION_DISCREPANCY_MIN_MIN,
    DURATION_DISCREPANCY_MIN_RATIO,
    IMPLAUSIBLE_PACE_MAX_MPH,
    IMPLAUSIBLE_PACE_MIN_DIST_MI,
    IMPLAUSIBLE_PACE_MIN_DURATION_MIN,
    IMPLAUSIBLE_PACE_MIN_MPH,
    KM_PER_MILE,
    LINT_EXCERPT_MAX_LEN,
    LINT_TOOLTIP_MAX_ITEMS,
    MAINTENANCE_IGNORE_ALIASES,
)
from .tracks import _normalize_ferry_coords
from .utils import (
    duration_to_minutes,
    minutes_to_duration,
    parse_iso_duration_minutes,
    read_front_matter,
    should_ignore_maintenance,
    slugify,
)


def run_staging_maintenance(
    *,
    args,
    root: Path,
    theme_root: Path,
    gen_data: Path,
    hugo_cfg: Dict,
    posts: List[Dict],
    walks_data: Dict,
    places_index: Dict,
    all_route_features: List,
    routes_cached: int,
    routes_rebuilt: int,
    dobih_hills: Dict[int, Dict],
    dobih_version: str,
    lists_out: List[Dict],
    extra_ascents_cfg: Dict,
    known_category_slugs: set,
    distance_discrepancies: List,
    near_miss_report: List,
    location_warnings: List,
    track_privacy_events: List,
    missing_subtitle_posts: List,
    missing_track_posts: List,
    missing_walk_data_posts: List,
    unknown_category_posts: List,
) -> Optional[Dict]:
    """Run staging maintenance audit and Site Lint checks; write or remove maintenance.json."""
    # 6. Staging maintenance audit (software updates, data updates)
    lint_summary: Optional[Dict] = None
    if args.staging:
        def _http_get_text(url: str, headers: Optional[Dict[str, str]] = None) -> Optional[str]:
            try:
                req = urllib.request.Request(url, headers=headers or {"User-Agent": "pab-blog-maintenance/1.0"})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.read().decode("utf-8", errors="replace")
            except Exception:
                return None

        def _gh_latest_release(repo: str) -> Optional[str]:
            hdrs = {"User-Agent": "pab-blog-maintenance/1.0", "Accept": "application/vnd.github+json"}
            tok = os.environ.get("GITHUB_TOKEN") or ""
            if tok:
                hdrs["Authorization"] = f"Bearer {tok}"
            raw = _http_get_text(f"https://api.github.com/repos/{repo}/releases/latest", hdrs)
            if not raw:
                return None
            try:
                return json.loads(raw).get("tag_name")
            except Exception:
                return None

        def _norm_ver(v: Optional[str]) -> str:
            return re.sub(r"^[vV]", "", (v or "").strip())

        def _ver_tuple(v: str) -> Tuple[int, ...]:
            return tuple(int(x) for x in re.findall(r"\d+", v))

        deploy_yml = (root / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8") if (root / ".github" / "workflows" / "deploy.yml").exists() else ""
        baseof_path = root / "layouts" / "_default" / "baseof.html"
        if not baseof_path.exists():
            baseof_path = theme_root / "layouts" / "_default" / "baseof.html"
        baseof_html = baseof_path.read_text(encoding="utf-8") if baseof_path.exists() else ""

        m_hugo = re.search(r'hugo-version:\s*"([^"]+)"', deploy_yml)
        cur_hugo = m_hugo.group(1) if m_hugo else ""
        m_leaf = re.search(r"leaflet@([0-9.]+)/", baseof_html)
        cur_leaf = m_leaf.group(1) if m_leaf else ""
        m_chk = re.search(r"actions/checkout@[0-9a-f]+\s*#\s*(v[0-9.]+)", deploy_yml)
        cur_chk = m_chk.group(1) if m_chk else ""
        m_py_act = re.search(r"actions/setup-python@[0-9a-f]+\s*#\s*(v[0-9.]+)", deploy_yml)
        cur_py_act = m_py_act.group(1) if m_py_act else ""
        m_hugo_act = re.search(r"peaceiris/actions-hugo@[0-9a-f]+\s*#\s*(v[0-9.]+)", deploy_yml)
        cur_hugo_act = m_hugo_act.group(1) if m_hugo_act else ""

        sw_specs = [
            ("Hugo", cur_hugo, "gohugoio/hugo", "https://github.com/gohugoio/hugo/releases"),
            ("Leaflet", cur_leaf, "Leaflet/Leaflet", "https://leafletjs.com/download.html"),
            ("actions/checkout", cur_chk, "actions/checkout", "https://github.com/actions/checkout/releases"),
            ("actions/setup-python", cur_py_act, "actions/setup-python", "https://github.com/actions/setup-python/releases"),
            ("peaceiris/actions-hugo", cur_hugo_act, "peaceiris/actions-hugo", "https://github.com/peaceiris/actions-hugo/releases"),
        ]
        software_items = []
        sw_updates = 0
        for name, cur, gh_repo, url in sw_specs:
            latest = _gh_latest_release(gh_repo)
            status = "unknown"
            update_avail = False
            if cur and latest:
                c_t, l_t = _ver_tuple(_norm_ver(cur)), _ver_tuple(_norm_ver(latest))
                # For major-only pins like "v3", compare only as many segments as pinned
                cmp_len = min(len(c_t), len(l_t))
                if cmp_len and l_t[:cmp_len] > c_t[:cmp_len]:
                    status = "update"
                    update_avail = True
                    sw_updates += 1
                else:
                    status = "current"
            software_items.append({
                "name": name,
                "current": cur or "—",
                "latest": latest or "Unable to check",
                "status": status,
                "update_available": update_avail,
                "url": url,
            })

        # Check DoBIH latest version from hill-bagging.co.uk/dobih/downloads (best-effort)
        def _extract_dobih_version(html_text: str) -> Optional[str]:
            if not html_text:
                return None
            plain = re.sub(r"<[^>]+>", " ", html_text)
            plain = re.sub(r"\s+", " ", plain)
            m = re.search(r"current\s+version\b[^0-9]{0,40}\bv?(\d+\.\d+(?:\.\d+)?)\b", plain, re.I)
            if m:
                return m.group(1)
            m = re.search(r"\b(?:DoBIH|version)\s+v?(\d+\.\d+(?:\.\d+)?)\b", plain, re.I)
            if m:
                return m.group(1)
            return None

        dobih_latest = None
        for dobih_url in (
            "https://www.hill-bagging.co.uk/dobih/downloads",
            "https://www.hills-database.co.uk/downloads.html",
        ):
            dobih_html = _http_get_text(dobih_url)
            dobih_latest = _extract_dobih_version(dobih_html or "")
            if dobih_latest:
                break

        dobih_update = bool(dobih_version and dobih_latest and _ver_tuple(dobih_latest) > _ver_tuple(dobih_version))
        uncached_places = sum(1 for p in places_index.values() if p.get("lat") is None)
        data_items = [
            {
                "name": "Database of British & Irish Hills (DoBIH)",
                "current": f"v{dobih_version}" if dobih_version else "Not installed",
                "latest": f"v{dobih_latest}" if dobih_latest else "Check hill-bagging.co.uk",
                "status": "update" if dobih_update else ("current" if dobih_version and dobih_latest else "unknown"),
                "update_available": dobih_update,
                "notes": f"{len(dobih_hills):,} hills loaded; upgrade via tools/dobih-upgrade.py",
                "url": "https://www.hill-bagging.co.uk/dobih/downloads",
            },
            {
                "name": "Gazetteer cache (data/gazetteer.yaml)",
                "current": f"{len(places_index) - uncached_places:,} / {len(places_index):,} places geocoded",
                "latest": f"{len(places_index):,} places",
                "status": "update" if uncached_places > 0 else "current",
                "update_available": uncached_places > 0,
                "notes": f"{uncached_places:,} place(s) missing coordinates — run tools/prebuild.py --lookup-gazetteer" if uncached_places else "All walk places have cached coordinates",
                "url": "",
            },
            {
                "name": "Extra ascents (data/ascents_extra.yaml)",
                "current": f"{len(extra_ascents_cfg.get('ascents') or []):,} pre-blog ascents",
                "latest": "Manual",
                "status": "current",
                "update_available": False,
                "notes": "Hills bagged before the blog or without a walk post",
                "url": "",
            },
        ]
        data_updates = sum(1 for d in data_items if d["update_available"])

        missing_subtitle_posts.sort(key=lambda x: (x["date"], x["url"]), reverse=True)
        missing_track_posts.sort(key=lambda x: (x["date"], x["url"]), reverse=True)
        missing_walk_data_posts.sort(key=lambda x: (x["date"], x["url"]), reverse=True)
        unknown_category_posts.sort(key=lambda x: (x["date"], x["url"]), reverse=True)
        distance_discrepancies.sort(key=lambda x: (x["date"], x["abs_diff_mi"]), reverse=True)

        dobih_near_misses = []
        for entry in near_miss_report:
            for nm in entry["near_misses"]:
                if nm["reason"] == "elevation":
                    ele_str = f"{nm['track_ele_m']:.0f} m" if nm.get("track_ele_m") is not None else "?"
                    details = f"Elevation mismatch (track {ele_str} vs hill {nm['metres']:.0f} m)"
                else:
                    details = "25–100 m from summit"
                dobih_near_misses.append(
                    {
                        "date": entry["date"],
                        "post_title": entry["title"],
                        "post_url": entry["url"],
                        "rel_path": entry["rel_path"],
                        "hill_id": nm["id"],
                        "hill_name": nm["name"],
                        "metres": nm["metres"],
                        "classes": nm.get("classes") or [],
                        "dist_m": nm["dist_m"],
                        "reason": nm["reason"],
                        "track_ele_m": nm.get("track_ele_m"),
                        "details": details,
                    }
                )
        dobih_near_misses.sort(key=lambda x: (x["date"], -x["dist_m"]), reverse=True)

        # Broken internal links audit (staging-only)
        valid_paths: set = {
            "/", "/index.xml", "/sitemap.xml", "/robots.txt", "/sidebar.html",
            "/posts/", "/walks/", "/hills/", "/places/", "/map/", "/stats/",
            "/search/", "/archives/", "/categories/", "/tags/",
            "/maintenance/software/", "/maintenance/data/", "/maintenance/exports/", "/maintenance/drafts/",
            "/maintenance/future/", "/maintenance/uncategorised/",
            "/maintenance/missing-subtitles/", "/maintenance/missing-tracks/",
            "/maintenance/missing-walk-data/", "/maintenance/distance-discrepancies/",
            "/maintenance/near-misses/", "/maintenance/photo-map/", "/maintenance/broken-links/",
            "/maintenance/lint/",
        }

        def _add_valid(path_str: str) -> None:
            if not path_str:
                return
            p_norm = "/" + path_str.strip().lstrip("/")
            p_low = p_norm.lower()
            valid_paths.add(p_low)
            if p_low.endswith("/") and len(p_low) > 1:
                valid_paths.add(p_low[:-1])
            elif not p_low.endswith("/") and "." not in p_low.rsplit("/", 1)[-1]:
                valid_paths.add(p_low + "/")

        # Register post URLs, aliases, bundle files, and relref targets
        post_bundle_files: Dict[str, set] = {}
        relref_targets: set = set()
        for p in posts:
            _add_valid(p["url"])
            rel_p = p["rel_path"].strip("/")
            relref_targets.add(rel_p.lower())
            relref_targets.add(f"/{rel_p}".lower())
            relref_targets.add(f"{rel_p}/index.md".lower())
            relref_targets.add(f"/{rel_p}/index.md".lower())
            slug_part = p["url"].strip("/").split("/")[-1].lower()
            if slug_part:
                relref_targets.add(slug_part)
            bdir = root / "content" / p["rel_path"]
            bfiles: set = set()
            if bdir.is_dir():
                for bf in bdir.iterdir():
                    if bf.is_file():
                        bfiles.add(bf.name.lower())
                        _add_valid(f"{p['url'].rstrip('/')}/{bf.name}")
            post_bundle_files[p["url"]] = bfiles
            for c in p.get("categories") or []:
                cs = slugify(str(c))
                _add_valid(f"/categories/{cs}/")
                _add_valid(f"/categories/{cs}/index.xml")
            for t in p.get("tags") or []:
                ts = slugify(str(t))
                _add_valid(f"/tags/{ts}/")
                _add_valid(f"/tags/{ts}/index.xml")
            if p.get("date_ymd") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p["date_ymd"]):
                yy, mm, dd = p["date_ymd"].split("-")
                _add_valid(f"/{yy}/")
                _add_valid(f"/{yy}/{mm}/")
                _add_valid(f"/{yy}/{mm}/{dd}/")

        for cs in known_category_slugs:
            _add_valid(f"/categories/{cs}/")
            _add_valid(f"/categories/{cs}/index.xml")
        for pslug in places_index:
            _add_valid(f"/places/{pslug}/")
        for h in dobih_hills.values():
            if h.get("slug"):
                _add_valid(f"/hills/{h['slug']}/")
        for lslug in lists_out:
            _add_valid(f"/hills/{lslug['slug']}/")

        # Register standalone content pages & aliases (including posts' aliases)
        content_root = root / "content"
        if content_root.is_dir():
            for md_f in content_root.rglob("*.md"):
                try:
                    fm_c, _ = read_front_matter(md_f)
                except Exception:
                    continue
                for al in (fm_c.get("aliases") or []):
                    if isinstance(al, str) and al.strip():
                        _add_valid(al)
                if fm_c.get("url"):
                    _add_valid(str(fm_c["url"]))
                rel_md = md_f.relative_to(content_root).as_posix()
                if not rel_md.startswith("posts/"):
                    stem_path = rel_md[:-len("/_index.md")] if rel_md.endswith("/_index.md") else (
                        rel_md[:-len("/index.md")] if rel_md.endswith("/index.md") else (
                            "" if rel_md == "_index.md" else rel_md[:-3]
                        )
                    )
                    if stem_path:
                        _add_valid(f"/{stem_path}/")
                        relref_targets.add(stem_path.lower())
                        relref_targets.add(f"/{stem_path}".lower())
                        relref_targets.add(rel_md.lower())
                        relref_targets.add(f"/{rel_md}".lower())

        # Register static files (site static/ and theme static/)
        for st_dir in (root / "static", theme_root / "static"):
            if st_dir.is_dir():
                for sf in st_dir.rglob("*"):
                    if sf.is_file():
                        _add_valid("/" + sf.relative_to(st_dir).as_posix())

        _FENCE_RE = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
        _INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
        _RELREF_RE = re.compile(r"\{\{[<%]\s*(relref|ref)\s+[\"']([^\"']+)[\"']\s*[>%]\}\}")
        _MD_LINK_RE = re.compile(r"(!?)\[(?:\\.|[^\]\\])*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)")
        _HTML_LINK_RE = re.compile(r"<(a|img)\b[^>]*?\b(href|src)\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)

        def _is_external_or_skip(raw_u: str) -> bool:
            u = raw_u.strip()
            if not u or u.startswith("#") or u.startswith("//") or "{{" in u:
                return True
            low = u.lower()
            return low.startswith(("http://", "https://", "mailto:", "tel:", "javascript:", "data:"))

        _file_lines_cache: Dict[str, List[str]] = {}

        def _get_file_lines(md_path: Path) -> List[str]:
            key = str(md_path)
            if key not in _file_lines_cache:
                try:
                    _file_lines_cache[key] = md_path.read_text(encoding="utf-8", errors="replace").splitlines()
                except Exception:
                    _file_lines_cache[key] = []
            return _file_lines_cache[key]

        _frontmatter_yaml_cache: Dict[str, Any] = {}

        def _frontmatter_yaml_node(rel_path_str: str) -> Any:
            if rel_path_str not in _frontmatter_yaml_cache:
                lines = _get_file_lines(root / "content" / rel_path_str / "index.md")
                fm_end = _fm_end_line(lines)
                if fm_end <= 1:
                    _frontmatter_yaml_cache[rel_path_str] = None
                else:
                    source = "\n".join(lines[1 : fm_end - 1])
                    try:
                        _frontmatter_yaml_cache[rel_path_str] = yaml.compose(source)
                    except yaml.YAMLError:
                        _frontmatter_yaml_cache[rel_path_str] = None
            return _frontmatter_yaml_cache[rel_path_str]

        def _yaml_node_at_path(node: Any, path: Tuple[Union[str, int], ...]) -> Any:
            for part in path:
                if isinstance(node, yaml.MappingNode) and isinstance(part, str):
                    node = next(
                        (
                            value
                            for key, value in node.value
                            if isinstance(key, yaml.ScalarNode) and key.value == part
                        ),
                        None,
                    )
                elif isinstance(node, yaml.SequenceNode) and isinstance(part, int):
                    node = node.value[part] if 0 <= part < len(node.value) else None
                else:
                    return None
                if node is None:
                    return None
            return node

        def _first_yaml_scalar(node: Any) -> Any:
            if isinstance(node, yaml.ScalarNode):
                return node
            if isinstance(node, yaml.SequenceNode):
                for child in node.value:
                    scalar = _first_yaml_scalar(child)
                    if scalar is not None:
                        return scalar
            elif isinstance(node, yaml.MappingNode):
                for _, child in node.value:
                    scalar = _first_yaml_scalar(child)
                    if scalar is not None:
                        return scalar
            return None

        def _last_yaml_scalar(node: Any) -> Any:
            if isinstance(node, yaml.ScalarNode):
                return node
            children = (
                [child for _, child in node.value]
                if isinstance(node, yaml.MappingNode)
                else node.value if isinstance(node, yaml.SequenceNode) else []
            )
            for child in reversed(children):
                scalar = _last_yaml_scalar(child)
                if scalar is not None:
                    return scalar
            return None

        def _yaml_node_location(rel_path_str: str, node: Any) -> Optional[Tuple[int, List[int]]]:
            if node is None:
                return None
            node = _first_yaml_scalar(node) or node
            lines = _get_file_lines(root / "content" / rel_path_str / "index.md")
            line = node.start_mark.line + 2
            if not 1 <= line <= len(lines):
                return None

            start = node.start_mark.column
            end = node.end_mark.column
            if node.start_mark.line != node.end_mark.line:
                end = len(lines[line - 1])
            elif isinstance(node, yaml.ScalarNode) and node.style in ("'", '"'):
                start += 1
                end = max(start, end - 1)
            end = max(start, min(len(lines[line - 1]), end))
            return line, [start, end]

        def _frontmatter_missing_key_location(
            rel_path_str: str,
            path: Tuple[Union[str, int], ...],
        ) -> Optional[Tuple[int, List[int]]]:
            lines = _get_file_lines(root / "content" / rel_path_str / "index.md")
            if len(path) == 1:
                fm_end = _fm_end_line(lines)
                if fm_end > 1:
                    line = fm_end - 1 if not lines[fm_end - 2].strip() else fm_end
                    return line, [0, 0]

            parent = _yaml_node_at_path(_frontmatter_yaml_node(rel_path_str), path[:-1])
            if isinstance(parent, yaml.MappingNode) and parent.value:
                last_value = _last_yaml_scalar(parent.value[-1][1])
                location = _yaml_node_location(rel_path_str, last_value)
                if location:
                    line, span = location
                    return line, [span[1], span[1]]

            fm_end = _fm_end_line(lines)
            if fm_end > 1:
                line = fm_end - 1
                column = len(lines[line - 1])
            else:
                line = max(1, len(lines))
                column = len(lines[line - 1]) if lines else 0
            return line, [column, column]

        def _frontmatter_append_location(
            rel_path_str: str,
            path: Tuple[Union[str, int], ...],
        ) -> Optional[Tuple[int, List[int]]]:
            node = _yaml_node_at_path(_frontmatter_yaml_node(rel_path_str), path)
            if node is None:
                return None
            if isinstance(node, yaml.SequenceNode) and node.flow_style:
                line = node.end_mark.line + 2
                column = max(node.start_mark.column, node.end_mark.column - 1)
                return line, [column, column]
            scalar = _last_yaml_scalar(node)
            location = _yaml_node_location(rel_path_str, scalar)
            if location:
                line, span = location
                return line, [span[1], span[1]]
            return None

        def _fm_end_line(lines: List[str]) -> int:
            """Return 1-based line number of closing YAML front matter delimiter `---`, or 0."""
            if not lines or lines[0].strip() != "---":
                return 0
            for idx in range(1, len(lines)):
                if lines[idx].strip() == "---":
                    return idx + 1
            return 0

        def _clip_line_around(text: str, hl: Optional[List[int]], max_len: int = LINT_EXCERPT_MAX_LEN) -> Tuple[str, Optional[List[int]]]:
            if len(text) <= max_len:
                return text, hl
            if hl and len(hl) == 2:
                s, e = hl
                win_start = max(0, s - 45)
                win_end = min(len(text), max(e + 45, win_start + max_len))
                if win_end - win_start < max_len:
                    win_start = max(0, win_end - max_len)
                prefix = "…" if win_start > 0 else ""
                suffix = "…" if win_end < len(text) else ""
                clipped = prefix + text[win_start:win_end] + suffix
                shift = len(prefix) - win_start
                return clipped, [max(0, s + shift), min(len(clipped), e + shift)]
            return text[: max_len - 1] + "…", None

        def _build_source_context(
            rel_path_str: str,
            *,
            line_num: Optional[int] = None,
            match_text: Optional[str] = None,
            match_span: Optional[Tuple[int, int]] = None,
            frontmatter_path: Optional[Tuple[Union[str, int], ...]] = None,
            frontmatter_append_path: Optional[Tuple[Union[str, int], ...]] = None,
            frontmatter_key: Optional[str] = None,
            frontmatter_missing_key: Optional[Tuple[Union[str, int], ...]] = None,
            frontmatter_keys: Optional[List[str]] = None,
            search_in_fm_only: bool = False,
            search_in_body_only: bool = False,
            body_end: bool = False,
            context_lines: int = 2,
            hint: Optional[str] = None,
        ) -> Optional[Dict]:
            md_path = root / "content" / rel_path_str / "index.md"
            lines = _get_file_lines(md_path)
            if not lines:
                return None
            rel_file = f"content/{rel_path_str}/index.md"
            fm_end = _fm_end_line(lines)
            target_line: Optional[int] = line_num
            hl_span: Optional[List[int]] = None

            if target_line is not None and 1 <= target_line <= len(lines):
                if match_span is not None:
                    hl_span = [match_span[0], match_span[1]]
                elif match_text:
                    pos = lines[target_line - 1].find(match_text)
                    if pos >= 0:
                        hl_span = [pos, pos + len(match_text)]
            elif match_text:
                if search_in_fm_only and fm_end > 0:
                    search_lines = range(fm_end)
                elif search_in_body_only and fm_end > 0:
                    search_lines = range(fm_end, len(lines))
                else:
                    search_lines = range(len(lines))
                for idx in search_lines:
                    pos = lines[idx].find(match_text)
                    if pos >= 0:
                        target_line = idx + 1
                        hl_span = [pos, pos + len(match_text)]
                        break

            if target_line is None and frontmatter_path is not None:
                location = _yaml_node_location(
                    rel_path_str,
                    _yaml_node_at_path(_frontmatter_yaml_node(rel_path_str), frontmatter_path),
                )
                if location:
                    target_line, hl_span = location

            if target_line is None and frontmatter_append_path is not None:
                location = _frontmatter_append_location(rel_path_str, frontmatter_append_path)
                if location:
                    target_line, hl_span = location

            if target_line is None and frontmatter_key is not None:
                root_node = _frontmatter_yaml_node(rel_path_str)
                if isinstance(root_node, yaml.MappingNode):
                    key_node = next(
                        (
                            key
                            for key, _ in root_node.value
                            if isinstance(key, yaml.ScalarNode) and key.value == frontmatter_key
                        ),
                        None,
                    )
                    location = _yaml_node_location(rel_path_str, key_node)
                    if location:
                        target_line, hl_span = location

            if target_line is None and frontmatter_keys and fm_end > 1:
                for key in frontmatter_keys:
                    node = _yaml_node_at_path(_frontmatter_yaml_node(rel_path_str), (key,))
                    location = _yaml_node_location(rel_path_str, node)
                    if location:
                        target_line, hl_span = location
                        break

                    pat = re.compile(rf"^(\s*{re.escape(key)}\s*:)(.*)$")
                    for idx in range(1, fm_end - 1):
                        m = pat.match(lines[idx])
                        if m:
                            target_line = idx + 1
                            val_part = m.group(2).strip()
                            if val_part:
                                vpos = lines[idx].find(val_part, len(m.group(1)))
                                hl_span = [vpos, vpos + len(val_part)]
                            else:
                                hl_span = [0, len(lines[idx])]
                            break
                    if target_line is not None:
                        break

            if target_line is None and frontmatter_missing_key is not None:
                location = _frontmatter_missing_key_location(rel_path_str, frontmatter_missing_key)
                if location:
                    target_line, hl_span = location

            if target_line is None and body_end:
                target_line = max(1, len(lines))
                column = len(lines[target_line - 1]) if lines else 0
                hl_span = [column, column]

            if target_line is None:
                target_line = fm_end if fm_end > 0 else 1
                ln_txt = lines[target_line - 1]
                hl_span = [0, len(ln_txt)] if ln_txt else None

            if hl_span is None:
                ln_txt = lines[target_line - 1]
                stripped = ln_txt.strip()
                if stripped:
                    p0 = ln_txt.find(stripped)
                    hl_span = [p0, p0 + len(stripped)]

            lo = max(1, target_line - context_lines)
            hi = min(len(lines), target_line + context_lines)
            excerpt: List[Dict] = []
            for ln in range(lo, hi + 1):
                raw_t = lines[ln - 1]
                if ln == target_line:
                    t_clipped, hl_clipped = _clip_line_around(raw_t, hl_span)
                    row: Dict = {"n": ln, "t": t_clipped}
                    if hl_clipped:
                        row["hl"] = hl_clipped
                    if hl_span is not None:
                        row["hl_source"] = list(hl_span)
                    excerpt.append(row)
                else:
                    t_clipped, _ = _clip_line_around(raw_t, None)
                    excerpt.append({"n": ln, "t": t_clipped})

            ctx: Dict = {"file": rel_file, "line": target_line, "lines": excerpt}
            if hint:
                ctx["hint"] = hint
            return ctx

        def _blank_preserve_newlines(m: re.Match) -> str:
            return re.sub(r"[^\n]", " ", m.group(0))

        broken_links: List[Dict] = []
        seen_broken: set = set()

        for p in posts:
            if p["unpublished"]:
                continue
            md_path = root / "content" / p["rel_path"] / "index.md"
            if not md_path.is_file():
                continue
            try:
                fm_p, body_p = read_front_matter(md_path)
            except Exception:
                continue
            if should_ignore_maintenance(fm_p, "broken-links"):
                continue

            raw_lines = _get_file_lines(md_path)
            fm_end_ln = _fm_end_line(raw_lines)
            # Determine exact 1-based line number where body_p begins in index.md
            raw_full = "\n".join(raw_lines)
            body_start_line = fm_end_ln + 1 if fm_end_ln > 0 else 1
            if body_p and fm_end_ln > 0:
                after_fm_idx = sum(len(raw_lines[i]) + 1 for i in range(fm_end_ln))
                b_pos = raw_full.find(body_p[:60], after_fm_idx)
                if b_pos >= 0:
                    body_start_line = raw_full.count("\n", 0, b_pos) + 1

            cleaned = _INLINE_CODE_RE.sub(_blank_preserve_newlines, _FENCE_RE.sub(_blank_preserve_newlines, body_p or ""))
            bfiles = post_bundle_files.get(p["url"], set())

            def _record_broken(kind: str, target: str, match_offset: int) -> None:
                key = (p["url"], target)
                if key in seen_broken:
                    return
                seen_broken.add(key)
                ln_num = body_start_line + cleaned.count("\n", 0, match_offset)
                match_start = cleaned.find(target, match_offset)
                line_start = cleaned.rfind("\n", 0, match_offset) + 1
                src = _build_source_context(
                    p["rel_path"],
                    line_num=ln_num,
                    match_span=(
                        (match_start - line_start, match_start - line_start + len(target))
                        if match_start >= 0
                        else None
                    ),
                    match_text=target if match_start < 0 else None,
                    hint=f"Broken {kind}: {target}",
                )
                entry: Dict = {
                    "date": p["date_ymd"],
                    "post_title": p["title"],
                    "post_url": p["url"],
                    "rel_path": p["rel_path"],
                    "kind": kind,
                    "target": target,
                }
                if src:
                    entry["source"] = src
                broken_links.append(entry)

            # 1. Hugo relref / ref shortcodes
            for m in _RELREF_RE.finditer(cleaned):
                raw_t = m.group(2).strip()
                t_no_frag = raw_t.split("#", 1)[0].split("?", 1)[0].strip()
                if not t_no_frag:
                    continue
                t_low = urllib.parse.unquote(t_no_frag).strip("/").lower()
                if (
                    t_low not in relref_targets
                    and f"/{t_low}" not in relref_targets
                    and f"posts/{t_low}" not in relref_targets
                ):
                    _record_broken("relref", raw_t, m.start(2))

            # 2. Markdown links & images
            candidates: List[Tuple[str, str, int]] = []
            for m in _MD_LINK_RE.finditer(cleaned):
                kind = "image" if m.group(1) == "!" else "link"
                candidates.append((kind, m.group(2).strip(), m.start(2)))

            # 3. HTML <a href> & <img src>
            for m in _HTML_LINK_RE.finditer(cleaned):
                kind = "image" if m.group(1).lower() == "img" else "link"
                candidates.append((kind, m.group(3).strip(), m.start(3)))

            for kind, raw_u, offset in candidates:
                if _is_external_or_skip(raw_u):
                    continue
                u_clean = urllib.parse.unquote(raw_u.split("#", 1)[0].split("?", 1)[0].strip())
                if not u_clean:
                    continue
                if u_clean.startswith("/"):
                    if u_clean.lower() not in valid_paths:
                        _record_broken(kind, raw_u, offset)
                else:
                    # Relative to page bundle or post URL
                    rel_norm = u_clean[2:] if u_clean.startswith("./") else u_clean
                    if rel_norm.lower() in bfiles:
                        continue
                    joined = urllib.parse.urljoin(p["url"].rstrip("/") + "/", u_clean)
                    if joined.lower() not in valid_paths:
                        _record_broken(kind, raw_u, offset)

        broken_links.sort(key=lambda x: (x["date"], x["post_url"], x["target"]), reverse=True)

        # Attach source context excerpts to all other staging maintenance lists
        for item in distance_discrepancies:
            src = _build_source_context(
                item["rel_path"],
                frontmatter_keys=["distance_mi", "distance_km", "walk_legs"],
                hint=f"Front matter {item['front_matter_mi']:.2f} mi vs track {item['track_mi']:.2f} mi",
            )
            if src:
                item["source"] = src

        for item in missing_subtitle_posts:
            root_node = _frontmatter_yaml_node(item["rel_path"])
            legs_node = _yaml_node_at_path(root_node, ("walk_legs",))
            missing_leg_path = None
            if isinstance(legs_node, yaml.SequenceNode):
                for leg_index, _ in enumerate(legs_node.value):
                    subtitle_node = _yaml_node_at_path(root_node, ("walk_legs", leg_index, "subtitle"))
                    if not isinstance(subtitle_node, yaml.ScalarNode) or not str(subtitle_node.value).strip():
                        missing_leg_path = ("walk_legs", leg_index, "subtitle")
                        break
            if missing_leg_path is not None:
                src = _build_source_context(
                    item["rel_path"],
                    frontmatter_path=missing_leg_path
                    if _yaml_node_at_path(root_node, missing_leg_path) is not None
                    else None,
                    frontmatter_missing_key=missing_leg_path
                    if _yaml_node_at_path(root_node, missing_leg_path) is None
                    else None,
                    hint=item.get("note") or "Missing walk-leg subtitle",
                )
            else:
                subtitle_node = _yaml_node_at_path(root_node, ("subtitle",))
                src = _build_source_context(
                    item["rel_path"],
                    frontmatter_path=("subtitle",) if subtitle_node is not None else None,
                    frontmatter_missing_key=("subtitle",) if subtitle_node is None else None,
                    hint=item.get("note") or "Missing subtitle",
                )
            if src:
                item["source"] = src

        for item in missing_track_posts:
            src = _build_source_context(
                item["rel_path"],
                frontmatter_keys=["title"],
                hint="No .gpx or .fit track file in page bundle",
            )
            if src:
                item["source"] = src

        for item in missing_walk_data_posts:
            miss_str = ", ".join(item.get("missing") or [])
            missing_key = {
                "distance": "distance_mi",
                "ascent": "ascent_m",
                "duration": "duration",
                "moving_duration": "moving_duration",
                "elapsed_duration": "elapsed_duration",
            }.get((item.get("missing") or [""])[0])
            src = _build_source_context(
                item["rel_path"],
                frontmatter_missing_key=(missing_key,) if missing_key else None,
                hint=f"Missing front matter: {miss_str}" if miss_str else "Missing walk data",
            )
            if src:
                item["source"] = src

        for item in unknown_category_posts:
            unk = (item.get("unknown_categories") or [""])[0]
            category_index = next(
                (
                    index
                    for index, category in enumerate(item.get("categories") or [])
                    if str(category) == unk
                ),
                None,
            )
            src = _build_source_context(
                item["rel_path"],
                frontmatter_path=("categories", category_index) if category_index is not None else None,
                match_text=(unk or None) if category_index is None else None,
                frontmatter_keys=["categories"],
                search_in_fm_only=True,
                hint=f"Unknown category: {unk}" if unk else "Unknown category",
            )
            if src:
                item["source"] = src

        for item in dobih_near_misses:
            root_node = _frontmatter_yaml_node(item["rel_path"])
            hills_node = _yaml_node_at_path(root_node, ("hills",))
            src = _build_source_context(
                item["rel_path"],
                frontmatter_append_path=("hills",) if hills_node is not None else None,
                frontmatter_missing_key=("hills",) if hills_node is None else None,
                hint=f"Near miss: {item['hill_name']} (DoBIH #{item['hill_id']}, {item['dist_m']} m)",
            )
            if src:
                item["source"] = src

        # Unified per-post Site Lint aggregation (/maintenance/lint/)
        LINT_RULES = {
            "broken-links": {"severity": "error", "label": "Broken link"},
            "unknown-category": {"severity": "error", "label": "Unknown category"},
            "uncategorised": {"severity": "error", "label": "Uncategorised"},
            "unknown-frontmatter-key": {"severity": "error", "label": "Unknown front-matter key"},
            "invalid-frontmatter-type": {"severity": "error", "label": "Invalid front-matter type"},
            "invalid-ferry-spec": {"severity": "error", "label": "Invalid ferry spec"},
            "duplicate-permalink": {"severity": "error", "label": "Duplicate permalink"},
            "duplicate-tags": {"severity": "error", "label": "Duplicate tag"},
            "distance-discrepancy": {"severity": "warning", "label": "Distance discrepancy"},
            "ascent-discrepancy": {"severity": "warning", "label": "Ascent discrepancy"},
            "duration-discrepancy": {"severity": "warning", "label": "Duration discrepancy"},
            "implausible-walk-stats": {"severity": "warning", "label": "Implausible walk stats"},
            "missing-walk-data": {"severity": "warning", "label": "Missing walk data"},
            "missing-subtitle": {"severity": "warning", "label": "Missing subtitle"},
            "location-warning": {"severity": "warning", "label": "Location warning"},
            "invalid-maintenance-ignore": {"severity": "warning", "label": "Unknown ignore rule"},
            "legacy-self-links": {"severity": "warning", "label": "Legacy self-link"},
            "missing-track": {"severity": "info", "label": "Missing track"},
            "near-misses": {"severity": "info", "label": "DoBIH near miss"},
            "unused-bundle-file": {"severity": "info", "label": "Unused bundle image"},
            "missing-image-alt": {"severity": "info", "label": "Missing image alt"},
            "oversized-image": {"severity": "info", "label": "Oversized image"},
        }
        posts_by_url = {p["url"]: p for p in posts}
        posts_by_rel = {p["rel_path"]: p for p in posts}
        lint_bucket: Dict[str, List[Dict]] = collections.defaultdict(list)

        def _add_lint_diag(
            post_url: str,
            rule: str,
            message: str,
            *,
            source: Optional[Dict] = None,
            fix: Optional[str] = None,
            fix_snippet: Optional[str] = None,
            diagnostic_code: Optional[str] = None,
        ) -> None:
            meta = LINT_RULES[rule]
            line_num = 1
            hl = None
            if source:
                line_num = int(source.get("line") or 1)
                for row in source.get("lines") or []:
                    if int(row.get("n") or 0) == line_num and row.get("hl"):
                        hl = row["hl"]
                        diag_source_hl = row.get("hl_source", hl)
                        break
                else:
                    diag_source_hl = None
            else:
                diag_source_hl = None
            diag: Dict = {
                "rule": rule,
                "severity": meta["severity"],
                "label": meta["label"],
                "line": line_num,
                "message": message,
            }
            if diagnostic_code:
                diag["diagnostic_code"] = diagnostic_code         
            if hl:
                diag["hl"] = hl
                diag["hl_source"] = diag_source_hl
            if fix:
                diag["fix"] = fix
            if fix_snippet:
                diag["fix_snippet"] = fix_snippet
            bucket_key = None
            if source and isinstance(source.get("file"), str):
                sf = source["file"]
                if sf.startswith("content/") and sf.endswith("/index.md"):
                    cand = sf[len("content/") : -len("/index.md")]
                    if cand in posts_by_rel:
                        bucket_key = cand
            if bucket_key is None:
                if post_url in posts_by_rel:
                    bucket_key = post_url
                elif post_url in posts_by_url:
                    bucket_key = posts_by_url[post_url]["rel_path"]
            if bucket_key is None:
                return
            lint_bucket[bucket_key].append(diag)

        for item in broken_links:
            _add_lint_diag(
                item["post_url"],
                "broken-links",
                f"Dead internal {item['kind']}: `{item['target']}`",
                source=item.get("source"),
                fix="Fix the target path or add `maintenance_ignore: [broken-links]`",
            )

        for item in unknown_category_posts:
            unks = item.get("unknown_categories") or []
            _add_lint_diag(
                item["url"],
                "unknown-category",
                f"Unknown categor{'y' if len(unks) == 1 else 'ies'}: {', '.join(unks)}",
                source=item.get("source"),
                fix="Add to `data/taxonomy_tree.yaml` or fix the category name",
            )

        for p in posts:
            if p["unpublished"] or p["categories"]:
                continue
            md_path = root / "content" / p["rel_path"] / "index.md"
            if not md_path.is_file():
                continue
            try:
                fm_u, _ = read_front_matter(md_path)
            except Exception:
                continue
            if should_ignore_maintenance(fm_u, "uncategorised"):
                continue
            src_u = _build_source_context(
                p["rel_path"],
                frontmatter_missing_key=("categories",),
                hint="Post has no categories assigned",
            )
            _add_lint_diag(
                p["url"],
                "uncategorised",
                "Post has no assigned categories",
                source=src_u,
                fix="Add `categories: [...]` or `maintenance_ignore: [uncategorised]`",
            )

        for item in distance_discrepancies:
            sign = "+" if item["diff_mi"] > 0 else ""
            _add_lint_diag(
                item["post_url"],
                "distance-discrepancy",
                f"Front matter {item['front_matter_mi']:.2f} mi vs track {item['track_mi']:.2f} mi ({sign}{item['diff_mi']:.2f} mi / {item['pct_diff']:.0f}%)",
                source=item.get("source"),
                fix="Update `distance_mi`/`distance_km` or add `maintenance_ignore: [distance-discrepancy]`",
            )

        for item in missing_walk_data_posts:
            miss = ", ".join(item.get("missing") or [])
            _add_lint_diag(
                item["url"],
                "missing-walk-data",
                f"Missing walk front matter: {miss}",
                source=item.get("source"),
                fix="Add missing distance/ascent/duration fields or `maintenance_ignore: [missing-walk-data]`",
            )

        for item in missing_subtitle_posts:
            _add_lint_diag(
                item["url"],
                "missing-subtitle",
                item.get("note") or "Walk post is missing a `subtitle`",
                source=item.get("source"),
                fix="Add `subtitle: ...` or `maintenance_ignore: [missing-subtitle]`",
            )

        for w in location_warnings:
            pu = w.get("post_url")
            if pu and pu in posts_by_url:
                p_ref = posts_by_url[pu]
                root_node = _frontmatter_yaml_node(p_ref["rel_path"])
                strip_location_node = _yaml_node_at_path(root_node, ("strip_location",))
                src_w = _build_source_context(
                    p_ref["rel_path"],
                    match_text=w.get("file"),
                    frontmatter_path=("strip_location",) if strip_location_node is not None else None,
                    frontmatter_missing_key=("strip_location",) if strip_location_node is None else None,
                    search_in_body_only=True,
                    hint=f"Photo {w.get('file')} is {w.get('distance_m')} m from {w.get('zone')}",
                )
                _add_lint_diag(
                    pu,
                    "location-warning",
                    f"Photo `{w.get('file')}` is {w.get('distance_m')} m from exclusion zone ({w.get('zone')})",
                    source=src_w,
                    fix="Set `strip_location: true` or add `maintenance_ignore: [location-warning]`",
                )

        for ev in track_privacy_events:
            if ev.get("action") != "warn":
                continue
            pu = ev.get("post_url")
            if pu and pu in posts_by_url:
                p_ref = posts_by_url[pu]
                root_node = _frontmatter_yaml_node(p_ref["rel_path"])
                strip_location_node = _yaml_node_at_path(root_node, ("strip_location",))
                src_t = _build_source_context(
                    p_ref["rel_path"],
                    frontmatter_path=("strip_location",) if strip_location_node is not None else None,
                    frontmatter_missing_key=("strip_location",) if strip_location_node is None else None,
                    hint=f"Track `{ev.get('file')}`: {ev.get('details')}",
                )
                _add_lint_diag(
                    pu,
                    "location-warning",
                    f"Track `{ev.get('file')}`: {ev.get('details')}",
                    source=src_t,
                    fix="Trim track, set `strip_location: true`, or add `maintenance_ignore: [location-warning]`",
                )

        for item in missing_track_posts:
            _add_lint_diag(
                item["url"],
                "missing-track",
                "Walk post has no `.gpx` or `.fit` track file in its bundle",
                source=item.get("source"),
                fix="Add a `.gpx`/`.fit` track or `maintenance_ignore: [missing-track]`",
            )

        near_miss_index: Dict[str, int] = collections.defaultdict(int)

        for item in dobih_near_misses:
            index = near_miss_index[item["rel_path"]]
            near_miss_index[item["rel_path"]] += 1

            _add_lint_diag(
                item["post_url"],
                "near-misses",
                f"Passed {item['dist_m']} m from {item['hill_name']} ({item['metres']} m, DoBIH #{item['hill_id']} — {item['details']})",
                source=item.get("source"),
                diagnostic_code=f"near-misses--{item['hill_id']}--{index}",
                fix=f"Claim summit with `hills: [{item['hill_id']}]`, ignore with `hills_ignored: [{item['hill_id']}]`, or dismiss all with `maintenance_ignore: [near-misses]`",
                fix_snippet=f"hills: [{item['hill_id']}]",
            )

        # Extended Site Lint rules (schema/types, walk sanity, media hygiene, legacy self-links)
        lint_cfg = (hugo_cfg.get("params") or {}).get("lint") or {}
        extra_fm_keys = {str(k).strip() for k in (lint_cfg.get("extraKeys") or []) if str(k).strip()}
        KNOWN_FM_KEYS = {
            # Standard Hugo keys
            "title", "date", "lastmod", "publishDate", "expiryDate", "draft",
            "slug", "url", "aliases", "summary", "description", "keywords",
            "weight", "type", "layout", "outputs", "build", "resources",
            "params", "markup", "series", "categories", "tags",
            # walks-blog keys
            "author", "subtitle", "start", "end", "via", "distance_mi", "distance_km",
            "ascent_m", "duration", "moving_duration", "elapsed_duration",
            "walk_legs", "walks", "branch", "branches", "walk_nav", "hills", "hills_ignored", "hill_dates", "hills_reviewed", "ferries", "tracks",
            "lat", "lon", "colour", "map_colour", "track_colour", "color", "map_color", "track_color",
            "show_map", "strip_location", "unpublished", "maintenance_ignore",
            "mt_id", "source", "approximate",
        } | extra_fm_keys
        LIST_FM_KEYS = {"categories", "tags", "hills", "hills_ignored", "aliases", "ferries", "tracks", "walk_legs", "walks", "series", "keywords"}
        NUM_FM_KEYS = {"distance_mi", "distance_km", "ascent_m", "lat", "lon", "mt_id", "weight"}
        DUR_FM_KEYS = {"duration", "moving_duration", "elapsed_duration"}
        ALL_IGNORE_TOKENS = {"all", "*"} | {tok for al in MAINTENANCE_IGNORE_ALIASES.values() for tok in al}
        IMG_BUNDLE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".avif"}
        max_img_mb = float(lint_cfg.get("maxImageMB") or DEFAULT_MAX_IMAGE_MB)
        max_img_bytes = int(max_img_mb * 1024 * 1024)

        legacy_hosts: set = set()
        for h in (lint_cfg.get("legacyHosts") or []):
            hs = str(h).strip().lower()
            if hs:
                legacy_hosts.add(hs)
        prelaunch_host = str(((hugo_cfg.get("params") or {}).get("prelaunch") or {}).get("host") or "").strip().lower()
        if prelaunch_host:
            legacy_hosts.add(prelaunch_host)
        base_url_host = urllib.parse.urlparse(str(hugo_cfg.get("baseURL") or "")).netloc.lower()
        if base_url_host and base_url_host not in ("example.org", "localhost", "127.0.0.1"):
            legacy_hosts.add(base_url_host)

        _MD_IMG_FULL_RE = re.compile(r"!\[((?:\\.|[^\]\\])*)\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)")
        _HTML_IMG_TAG_RE = re.compile(r"<img\b([^>]*)>", re.IGNORECASE)
        _ATTR_SRC_RE = re.compile(r'\bsrc\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
        _ATTR_ALT_RE = re.compile(r'\balt\s*=\s*["\']([^"\']*)["\']', re.IGNORECASE)
        _GALLERY_SC_RE = re.compile(r"\{\{[<%]\s*gallery\b([^>%]*)([>%])\}\}", re.IGNORECASE)
        _ABS_HTTP_RE = re.compile(r"https?://([A-Za-z0-9.-]+)(/[^\s)\"'<>]*)?", re.IGNORECASE)

        def _norm_alt_token(s: str) -> str:
            s = s.strip()
            if s.startswith("[") and s.endswith("]"):
                s = s[1:-1].strip()
            return re.sub(r"[\s._-]+", "", s).lower()

        def _is_missing_or_filename_alt(alt: str, src: str) -> bool:
            a_norm = _norm_alt_token(alt)
            if not a_norm:
                return True
            fname = urllib.parse.unquote(Path(src.split("?", 1)[0].split("#", 1)[0]).name)
            fstem = Path(fname).stem
            return a_norm in (_norm_alt_token(fname), _norm_alt_token(fstem))

        # Duplicate permalink check
        url_groups: Dict[str, List[Dict]] = collections.defaultdict(list)
        for p in posts:
            if not p["unpublished"]:
                url_groups[p["url"].lower()].append(p)
        for _u_low, grp in url_groups.items():
            if len(grp) > 1:
                others_str = ", ".join(f"`content/{g['rel_path']}/index.md`" for g in grp)
                for p in grp:
                    md_path = root / "content" / p["rel_path"] / "index.md"
                    fm_d = read_front_matter(md_path)[0] if md_path.is_file() else {}
                    if should_ignore_maintenance(fm_d, "duplicate-permalink"):
                        continue
                    src_d = _build_source_context(p["rel_path"], frontmatter_keys=["slug", "url", "title"])
                    _add_lint_diag(
                        p["url"],
                        "duplicate-permalink",
                        f"Duplicate permalink `{p['url']}` shared by: {others_str}",
                        source=src_d,
                        fix="Give one post a unique `slug`",
                    )

        for p in posts:
            if p["unpublished"]:
                continue
            md_path = root / "content" / p["rel_path"] / "index.md"
            if not md_path.is_file():
                continue
            try:
                fm_p, body_p = read_front_matter(md_path)
            except Exception:
                continue

            raw_lines = _get_file_lines(md_path)
            fm_end_ln = _fm_end_line(raw_lines)
            raw_full = "\n".join(raw_lines)
            body_start_line = fm_end_ln + 1 if fm_end_ln > 0 else 1
            if body_p and fm_end_ln > 0:
                after_fm_idx = sum(len(raw_lines[i]) + 1 for i in range(fm_end_ln))
                b_pos = raw_full.find(body_p[:60], after_fm_idx)
                if b_pos >= 0:
                    body_start_line = raw_full.count("\n", 0, b_pos) + 1
            cleaned_body = _INLINE_CODE_RE.sub(_blank_preserve_newlines, _FENCE_RE.sub(_blank_preserve_newlines, body_p or ""))

            # 1. unknown-frontmatter-key
            if not should_ignore_maintenance(fm_p, "unknown-frontmatter-key"):
                for k in fm_p.keys():
                    if str(k) not in KNOWN_FM_KEYS:
                        src_k = _build_source_context(
                            p["rel_path"],
                            frontmatter_key=str(k),
                            search_in_fm_only=True,
                        )
                        _add_lint_diag(
                            p["url"],
                            "unknown-frontmatter-key",
                            f"Unknown front-matter key `{k}`",
                            source=src_k,
                            fix=f"Fix typo or add `{k}` to `[params.lint] extraKeys` in `hugo.toml`",
                        )

            # 2. invalid-frontmatter-type
            if not should_ignore_maintenance(fm_p, "invalid-frontmatter-type"):
                for k in LIST_FM_KEYS:
                    if k in fm_p and fm_p[k] is not None and not isinstance(fm_p[k], list):
                        src_t = _build_source_context(p["rel_path"], frontmatter_keys=[k], search_in_fm_only=True)
                        _add_lint_diag(
                            p["url"],
                            "invalid-frontmatter-type",
                            f"`{k}` should be a YAML list, not `{type(fm_p[k]).__name__}`",
                            source=src_t,
                            fix=f"Change `{k}` to a list, e.g. `{k}: [{fm_p[k]}]`",
                        )
                for k in NUM_FM_KEYS:
                    if k in fm_p and fm_p[k] is not None:
                        v = fm_p[k]
                        if isinstance(v, bool) or not isinstance(v, (int, float)):
                            src_t = _build_source_context(p["rel_path"], frontmatter_keys=[k], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "invalid-frontmatter-type",
                                f"`{k}` should be a number, got `{v!r}`",
                                source=src_t,
                                fix=f"Use a plain numeric value for `{k}` (without units or quotes)",
                            )
                for k in DUR_FM_KEYS:
                    if k in fm_p and fm_p[k] is not None and str(fm_p[k]).strip() != "":
                        if parse_iso_duration_minutes(fm_p[k]) <= 0:
                            src_t = _build_source_context(p["rel_path"], frontmatter_keys=[k], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "invalid-frontmatter-type",
                                f"`{k}` value `{fm_p[k]}` is not a valid modified ISO 8601 duration",
                                source=src_t,
                                fix=f"Use modified ISO 8601 duration (optional `P`/`T`, `d`/`h`/`m`/`s`), e.g. `{k}: 3h 45m` or `{k}: 9m 53s`",
                            )
                if "date" not in fm_p or not fm_p.get("date"):
                    src_t = _build_source_context(
                        p["rel_path"],
                        frontmatter_missing_key=("date",),
                        search_in_fm_only=True,
                    )
                    _add_lint_diag(p["url"], "invalid-frontmatter-type", "Missing `date` in front matter", source=src_t)
                else:
                    d_raw = fm_p["date"]
                    if not isinstance(d_raw, (datetime, dt_date)):
                        try:
                            datetime.fromisoformat(str(d_raw).replace("Z", "+00:00"))
                        except ValueError:
                            src_t = _build_source_context(p["rel_path"], frontmatter_keys=["date"], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "invalid-frontmatter-type",
                                f"Invalid ISO-8601 `date`: `{d_raw}`",
                                source=src_t,
                                fix="Use ISO-8601 format, e.g. `date: '2025-05-01T17:00:00Z'`",
                            )
                if isinstance(fm_p.get("hills"), list):
                    for hill_index, hval in enumerate(fm_p["hills"]):
                        try:
                            hid = int(hval)
                        except (TypeError, ValueError):
                            src_t = _build_source_context(
                                p["rel_path"],
                                frontmatter_path=("hills", hill_index),
                                search_in_fm_only=True,
                            )
                            _add_lint_diag(
                                p["url"],
                                "invalid-frontmatter-type",
                                f"Non-integer DoBIH hill ID in `hills`: `{hval}`",
                                source=src_t,
                                fix="Use integer DoBIH hill numbers in `hills: [...]`",
                            )
                            continue
                        if dobih_hills and hid not in dobih_hills:
                            src_t = _build_source_context(
                                p["rel_path"],
                                frontmatter_path=("hills", hill_index),
                                search_in_fm_only=True,
                            )
                            _add_lint_diag(
                                p["url"],
                                "invalid-frontmatter-type",
                                f"DoBIH hill ID `{hid}` not found in loaded DoBIH database",
                                source=src_t,
                                fix="Verify the DoBIH hill number on hill-bagging.co.uk",
                            )

            # 3. invalid-maintenance-ignore
            if not should_ignore_maintenance(fm_p, "invalid-maintenance-ignore") and fm_p.get("maintenance_ignore"):
                raw_ig = fm_p.get("maintenance_ignore")
                if raw_ig is not True:
                    ig_items = [raw_ig] if isinstance(raw_ig, str) else (list(raw_ig) if isinstance(raw_ig, list) else [])
                    for ignore_index, tok in enumerate(ig_items):
                        norm_tok = str(tok).strip().lower().replace("_", "-")
                        if norm_tok and norm_tok not in ALL_IGNORE_TOKENS:
                            src_ig = _build_source_context(
                                p["rel_path"],
                                frontmatter_path=("maintenance_ignore", ignore_index)
                                if isinstance(raw_ig, list)
                                else ("maintenance_ignore",),
                                search_in_fm_only=True,
                            )
                            _add_lint_diag(
                                p["url"],
                                "invalid-maintenance-ignore",
                                f"Unrecognised rule `{tok}` in `maintenance_ignore`",
                                source=src_ig,
                                fix="Check the rule name spelling (e.g. `broken-links`, `missing-subtitle`)",
                            )

            # 4. invalid-ferry-spec
            if not should_ignore_maintenance(fm_p, "invalid-ferry-spec") and isinstance(fm_p.get("ferries"), list):
                for fi, fspec in enumerate(fm_p["ferries"]):
                    if not isinstance(fspec, dict):
                        src_f = _build_source_context(
                            p["rel_path"],
                            frontmatter_path=("ferries", fi),
                            search_in_fm_only=True,
                        )
                        _add_lint_diag(p["url"], "invalid-ferry-spec", f"`ferries[{fi}]` must be a mapping", source=src_f)
                        continue
                    has_sel = any(fspec.get(k) is not None for k in ("gap", "segment", "start_km", "coords"))
                    if not has_sel:
                        src_f = _build_source_context(
                            p["rel_path"],
                            frontmatter_path=("ferries", fi, "name")
                            if fspec.get("name")
                            else ("ferries", fi),
                            search_in_fm_only=True,
                        )
                        _add_lint_diag(
                            p["url"],
                            "invalid-ferry-spec",
                            f"Ferry entry `{fspec.get('name') or fi}` needs `gap`, `segment`, `start_km`/`end_km`, or `coords`",
                            source=src_f,
                        )
                    if fspec.get("start_km") is not None or fspec.get("end_km") is not None:
                        invalid_field = None
                        try:
                            sk = float(fspec.get("start_km"))
                        except (TypeError, ValueError):
                            invalid_field = "start_km"
                        else:
                            try:
                                ek = float(fspec.get("end_km"))
                            except (TypeError, ValueError):
                                invalid_field = "end_km"
                            else:
                                if sk < 0:
                                    invalid_field = "start_km"
                                elif ek <= sk:
                                    invalid_field = "end_km"
                        if invalid_field is not None:
                            src_f = _build_source_context(
                                p["rel_path"],
                                frontmatter_path=("ferries", fi, invalid_field),
                                search_in_fm_only=True,
                            )
                            _add_lint_diag(
                                p["url"],
                                "invalid-ferry-spec",
                                f"Invalid ferry `start_km`/`end_km`: {fspec.get('start_km')} → {fspec.get('end_km')}",
                                source=src_f,
                                fix="Ensure `0 <= start_km < end_km`",
                            )
                    if fspec.get("coords") is not None and len(_normalize_ferry_coords(fspec.get("coords"))) < 2:
                        src_f = _build_source_context(
                            p["rel_path"],
                            frontmatter_path=("ferries", fi, "coords"),
                            search_in_fm_only=True,
                        )
                        _add_lint_diag(
                            p["url"],
                            "invalid-ferry-spec",
                            "Ferry `coords` must contain at least 2 `[lat, lon]` pairs",
                            source=src_f,
                        )

            # 5. implausible-walk-stats
            if not should_ignore_maintenance(fm_p, "implausible-walk-stats"):
                mv = p.get("moving_duration_min") or 0
                el = p.get("elapsed_duration_min") or 0
                if mv > 0 and el > 0 and mv > el:
                    src_w = _build_source_context(p["rel_path"], frontmatter_keys=["moving_duration", "elapsed_duration"], search_in_fm_only=True)
                    _add_lint_diag(
                        p["url"],
                        "implausible-walk-stats",
                        f"`moving_duration` ({mv} min) exceeds `elapsed_duration` ({el} min)",
                        source=src_w,
                        fix="Check whether `moving_duration` and `elapsed_duration` were swapped",
                    )
                fm_d_mi = 0.0
                if isinstance(fm_p.get("distance_mi"), (int, float)) and not isinstance(fm_p.get("distance_mi"), bool):
                    fm_d_mi = float(fm_p["distance_mi"])
                elif isinstance(fm_p.get("distance_km"), (int, float)) and not isinstance(fm_p.get("distance_km"), bool):
                    fm_d_mi = float(fm_p["distance_km"]) / KM_PER_MILE
                dur_m = p.get("moving_duration_min") or p.get("duration_min") or 0
                if fm_d_mi >= IMPLAUSIBLE_PACE_MIN_DIST_MI and dur_m >= IMPLAUSIBLE_PACE_MIN_DURATION_MIN:
                    mph = fm_d_mi / (dur_m / 60.0)
                    if mph < IMPLAUSIBLE_PACE_MIN_MPH or mph > IMPLAUSIBLE_PACE_MAX_MPH:
                        src_w = _build_source_context(
                            p["rel_path"],
                            frontmatter_keys=["distance_mi", "distance_km", "moving_duration", "duration"],
                            search_in_fm_only=True,
                        )
                        _add_lint_diag(
                            p["url"],
                            "implausible-walk-stats",
                            f"Implied walking pace is {mph:.2f} mph ({fm_d_mi:.2f} mi in {dur_m} min)",
                            source=src_w,
                            fix="Check for a decimal-point typo in distance or duration, or add `maintenance_ignore: [implausible-walk-stats]`",
                        )

            # 6. ascent-discrepancy
            if not should_ignore_maintenance(fm_p, "ascent-discrepancy"):
                fm_asc_raw = fm_p.get("ascent_m")
                fm_asc = (
                    float(fm_asc_raw)
                    if isinstance(fm_asc_raw, (int, float)) and not isinstance(fm_asc_raw, bool) and fm_asc_raw > 0
                    else 0.0
                )
                if fm_asc == 0.0 and isinstance(fm_p.get("walk_legs"), list):
                    fm_asc = sum(
                        float(leg["ascent_m"])
                        for leg in fm_p["walk_legs"]
                        if isinstance(leg, dict)
                        and isinstance(leg.get("ascent_m"), (int, float))
                        and not isinstance(leg.get("ascent_m"), bool)
                        and leg["ascent_m"] > 0
                    )
                gpx_asc = p.get("gpx_ascent_m") or 0
                if fm_asc > 0 and gpx_asc > 0:
                    diff_a = abs(fm_asc - float(gpx_asc))
                    if diff_a > ASCENT_DISCREPANCY_MIN_M and diff_a / fm_asc > ASCENT_DISCREPANCY_MIN_RATIO:
                        src_a = _build_source_context(p["rel_path"], frontmatter_keys=["ascent_m", "walk_legs"], search_in_fm_only=True)
                        _add_lint_diag(
                            p["url"],
                            "ascent-discrepancy",
                            f"Front matter `ascent_m: {int(fm_asc)}` vs track `{int(gpx_asc)} m` (diff {int(diff_a)} m)",
                            source=src_a,
                            fix="Verify `ascent_m` is in metres (not feet) or add `maintenance_ignore: [ascent-discrepancy]`",
                        )

            # 6b. duration-discrepancy
            if not should_ignore_maintenance(fm_p, "duration-discrepancy"):
                gpx_mv = p.get("gpx_moving_min") or 0
                gpx_el = p.get("gpx_elapsed_min") or 0
                if gpx_mv > 0 or gpx_el > 0:
                    fm_legs = fm_p.get("walk_legs") if isinstance(fm_p.get("walk_legs"), list) else []
                    fm_mv = duration_to_minutes(fm_p.get("moving_duration"))
                    if fm_mv == 0 and fm_legs:
                        fm_mv = sum(duration_to_minutes(leg.get("moving_duration")) for leg in fm_legs if isinstance(leg, dict))
                    fm_el = duration_to_minutes(fm_p.get("elapsed_duration"))
                    if fm_el == 0 and fm_legs:
                        fm_el = sum(duration_to_minutes(leg.get("elapsed_duration")) for leg in fm_legs if isinstance(leg, dict))
                    fm_dur = duration_to_minutes(fm_p.get("duration"))
                    if fm_dur == 0 and fm_legs:
                        fm_dur = sum(duration_to_minutes(leg.get("duration")) for leg in fm_legs if isinstance(leg, dict))

                    if fm_el > 0 and gpx_el > 0:
                        diff_e = abs(fm_el - gpx_el)
                        if diff_e > DURATION_DISCREPANCY_MIN_MIN and diff_e / float(fm_el) > DURATION_DISCREPANCY_MIN_RATIO:
                            src_d = _build_source_context(p["rel_path"], frontmatter_keys=["elapsed_duration", "walk_legs"], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "duration-discrepancy",
                                f"Front matter `elapsed_duration: {minutes_to_duration(fm_el)}` vs track `{minutes_to_duration(gpx_el)}` (diff {diff_e} min)",
                                source=src_d,
                                fix="Check `elapsed_duration` against the GPX/FIT track or add `maintenance_ignore: [duration-discrepancy]`",
                            )
                    if fm_mv > 0 and gpx_mv > 0:
                        diff_m = abs(fm_mv - gpx_mv)
                        if diff_m > DURATION_DISCREPANCY_MIN_MIN and diff_m / float(fm_mv) > DURATION_DISCREPANCY_MIN_RATIO:
                            src_d = _build_source_context(p["rel_path"], frontmatter_keys=["moving_duration", "walk_legs"], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "duration-discrepancy",
                                f"Front matter `moving_duration: {minutes_to_duration(fm_mv)}` vs track `{minutes_to_duration(gpx_mv)}` (diff {diff_m} min)",
                                source=src_d,
                                fix="Check `moving_duration` against the GPX/FIT track or add `maintenance_ignore: [duration-discrepancy]`",
                            )
                    elif fm_dur > 0 and fm_el == 0 and fm_mv == 0:
                        targets = [t for t in (gpx_el, gpx_mv) if t > 0]
                        best_t = min(targets, key=lambda t: abs(fm_dur - t))
                        diff_d = abs(fm_dur - best_t)
                        if diff_d > DURATION_DISCREPANCY_MIN_MIN and diff_d / float(fm_dur) > DURATION_DISCREPANCY_MIN_RATIO:
                            src_d = _build_source_context(p["rel_path"], frontmatter_keys=["duration", "walk_legs"], search_in_fm_only=True)
                            _add_lint_diag(
                                p["url"],
                                "duration-discrepancy",
                                f"Front matter `duration: {minutes_to_duration(fm_dur)}` vs track `{minutes_to_duration(best_t)}` (diff {diff_d} min)",
                                source=src_d,
                                fix="Check `duration` against the GPX/FIT track or add `maintenance_ignore: [duration-discrepancy]`",
                            )

            # 6c. duplicate-tags
            if not should_ignore_maintenance(fm_p, "duplicate-tags") and isinstance(fm_p.get("tags"), list):
                seen_tags: Dict[str, str] = {}
                dup_tags: List[str] = []
                duplicate_index = None
                for tag_index, raw_t in enumerate(fm_p["tags"]):
                    if raw_t is None:
                        continue
                    t_str = str(raw_t).strip()
                    if not t_str:
                        continue
                    t_key = slugify(t_str)
                    if t_key in seen_tags:
                        dup_tags.append(t_str)
                        if duplicate_index is None:
                            duplicate_index = tag_index
                    else:
                        seen_tags[t_key] = t_str
                if dup_tags:
                    src_t = _build_source_context(
                        p["rel_path"],
                        frontmatter_path=("tags", duplicate_index) if duplicate_index is not None else None,
                        frontmatter_keys=["tags"] if duplicate_index is None else None,
                        search_in_fm_only=True,
                    )
                    dup_list = ", ".join(f"`{t}`" for t in dup_tags)
                    _add_lint_diag(
                        p["url"],
                        "duplicate-tags",
                        f"Duplicate tag(s) in `tags`: {dup_list}",
                        source=src_t,
                        fix="Remove duplicate entries from `tags` (tags are matched case-/slug-insensitively)",
                    )

            # 7. missing-image-alt (empty OR filename-only alt text)
            if not should_ignore_maintenance(fm_p, "missing-image-alt"):
                for m in _MD_IMG_FULL_RE.finditer(cleaned_body):
                    alt_txt, src_txt = m.group(1), m.group(2).strip()
                    if _is_missing_or_filename_alt(alt_txt, src_txt):
                        alt_start = m.start(1)
                        line_start = cleaned_body.rfind("\n", 0, alt_start) + 1
                        ln_n = body_start_line + cleaned_body.count("\n", 0, alt_start)
                        src_i = _build_source_context(
                            p["rel_path"],
                            line_num=ln_n,
                            match_span=(alt_start - line_start, m.end(1) - line_start),
                        )
                        reason = "repeats filename" if alt_txt.strip() else "is empty"
                        _add_lint_diag(
                            p["url"],
                            "missing-image-alt",
                            f"Image `{src_txt}` alt text {reason}",
                            source=src_i,
                            fix="Add descriptive alt text inside `![...]` or add `maintenance_ignore: [missing-image-alt]`",
                        )
                for m in _HTML_IMG_TAG_RE.finditer(cleaned_body):
                    attrs = m.group(1)
                    msrc = _ATTR_SRC_RE.search(attrs)
                    if not msrc:
                        continue
                    src_txt = msrc.group(1).strip()
                    malt = _ATTR_ALT_RE.search(attrs)
                    alt_txt = malt.group(1) if malt else ""
                    if _is_missing_or_filename_alt(alt_txt, src_txt):
                        if malt:
                            alt_start = m.start(1) + malt.start(1)
                            alt_end = m.start(1) + malt.end(1)
                        else:
                            alt_start = alt_end = m.end(1)
                        line_start = cleaned_body.rfind("\n", 0, alt_start) + 1
                        ln_n = body_start_line + cleaned_body.count("\n", 0, alt_start)
                        src_i = _build_source_context(
                            p["rel_path"],
                            line_num=ln_n,
                            match_span=(alt_start - line_start, alt_end - line_start),
                        )
                        reason = "repeats filename" if alt_txt.strip() else "is missing"
                        _add_lint_diag(
                            p["url"],
                            "missing-image-alt",
                            f"HTML `<img>` `{src_txt}` alt attribute {reason}",
                            source=src_i,
                            fix="Add a descriptive `alt=\"...\"` attribute or `maintenance_ignore: [missing-image-alt]`",
                        )

            # 8. unused-bundle-file & 9. oversized-image (images only; .gpx/.fit are auto-compiled!)
            bdir = md_path.parent
            if bdir.is_dir():
                check_unused = not should_ignore_maintenance(fm_p, "unused-bundle-file")
                check_oversized = not should_ignore_maintenance(fm_p, "oversized-image")
                # Collect all referenced filenames in index.md (Markdown, HTML, gallery shortcodes, frontmatter)
                referenced_names: set = set()
                if check_unused:
                    for m in _MD_LINK_RE.finditer(body_p or ""):
                        referenced_names.add(urllib.parse.unquote(Path(m.group(2).split("?", 1)[0].split("#", 1)[0]).name).lower())
                    for m in _HTML_LINK_RE.finditer(body_p or ""):
                        referenced_names.add(urllib.parse.unquote(Path(m.group(3).split("?", 1)[0].split("#", 1)[0]).name).lower())
                    for m in _GALLERY_SC_RE.finditer(body_p or ""):
                        # Any filenames listed in gallery shortcode attributes
                        for tok in re.findall(r"[\w.-]+\.(?:jpe?g|png|gif|webp|svg|avif)", m.group(1), re.IGNORECASE):
                            referenced_names.add(tok.lower())
                    # Check if a bare {{< gallery >}} shortcode without explicit image list auto-includes all bundle images
                    has_auto_gallery = any(
                        not re.search(r'\bimages\s*=', m.group(1), re.IGNORECASE)
                        for m in _GALLERY_SC_RE.finditer(body_p or "")
                    )
                else:
                    has_auto_gallery = True

                for bf in sorted(bdir.iterdir(), key=lambda f: f.name.lower()):
                    if not bf.is_file():
                        continue
                    ext = bf.suffix.lower()
                    if ext not in IMG_BUNDLE_EXTS:
                        continue
                    if check_unused and not has_auto_gallery and bf.name.lower() not in referenced_names:
                        src_u = _build_source_context(
                            p["rel_path"],
                            body_end=True,
                            hint=f"Add a reference to `{bf.name}` in the post body or remove the file",
                        )
                        _add_lint_diag(
                            p["url"],
                            "unused-bundle-file",
                            f"Image `{bf.name}` in bundle is not referenced in `index.md`",
                            source=src_u,
                            fix=f"Reference `{bf.name}` in the post, remove the file, or add `maintenance_ignore: [unused-bundle-file]`",
                        )
                    if check_oversized:
                        try:
                            sz = bf.stat().st_size
                        except OSError:
                            sz = 0
                        if sz > max_img_bytes:
                            mb = sz / (1024 * 1024)
                            src_o = _build_source_context(
                                p["rel_path"],
                                match_text=bf.name,
                                search_in_body_only=True,
                                body_end=True,
                            )
                            _add_lint_diag(
                                p["url"],
                                "oversized-image",
                                f"Image `{bf.name}` is {mb:.1f} MB (threshold {max_img_mb:.1f} MB)",
                                source=src_o,
                                fix="Resize/compress the image or add `maintenance_ignore: [oversized-image]`",
                            )

            # 10. legacy-self-links
            if legacy_hosts and not should_ignore_maintenance(fm_p, "legacy-self-links"):
                seen_leg: set = set()
                for m in _ABS_HTTP_RE.finditer(cleaned_body):
                    host = m.group(1).lower()
                    if host in legacy_hosts:
                        full_u = m.group(0)
                        if full_u in seen_leg:
                            continue
                        seen_leg.add(full_u)
                        ln_n = body_start_line + cleaned_body.count("\n", 0, m.start())
                        line_start = cleaned_body.rfind("\n", 0, m.start()) + 1
                        src_l = _build_source_context(
                            p["rel_path"],
                            line_num=ln_n,
                            match_span=(m.start() - line_start, m.end() - line_start),
                        )
                        _add_lint_diag(
                            p["url"],
                            "legacy-self-links",
                            f"Hardcoded self/legacy URL `{full_u}`",
                            source=src_l,
                            fix="Replace with an internal `{{< relref \"...\" >}}` or root-relative link",
                        )

        # Build unified hunked source view per post
        lint_posts: List[Dict] = []
        rule_counts: Dict[str, int] = collections.Counter()
        sev_counts: Dict[str, int] = collections.Counter()
        sev_rank = {"error": 0, "warning": 1, "info": 2}

        for rp, diags in lint_bucket.items():
            p_ref = posts_by_rel.get(rp)
            if not p_ref:
                continue
            diags.sort(key=lambda d: (d["line"], sev_rank.get(d["severity"], 9), d["rule"]))
            md_path = root / "content" / p_ref["rel_path"] / "index.md"
            raw_lines = _get_file_lines(md_path)
            fm_end = _fm_end_line(raw_lines)
            rel_file = f"content/{p_ref['rel_path']}/index.md"

            diags_by_line: Dict[int, List[Dict]] = collections.defaultdict(list)
            for d in diags:
                diags_by_line[d["line"]].append(d)

            # Determine line ranges to display (front matter if any diag is in FM, plus +/-2 context around each diag)
            ranges: List[Tuple[int, int]] = []
            if fm_end > 0 and any(d["line"] <= fm_end for d in diags):
                ranges.append((1, min(len(raw_lines), fm_end)))
            for ln in diags_by_line:
                ranges.append((max(1, ln - 2), min(len(raw_lines), ln + 2)))
            ranges.sort()
            merged_ranges: List[Tuple[int, int]] = []
            for lo, hi in ranges:
                if merged_ranges and lo <= merged_ranges[-1][1] + 2:
                    merged_ranges[-1] = (merged_ranges[-1][0], max(merged_ranges[-1][1], hi))
                else:
                    merged_ranges.append((lo, hi))

            hunk_rows: List[Dict] = []
            prev_hi = 0
            for lo, hi in merged_ranges:
                if prev_hi > 0 and lo > prev_hi + 1:
                    hunk_rows.append({"gap": lo - prev_hi - 1})
                elif prev_hi == 0 and lo > 1:
                    hunk_rows.append({"gap": lo - 1})
                for ln in range(lo, hi + 1):
                    txt = raw_lines[ln - 1] if 1 <= ln <= len(raw_lines) else ""
                    line_diags = diags_by_line.get(ln) or []
                    # Clip overly long lines around the first diagnostic highlight if needed
                    first_hl = next((d.get("hl") for d in line_diags if d.get("hl")), None)
                    t_clipped, hl_clipped = _clip_line_around(txt, first_hl, max_len=145)
                    row_obj: Dict = {"n": ln, "t": t_clipped}
                    if line_diags:
                        # Adjust highlight offsets if line was clipped from the left
                        shift = 0
                        if first_hl and hl_clipped:
                            shift = hl_clipped[0] - first_hl[0]
                        out_diags = []
                        for d in line_diags:
                            od = {
                                "rule": d["rule"],
                                "severity": d["severity"],
                                "message": d["message"],
                            }
                            if d.get("diagnostic_code"):
                                od["diagnostic_code"] = d["diagnostic_code"]
                            if d.get("fix"):
                                od["fix"] = d["fix"]
                            if d.get("fix_snippet"):
                                od["fix_snippet"] = d["fix_snippet"]
                            if d.get("hl_source") is not None:
                                od["hl_source"] = d["hl_source"]
                            if d.get("hl"):
                                ns = max(0, min(len(t_clipped), d["hl"][0] + shift))
                                ne = max(ns, min(len(t_clipped), d["hl"][1] + shift))
                                if ne >= ns:
                                    od["hl"] = [ns, ne]
                            out_diags.append(od)
                        row_obj["diags"] = out_diags
                    hunk_rows.append(row_obj)
                prev_hi = hi
            if raw_lines and prev_hi < len(raw_lines):
                hunk_rows.append({"gap": len(raw_lines) - prev_hi})

            err_c = sum(1 for d in diags if d["severity"] == "error")
            warn_c = sum(1 for d in diags if d["severity"] == "warning")
            info_c = sum(1 for d in diags if d["severity"] == "info")
            post_rules = sorted({d["rule"] for d in diags}, key=lambda r: (sev_rank[LINT_RULES[r]["severity"]], r))
            post_sevs = [s for s in ("error", "warning", "info") if any(d["severity"] == s for d in diags)]
            for d in diags:
                rule_counts[d["rule"]] += 1
                sev_counts[d["severity"]] += 1

            # Compact per-rule summary badges for the table row
            per_rule_counts = collections.Counter(d["rule"] for d in diags)
            rule_chips = [
                {
                    "rule": r,
                    "severity": LINT_RULES[r]["severity"],
                    "label": LINT_RULES[r]["label"],
                    "count": per_rule_counts[r],
                }
                for r in post_rules
            ]

            lint_posts.append(
                {
                    "date": p_ref["date_ymd"],
                    "title": p_ref["title"],
                    "url": p_ref["url"],
                    "file": rel_file,
                    "draft": bool(p_ref.get("draft")),
                    "total": len(diags),
                    "errors": err_c,
                    "warnings": warn_c,
                    "infos": info_c,
                    "rules": post_rules,
                    "severities": post_sevs,
                    "chips": rule_chips,
                    "ignore_snippet": f"maintenance_ignore: [{', '.join(post_rules)}]",
                    "hunks": hunk_rows,
                }
            )

        lint_posts.sort(key=lambda x: (-(1 if x["errors"] else 0), -x["errors"], -x["warnings"], x["date"]), reverse=False)
        # Sort cleanly: most recent first by default (consistent with all other maintenance pages)
        lint_posts.sort(key=lambda x: (x["date"], x["url"]), reverse=True)

        lint_summary = {
            "posts": len(lint_posts),
            "total": sum(sev_counts.values()),
            "errors": sev_counts.get("error", 0),
            "warnings": sev_counts.get("warning", 0),
            "infos": sev_counts.get("info", 0),
            "rules": [
                {
                    "rule": r,
                    "severity": LINT_RULES[r]["severity"],
                    "label": LINT_RULES[r]["label"],
                    "count": rule_counts.get(r, 0),
                    "posts": sum(1 for lp in lint_posts if r in lp["rules"]),
                }
                for r in LINT_RULES
                if rule_counts.get(r, 0) > 0
            ],
        }

        if args.lint:
            for lp in lint_posts:
                source_lines = _get_file_lines(root / lp["file"])
                for row in lp["hunks"]:
                    for d in row.get("diags") or []:
                        hl = d.get("hl_source", d.get("hl"))
                        source_line = source_lines[row["n"] - 1] if 1 <= row["n"] <= len(source_lines) else row["t"]
                        if hl:
                            col = len(source_line[: hl[0]].encode("utf-16-le")) // 2 + 1
                            end_column = len(source_line[: hl[1]].encode("utf-16-le")) // 2 + 1
                            end_col = f"-{end_column}"
                        else:
                            col = 1
                            end_col = ""
                        code = d.get("diagnostic_code", d["rule"])
                        print(f"{lp['file']}:{row['n']}:{col}{end_col}: {d['severity']}[{code}]: {d['message']}")
                        # print(f"{lp['file']}:{row['n']}:{col}: {d['severity']}[{d['rule']}]: {d['message']}")

        lint_by_url: Dict[str, Dict] = {}
        for lp in lint_posts:
            u = lp.get("url")
            if not u:
                continue
            item_lines = []
            for row in lp.get("hunks") or []:
                for d in row.get("diags") or []:
                    msg = str(d.get("message") or d.get("rule") or "").replace("`", "").strip()
                    sev_tag = str(d.get("severity") or "info")
                    item_lines.append(f"• [{sev_tag}] {msg}")
            if u not in lint_by_url:
                lint_by_url[u] = {
                    "total": lp["total"],
                    "errors": lp["errors"],
                    "warnings": lp["warnings"],
                    "infos": lp["infos"],
                    "file": lp["file"],
                    "lines": item_lines,
                }
            else:
                lint_by_url[u]["total"] += lp["total"]
                lint_by_url[u]["errors"] += lp["errors"]
                lint_by_url[u]["warnings"] += lp["warnings"]
                lint_by_url[u]["infos"] += lp["infos"]
                lint_by_url[u]["lines"].extend(item_lines)
        for entry in lint_by_url.values():
            raw_lines = entry.pop("lines", [])
            n_tot = entry["total"]
            hdr = f"{n_tot} lint {'issue' if n_tot == 1 else 'issues'} (click to inspect):"
            shown = raw_lines[:LINT_TOOLTIP_MAX_ITEMS]
            extra = len(raw_lines) - len(shown)
            if extra > 0:
                shown.append(f"… and {extra} more")
            entry["tooltip"] = "\n".join([hdr, *shown])

        (gen_data / "maintenance.json").write_text(
            json.dumps(
                {
                    "checked_at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
                    "software_updates": sw_updates,
                    "software": software_items,
                    "data_updates": data_updates,
                    "data": data_items,
                    "missing_subtitle_posts": missing_subtitle_posts,
                    "missing_track_posts": missing_track_posts,
                    "missing_walk_data_posts": missing_walk_data_posts,
                    "unknown_category_posts": unknown_category_posts,
                    "distance_discrepancies": distance_discrepancies,
                    "dobih_near_misses": dobih_near_misses,
                    "broken_links": broken_links,
                    "lint_summary": lint_summary,
                    "lint_posts": lint_posts,
                    "lint_by_url": lint_by_url,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    else:
        maint_json_path = gen_data / "maintenance.json"
        if maint_json_path.exists():
            maint_json_path.unlink()

    return lint_summary


def print_lint_summary(lint_summary: Optional[Dict]) -> None:
    """Print a compact grouped summary of Site Lint findings to stdout."""
    if lint_summary is not None:
        l_tot = lint_summary["total"]
        l_posts = lint_summary["posts"]
        l_err = lint_summary["errors"]
        l_warn = lint_summary["warnings"]
        l_info = lint_summary["infos"]
        if l_tot == 0:
            print("Site lint: 0 issues across 0 posts (clean)")
        else:
            print(
                f"Site lint: {l_tot} issue{'s' if l_tot != 1 else ''} across "
                f"{l_posts} post{'s' if l_posts != 1 else ''} "
                f"({l_err} error{'s' if l_err != 1 else ''}, "
                f"{l_warn} warning{'s' if l_warn != 1 else ''}, "
                f"{l_info} info)"
            )
            for sev, label in (("error", "errors"), ("warning", "warnings"), ("info", "info")):
                items = sorted(
                    [r for r in lint_summary["rules"] if r["severity"] == sev],
                    key=lambda r: (-r["count"], r["rule"]),
                )
                if items:
                    prefix = f"  {label:<8} "
                    indent = " " * len(prefix)
                    for idx, r in enumerate(items):
                        lead = prefix if idx == 0 else indent
                        print(f"{lead}{r['rule']} ({r['count']})")

