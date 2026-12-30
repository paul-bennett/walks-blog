# Configuration, Front-Matter & Shortcodes Reference

Complete reference for configuring `walks-blog`, authoring post front matter, adding ferry crossings, using shortcodes, and running the build pipeline tools.

For staging lint rules, see [`docs/LINTING.md`](LINTING.md). For pull-based hosting, see [`docs/HOSTING.md`](HOSTING.md). For importers and privacy setup, see [`docs/IMPORTING.md`](IMPORTING.md).

---

## 1. Site Configuration (`hugo.toml`)

### `[params]`

```toml
[params]
  description = "A walking and hill-bagging blog"
  author = "Alex Walker"          # Site-wide author metadata
  defaultAuthor = "Alex"          # Fallback when a post omits `author:`
  featuredWalk = "coast-path"     # Category slug shown in the sidebar walk progress widget (omit to hide)
  unitOrder = "mi"                # "mi" (default: miles first, km in brackets) or "km"
  staging = false                 # Set true in config/staging/hugo.toml to enable Maintenance pages & banner
```

### `[params.authorColors]`

Tint individual post cards and article backgrounds per author (keys are matched case-insensitively or by slugified author name):

```toml
[params.authorColors]
  alex = "#f6f8f4"
  sam = "#f5f4f8"
```

### `[params.prelaunch]`

Display a sticky top banner when the built site is viewed on a specific preview/pre-launch hostname (without affecting the primary production domain):

```toml
[params.prelaunch]
  host = "preview.example.org"
  url = "https://www.example.org/"
  text = "You are viewing the new site preview — visit the live site"
```

### `[params.lint]`

Customise Site Lint thresholds and allow-lists (see [`docs/LINTING.md`](LINTING.md) for full details):

```toml
[params.lint]
  extraKeys = ["weather", "companions"]
  maxImageMB = 4.0
  legacyHosts = ["old.example.org"]
```

---

## 2. Post Front Matter (`content/posts/YYYY/MM/DD/<slug>/index.md`)

### Core & Walk Metadata

| Key | Type | Notes |
| --- | --- | --- |
| `title` | string | Required. If formatted as `"Start → End"`, `start` and `end` are auto-parsed when omitted. |
| `subtitle` | string | Short deck shown beneath the title and in meta description. Walk posts without one trigger `missing-subtitle`. |
| `date` | date / ISO-8601 | Required. Controls permalink `/YYYY/MM/DD/<slug>/` and archive placement. |
| `slug` | string | Optional URL slug override (defaults to the bundle folder name when `[permalinks]` uses `/:year/:month/:day/:slugorcontentbasename/`). |
| `author` | string | Post author (defaults to `params.defaultAuthor`). Matched against `[params.authorColors]`. |
| `categories` | list of strings | Must match entries in `data/taxonomy_tree.yaml`. |
| `tags` | list of strings | Free-form post tags. |
| `start`, `end` | string | Walk start and finish place names (auto-parsed from `title` if containing `→`). |
| `branch` / `branches` | string / map | Optional branch label for spurs, loops, or alternatives (e.g. `branch: "Inland alternative"`, or per-walk `branches: { <walk-slug>: "Spur" }`). Shown as an inline badge in the trail's Stages table and used to disambiguate fork links in `walk-nav`. |
| `via` | string / list | Optional intermediate junction place(s) passed through mid-stage (e.g. `via: "Holme next the Sea"` or `via: ["Stockingfield Junction", "Falkirk Wheel"]`). Links branching or crossing stages that start/end at that place in both directions and renders a mid-stage T-junction in the route diagram. |
| `walk_nav` | map | Optional per-walk navigation override (`walk_nav: { <walk-slug>: { prev: ..., next: ..., branch: ... } }`) where `prev`/`next` accept a stage URL/slug, list of URLs/slugs, or `[]` to suppress. |
| `distance_mi` / `distance_km` | number | Walk distance (supply either; the other is calculated automatically). |
| `ascent_m` | number | Total ascent in **metres**. |
| `duration` | string (duration) | Modified ISO 8601 duration (optional `P`/`T`, case-insensitive `d`/`h`/`m`/`s`, optional whitespace; e.g. `3h 45m`, `9m 53s`, `1d 2h 30m`, `P9M53S`). Displayed spelled out in days, hours, and minutes. |
| `moving_duration`, `elapsed_duration` | string (duration) | Optional pair of moving and total elapsed times in the same duration format (displayed together in walk summary & stats). |
| `hills` | list of ints | DoBIH hill numbers climbed on this walk (e.g. `[253, 254]`). Auto-matched from GPX/FIT tracks within 25 m. |
| `hills_ignored` | list of ints | DoBIH hill numbers to ignore on this walk (e.g. `[1234]`). Dismisses specific `near-misses` (both lint and map markers) and suppresses false 25 m auto-matches without silencing other near-misses on the post. |
| `lat`, `lon` | number | Optional manual map pin coordinates for posts without a GPX/FIT track or gazetteer match. |
| `map_colour` | string (`"#hex"`) | Per-post track colour override (also accepts `colour`, `track_colour`, or US `color` / `map_color` / `track_color`). |
| `show_map` | boolean | Controls whether a map is shown on the post page. By default, maps appear only on posts with a GPX/FIT track log, `ferries`, or `hills`. Set `true` to show a map on a trackless post (from geotagged photos/places), or `false` to hide the map. |
| `strip_location` | boolean | When `true`, omits map markers/tracks and losslessly strips EXIF/XMP GPS from all published bundle photos. |
| `unpublished` | boolean | Keeps a walk in trail statistics/chaining without publishing a public post page (usually paired with `build: { list: never, render: never }`). |
| `maintenance_ignore` | list or string | Suppress specific Site Lint rules on this post (e.g. `[distance-discrepancy, near-misses]` or `all`). |

### Multi-Leg Posts (`walk_legs`)

If a single post covers multiple distinct walks (or two separate stages), list them under `walk_legs` and render each leg's summary box inline with `{{< walk-summary leg="0" >}}`, `{{< walk-summary leg="1" >}}`, etc.:

```yaml
walk_legs:
  - title: "Harbour Town → Point Light"
    subtitle: "Morning headland loop"
    start: "Harbour Town"
    end: "Point Light"
    distance_mi: 4.2
    ascent_m: 120
    moving_duration: 1h 35m
    elapsed_duration: 1h 55m
  - title: "Point Light → Cove Bay"
    subtitle: "Afternoon cliff path"
    start: "Point Light"
    end: "Cove Bay"
    distance_mi: 5.1
    ascent_m: 185
    moving_duration: 2h
    elapsed_duration: 2h 25m
```

### Multi-File GPX / Garmin FIT Tracks & GPS Gaps

- Drop one or more `.gpx` or `.fit` files into a post bundle (if both exist, `.gpx` takes precedence).
- **Multiple files:** `prebuild.py` checks the distance between the end of one file and the start of the next. Consecutive files that meet closely are merged into a single continuous track; disjoint files are kept as separate segments and shown with a labelled gap on the elevation profile.
- **Track segments & GPS jumps:** Separate `<trkseg>` blocks and abrupt GPS jumps are preserved as gaps rather than joined by a straight line on the map, and rendered as a dotted bridge on the elevation profile.
- **Route caching:** Processed routes in `static/generated/routes/` are cached by input file timestamps. Pass `--rebuild-routes` to `prebuild.py` to force re-parsing all tracks.

### Ferry Crossings (`ferries`)

Ferry crossings are rendered on maps as ocean-blue tilde waves (`~`), excluded from walking distance/ascent totals, shown as a labelled ferry gap on elevation profiles, and listed as `~` rows in trail stage tables.

Two ways to supply a ferry crossing:

1. **Separate track file:** Name the ferry track `ferry*.gpx` or `ferry*.fit` inside the post bundle (e.g. `ferry-mallaig.gpx`).
2. **Front-matter `ferries:` list:** Mark a gap, segment, distance slice, or explicit coordinate pair:

```yaml
ferries:
  # Option A: convert a GPS gap (1-indexed) between walking segments into a ferry crossing
  - name: "Inverie → Mallaig ferry"
    gap: 1

  # Option B: mark a distance slice (in km along the track) as a ferry
  - name: "Sound crossing"
    start_km: 8.4
    end_km: 11.2

  # Option C: explicit [lat, lon] endpoints (or multi-point path)
  - name: "Harbour ferry"
    coords:
      - [57.0398, -5.6871]
      - [57.0067, -5.8286]
```

You can also set `segment: <1-indexed>` to mark an entire track segment as a ferry, and optionally `distance_km:` to override the displayed crossing distance.

To scan existing posts for candidate ferry crossings automatically, run `tools/find_ferries.py`:

```bash
# Match tracks and gaps against the bundled offline UK & Ireland OSM ferry dataset (no network required)
python3 themes/walks-blog/tools/find_ferries.py --root .

# Refresh from OpenStreetMap Overpass API (e.g. for routes outside UK & Ireland)
python3 themes/walks-blog/tools/find_ferries.py --root . --refresh --cache /tmp/ferries-cache.json

# Heuristic-only mode (speed/gap/text analysis without OSM geometries)
python3 themes/walks-blog/tools/find_ferries.py --root . --offline
```

---

## 3. Data Files (`data/`)

| File | Purpose |
| --- | --- |
| `data/taxonomy_tree.yaml` | Hierarchical category tree. Supports `chained: true` (stage-to-stage prev/next navigation and cumulative distance), `completed: true` (`Stage X of Y` totals), `colour: "#hex"`, and `colour_priority: <int>` (higher wins when a post has multiple categories; US `color`/`color_priority` also accepted). All properties inherit down the tree. |
| `data/gazetteer.yaml` | Cached place coordinates (`lat`, `lon`) and `aliases` for start/end markers on posts without tracks. Populated via `prebuild.py --lookup-gazetteer`. |
| `data/hill_lists.yaml` | Configures which DoBIH hill classifications appear on `/hills/`, their display order, and chronological bag numbering on walk posts and hill pages (optional `singular` overrides the singular label used on hill pages). |
| `data/ascents_extra.yaml` | Hills bagged before the blog or without an accompanying walk post (automatically deduplicated when a matching post is published). |
| `data/location_exclusions.yaml` | Private geographic exclusion zones (`strip_radius_m`, `warn_radius_m`, `track_policy`). See [`docs/IMPORTING.md`](IMPORTING.md#5-photo-exif-gps-markers--location-privacy-toolsprebuildpy-toolspostbuildpy). |
| `data/blogroll.yaml` | Optional list of external links rendered in the sidebar. |

---

## 4. Shortcodes

### `gallery`

Renders bundle photos in a responsive CSS grid with click-to-zoom lightbox support:

```markdown
{{< gallery >}}
![Morning mist over the ridge](ridge.jpg)
![Summit cairn](cairn.jpg)
{{< /gallery >}}
```

Pass `cols="2"` or `cols="3"` to force a fixed column count (default is responsive auto-fit).

> **Responsive WebP images:** Post body and `gallery` images that resolve to JPEG, PNG, or WebP page bundle resources are automatically resized by Hugo into a WebP `srcset` (`480`, `800`, `1200`, `1600` px, capped at the original width) with `loading="lazy"` and `decoding="async"`. The untouched original file is still published and referenced via `data-full` so the lightbox and its "Full size ↗" link open full resolution. Hugo strips EXIF from processed derivatives; `tools/postbuild.py` still strips GPS EXIF from published originals where required. Preserve Hugo's `resources/_gen/` directory in CI/deploy caches to avoid reprocessing images on every build.

### `walk-summary`

Embeds the walk summary card inside the post body — either for the whole post or for a specific 0-indexed entry in `walk_legs`:

```markdown
{{< walk-summary >}}
{{< walk-summary leg="0" >}}
```

### `walk-totals`

Inserts a live computed statistic for a chained walk category (defaults to `params.featuredWalk` and `field="distance"`):

```markdown
So far we have walked {{< walk-totals walk="coastwalk" field="distance" >}}
with {{< walk-totals walk="coastwalk" field="ascent" >}} of ascent
over {{< walk-totals walk="coastwalk" field="days" >}}.
```

Supported `field` values: `distance`, `ascent`, `duration`, `days`, `walks`, `writeups`.

### `walk-link`

Links a place name to the walk post that started or finished there (falls back to plain text if no matching post exists):

```markdown
We continued from {{< walk-link start="Harbour Town" >}} towards {{< walk-link end="Cliff Head" >}}.
```

### `dobih-version`

Outputs the installed DoBIH dataset version (e.g. `v18.6`), useful on an Acknowledgments or About page:

```markdown
Hill data from DoBIH {{< dobih-version >}}.
```

---

## 5. Full-Text Search (Pagefind) & Build Pipeline CLI

`tools/postbuild.py` runs two steps after `hugo`:

1. Losslessly strips EXIF/XMP GPS metadata from published photos belonging to `strip_location: true` posts or exclusion zones.
2. Builds a static full-text search index in `<public_dir>/pagefind/` using [Pagefind](https://pagefind.app/) (if `pagefind` or `npx` is available; pass `--no-search` to skip).

### CLI Tools Summary

| Tool | Common Flags | Purpose |
| --- | --- | --- |
| `tools/prebuild.py` | `--root DIR`, `--staging`, `--lint`, `--rebuild-routes`, `-v`/`-vv`/`-vvv`, `--verbosity N`, `--lookup-gazetteer`, `--lookup-exclusions` | Parses posts, GPX/FIT tracks, DoBIH hills, and emits `data/generated/` + `static/generated/`. |
| `tools/postbuild.py` | `<public_dir>`, `--root DIR`, `--no-search` | Lossless EXIF/XMP GPS stripping and Pagefind search indexing. |
| `tools/dobih-upgrade.py` | `--csv FILE`, `--version VER`, `--import-climbed`, `--dry-run` | Upgrades the DoBIH CSV dataset and reports changes to bagged hills. |
| `tools/find_ferries.py` | `--root DIR`, `--cache FILE`, `--refresh`, `--json FILE`, `--offline` | Detects candidate ferry crossings in existing walk posts. |
| `tools/check_scheduled.py` | `--root DIR`, `--live-paths FILE`, `--daily-hour N`, `--github-output FILE` | Fast CI gate for hourly scheduled-post publishing. |
