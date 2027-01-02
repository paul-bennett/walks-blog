# Site Lint Reference

When building in staging mode (`prebuild.py --staging`), `tools/prebuild.py` runs a suite of content, front-matter, walk-data, GPS, and media checks across every published/draft post (excluding `unpublished: true` posts).

Diagnostics are surfaced in two places:

1. **Web UI (`/maintenance/lint/`):** A unified table of posts with issues, filterable by severity (`error`, `warning`, `info`) and rule, with a compiler-style source inspector showing line numbers, squiggly underlines, interspersed diagnostic cards, and Prev/Next post stepping.
2. **Command line (`--lint`):** Prints compiler-style `file:line:col[-endcol]: severity[rule]: message` diagnostics directly to stdout:
   ```bash
   python3 themes/walks-blog/tools/prebuild.py --staging --lint
   ```
3. **VS Code Quick Fixes:** The problem matcher exposes diagnostic ranges so selecting an issue highlights its source value or token; missing values and file-level issues use a suitable insertion point or post context. A small development extension in `tools/vscode-walks-lint/` provides lightbulb actions to suppress any rule on a post, plus rule-specific fixes for `near-misses`, `location-warning`, `distance-discrepancy`, `ascent-discrepancy`, `duration-discrepancy`, `implausible-walk-stats` (duration swap), `duplicate-tags`, and scalar list-field types. Suggestions that require editorial judgment remain manual. See its README for how to launch it with an enclosing site workspace.

---

## Configuration (`hugo.toml`)

Optional `[params.lint]` settings customise thresholds and allow-lists:

```toml
[params.lint]
  # Additional custom front-matter keys accepted by `unknown-frontmatter-key`
  extraKeys = ["weather", "companions"]

  # Maximum bundle image size in MB before `oversized-image` triggers (default: 4.0)
  maxImageMB = 4.0

  # Extra legacy/staging hostnames flagged by `legacy-self-links`
  # (baseURL host and params.prelaunch.host are included automatically)
  legacyHosts = ["old.example.com", "staging.example.com"]
```

---

## Suppressing Rules Per Post (`maintenance_ignore`)

Any rule can be dismissed on a specific post by listing its rule ID in `maintenance_ignore` in that post's front matter:

```yaml
maintenance_ignore:
  - distance-discrepancy
  - missing-image-alt
```

You can also pass a single string (`maintenance_ignore: missing-track`) or suppress all advisory rules on a post with `maintenance_ignore: all` (or `true`).

> [!NOTE]
> `maintenance_ignore: [location-warning]` suppresses only advisory warnings inside `warn_radius_m`; actual EXIF/XMP GPS privacy stripping inside `strip_radius_m` (or when `strip_location: true` is set) is never disabled.

---

## Rule Summary

| Rule ID | Severity | Category | Summary |
| --- | --- | --- | --- |
| [`unknown-frontmatter-key`](#unknown-frontmatter-key) | `error` | Front matter | Unrecognised key in post front matter |
| [`invalid-frontmatter-type`](#invalid-frontmatter-type) | `error` | Front matter | Wrong YAML type, bad duration/date, or invalid DoBIH hill ID |
| [`invalid-maintenance-ignore`](#invalid-maintenance-ignore) | `warning` | Front matter | Typo or unrecognised rule name in `maintenance_ignore` |
| [`duplicate-permalink`](#duplicate-permalink) | `error` | Structure & Links | Two or more posts resolve to the same URL |
| [`broken-links`](#broken-links) | `error` | Structure & Links | Dead internal link, image, or `relref` target |
| [`unknown-category`](#unknown-category) | `error` | Taxonomy | Post category not defined in `data/taxonomy_tree.yaml` |
| [`uncategorised`](#uncategorised) | `error` | Taxonomy | Post has no categories assigned |
| [`duplicate-tags`](#duplicate-tags) | `error` | Taxonomy | Post `tags` list contains duplicate entries (case-/slug-insensitive) |
| [`invalid-ferry-spec`](#invalid-ferry-spec) | `error` | Walk & GPS | Malformed entry in front-matter `ferries` |
| [`distance-discrepancy`](#distance-discrepancy) | `warning` | Walk & GPS | Front-matter distance differs significantly from GPX/FIT track |
| [`ascent-discrepancy`](#ascent-discrepancy) | `warning` | Walk & GPS | Front-matter `ascent_m` differs significantly from GPX/FIT track |
| [`duration-discrepancy`](#duration-discrepancy) | `warning` | Walk & GPS | Front-matter duration differs significantly from GPX/FIT track |
| [`implausible-walk-stats`](#implausible-walk-stats) | `warning` | Walk & GPS | `moving_duration > elapsed_duration` or implausible walking pace |
| [`missing-walk-data`](#missing-walk-data) | `warning` | Walk & GPS | Walk post missing distance, ascent, or duration in front matter |
| [`missing-subtitle`](#missing-subtitle) | `warning` | Walk & GPS | Walk post (or `walk_legs` entry) missing `subtitle` |
| [`missing-track`](#missing-track) | `info` | Walk & GPS | Walk post has no `.gpx` or `.fit` file in its bundle |
| [`near-misses`](#near-misses) | `info` | Walk & GPS | Track passed close to an unclaimed DoBIH summit |
| [`location-warning`](#location-warning) | `warning` | Privacy | Photo or track lies inside an exclusion zone's warning radius |
| [`legacy-self-links`](#legacy-self-links) | `warning` | Media & Hygiene | Hardcoded `http(s)://` link to the site's own or legacy host |
| [`unused-bundle-file`](#unused-bundle-file) | `info` | Media & Hygiene | Image file in post bundle is never referenced in `index.md` |
| [`missing-image-alt`](#missing-image-alt) | `info` | Media & Hygiene | Image has empty alt text or alt text that repeats its filename |
| [`oversized-image`](#oversized-image) | `info` | Media & Hygiene | Bundle image exceeds `maxImageMB` (default 4 MB) |

---

## Front-Matter Schema & Types

### `unknown-frontmatter-key`
- **Severity:** `error`
- **What it checks:** Flags any front-matter key not in the built-in set of standard Hugo keys, `walks-blog` keys, and `[params.lint] extraKeys`. Catches silent typos like `subtile` or `distnace_mi` that Hugo would otherwise ignore.
- **Built-in accepted keys:**
  - *Hugo:* `title`, `date`, `lastmod`, `publishDate`, `expiryDate`, `draft`, `slug`, `url`, `aliases`, `summary`, `description`, `keywords`, `weight`, `type`, `layout`, `outputs`, `build`, `resources`, `params`, `markup`, `series`, `categories`, `tags`
  - *walks-blog:* `author`, `subtitle`, `start`, `end`, `distance_mi`, `distance_km`, `ascent_m`, `duration`, `moving_duration`, `elapsed_duration`, `walk_legs`, `walks`, `hills`, `hills_reviewed`, `ferries`, `tracks`, `lat`, `lon`, `colour`, `map_colour`, `track_colour`, `color`, `map_color`, `track_color`, `strip_location`, `unpublished`, `maintenance_ignore`, `mt_id`, `source`, `approximate`

**Example infraction:**
```yaml
---
title: "Harbour Town → Cliff Head"
date: 2025-05-01
subtile: "A breezy coastal leg"
---
```

**Fix:** Correct the spelling (or register intentional custom keys in `hugo.toml` under `[params.lint] extraKeys`):
```yaml
---
title: "Harbour Town → Cliff Head"
date: 2025-05-01
subtitle: "A breezy coastal leg"
---
```

---

### `invalid-frontmatter-type`
- **Severity:** `error`
- **What it checks:** Validates the YAML types and values of known front-matter keys:
  - **List fields** (`categories`, `tags`, `hills`, `aliases`, `ferries`, `walk_legs`, `walks`, `series`, `keywords`): must be a YAML list, not a scalar string or mapping.
  - **Numeric fields** (`distance_mi`, `distance_km`, `ascent_m`, `lat`, `lon`, `mt_id`, `weight`): must be a plain YAML number (`int` or `float`), not a string with units or a boolean.
  - **Duration fields** (`duration`, `moving_duration`, `elapsed_duration`): must match `H:MM` (quoted in YAML so YAML 1.1 parsers do not interpret them as sexagesimal integers).
  - **`date`:** must be present and parseable as a YAML date/datetime or ISO-8601 string.
  - **`hills`:** every entry must be an integer DoBIH hill ID that exists in the loaded DoBIH database (when DoBIH data is present).

**Example infraction:**
```yaml
---
title: "Harbour Town → Cliff Head"
date: "May 1st 2025"
categories: Coastwalk
distance_mi: "4.8 mi"
duration: "2h 10m"
hills: ["Ben Nevis", 999999]
---
```

**Fix:**
```yaml
---
title: "Harbour Town → Cliff Head"
date: 2025-05-01
categories: ["Coastwalk"]
distance_mi: 4.8
duration: "2:10"
hills: [253]
---
```

---

### `invalid-maintenance-ignore`
- **Severity:** `warning`
- **What it checks:** Validates every entry in `maintenance_ignore` against the set of known rule IDs and aliases (plus `all` / `*`). Catches typos that would leave a rule unexpectedly active.

**Example infraction:**
```yaml
maintenance_ignore:
  - missing-subtitles-typo
```

**Fix:** Use a recognised rule ID (see the [Rule Summary](#rule-summary) table):
```yaml
maintenance_ignore:
  - missing-subtitle
```

---

## Structure, Links & Taxonomy

### `duplicate-permalink`
- **Severity:** `error`
- **What it checks:** Detects when two or more posts resolve to the same permalink (`/YYYY/MM/DD/<slug>/`, case-insensitive). Hugo silently overwrites one page with the other when permalinks collide. Both colliding files are reported separately.

**Example infraction:**
Two bundles — `content/posts/2025/05/01/cliff-walk/index.md` and `content/posts/2025/05/01/coastal-walk/index.md` — both declare:
```yaml
date: 2025-05-01
slug: "cliff-walk"
```

**Fix:** Give one of the posts a unique `slug` (or remove the duplicate `slug:` so it falls back to the unique folder name):
```yaml
date: 2025-05-01
slug: "coastal-walk"
```

---

### `broken-links`
- **Severity:** `error`
- **What it checks:** Scans post bodies (ignoring fenced code blocks and inline code) for broken internal Markdown links, HTML `<a href>` / `<img src>`, Hugo `relref`/`ref` shortcodes, and missing local bundle files.

**Example infraction:**
```markdown
See [yesterday's stage](/2025/04/30/harbour-twn/) and ![view](missing-photo.jpg).
```

**Fix:** Correct the target path or filename:
```markdown
See [yesterday's stage](/2025/04/30/harbour-town/) and ![View from the harbour](harbour.jpg).
```

---

### `unknown-category`
- **Severity:** `error`
- **What it checks:** Flags any category in a post's `categories` list whose slug does not appear in `data/taxonomy_tree.yaml` (when `taxonomy_tree.yaml` is present).

**Example infraction:**
```yaml
categories: ["Pathfinders Walks"]
```

**Fix:** Match the canonical name in `data/taxonomy_tree.yaml` (or add the new category to `data/taxonomy_tree.yaml`):
```yaml
categories: ["Pathfinder Walks"]
```

---

### `uncategorised`
- **Severity:** `error`
- **What it checks:** Flags posts that have no categories assigned (`categories` missing or empty).

**Example infraction:**
```yaml
---
title: "Quick afternoon loop"
date: 2025-05-03
---
```

**Fix:** Assign at least one category (or suppress with `maintenance_ignore: [uncategorised]`):
```yaml
---
title: "Quick afternoon loop"
date: 2025-05-03
categories: ["Day Walks"]
---
```

---

## Walk & GPS Sanity

### `invalid-ferry-spec`
- **Severity:** `error`
- **What it checks:** Validates every item in front-matter `ferries`:
  - Must be a YAML mapping.
  - Must specify at least one locator: `gap`, `segment`, `start_km`/`end_km`, or `coords`.
  - If `start_km` or `end_km` is set, both must be numeric with `0 <= start_km < end_km`.
  - If `coords` is set, it must contain at least 2 valid `[lat, lon]` pairs.

**Example infraction:**
```yaml
ferries:
  - name: "Sound of Sleat"
    start_km: 12.5
    end_km: 8.0
```

**Fix:** Ensure `start_km < end_km` (or use `gap: 1`, `segment: 2`, or a valid `coords` list):
```yaml
ferries:
  - name: "Sound of Sleat"
    start_km: 8.0
    end_km: 12.5
```

---

### `distance-discrepancy`
- **Severity:** `warning`
- **What it checks:** Compares front-matter distance (`distance_mi` / `distance_km`) against the total distance computed from the post's GPX/FIT track(s) and flags significant mismatches.

**Example infraction:**
```yaml
# Track in bundle measures 9.4 mi
distance_mi: 4.9
```

**Fix:** Correct the front-matter distance, or if the GPS track was intentionally partial (e.g. flat battery), dismiss with `maintenance_ignore`:
```yaml
distance_mi: 9.4
# or, if track is known to be incomplete:
# maintenance_ignore: [distance-discrepancy]
```

---

### `ascent-discrepancy`
- **Severity:** `warning`
- **What it checks:** Compares front-matter `ascent_m` against the elevation gain derived from the post's GPX/FIT track(s). Triggers when the difference is both **greater than 150 m** and **greater than 50%** of the front-matter value. Commonly catches figures entered in feet instead of metres.

**Example infraction:**
```yaml
# GPX track records ~420 m ascent, but feet were entered by mistake
ascent_m: 1380
```

**Fix:** Convert `ascent_m` to metres (or add `maintenance_ignore: [ascent-discrepancy]` if the GPS barometric/SRTM data is known to be noisy):
```yaml
ascent_m: 420
```

---

### `duration-discrepancy`
- **Severity:** `warning`
- **What it checks:** Compares front-matter duration (`elapsed_duration`, `moving_duration`, or `duration`, including summed `walk_legs`) against the elapsed and moving durations derived from the post's GPX/FIT track(s). Triggers when the difference is both **greater than 20 minutes** and **greater than 25%** of the front-matter value. For posts specifying only `duration`, the check compares against whichever of track elapsed or moving time is closer.

**Example infraction:**
```yaml
# GPX track spans 3:45 elapsed (3:10 moving), but a typo entered 1:45
elapsed_duration: "1:45"
```

**Fix:** Correct the front-matter duration, omit it so it is derived automatically from the track, or dismiss with `maintenance_ignore: [duration-discrepancy]`:
```yaml
elapsed_duration: "3:45"
```

---

### `duplicate-tags`
- **Severity:** `error`
- **What it checks:** Verifies that every entry in a post's front-matter `tags` list is unique (matched case- and slug-insensitively, e.g. `"Coast"` and `"coast"`, or `"Wild Camping"` and `"wild-camping"`).

**Example infraction:**
```yaml
tags: ["Coast", "Munros", "coast"]
```

**Fix:** Remove the duplicate tag entry:
```yaml
tags: ["Coast", "Munros"]
```

---

### `implausible-walk-stats`
- **Severity:** `warning`
- **What it checks:** Two sanity checks on walk statistics:
  1. `moving_duration` exceeds `elapsed_duration` (often caused by swapping the two fields).
  2. Implied walking pace is below **0.5 mph** or above **6.5 mph** (checked for walks with front-matter distance `>= 0.5 mi` and duration `>= 15 min`), catching decimal-point typos in distance or duration.

**Example infraction:**
```yaml
distance_mi: 14.5
moving_duration: "5:20"
elapsed_duration: "4:10"
```

**Fix:**
```yaml
distance_mi: 14.5
moving_duration: "4:10"
elapsed_duration: "5:20"
```

---

### `missing-walk-data`
- **Severity:** `warning`
- **What it checks:** For posts in any category under `Walks` in `data/taxonomy_tree.yaml`, checks that front matter (or values automatically derived from the post's GPX/FIT track) provides:
  - Distance (`distance_mi` or `distance_km`)
  - Ascent (`ascent_m`)
  - Duration (`duration`, or both `moving_duration` and `elapsed_duration`)

  (For multi-leg posts using `walk_legs`, each leg may supply the fields instead.)

**Example infraction:**
```yaml
categories: ["Coastwalk"]
distance_mi: 8.2
moving_duration: "3:05"
```

**Fix:** Supply the missing `ascent_m` and `elapsed_duration` (or `duration`), or dismiss with `maintenance_ignore: [missing-walk-data]`:
```yaml
categories: ["Coastwalk"]
distance_mi: 8.2
ascent_m: 310
moving_duration: "3:05"
elapsed_duration: "3:45"
```

---

### `missing-subtitle`
- **Severity:** `warning`
- **What it checks:** Flags walk posts that have no front-matter `subtitle` (or `walk_legs` entries missing a `subtitle`).

**Example infraction:**
```yaml
title: "Harbour Town → Cliff Head"
date: 2025-05-01
distance_mi: 4.8
```

**Fix:**
```yaml
title: "Harbour Town → Cliff Head"
subtitle: "Sunshine and sea stacks along the headland"
date: 2025-05-01
distance_mi: 4.8
```

---

### `missing-track`
- **Severity:** `info`
- **What it checks:** Flags walk posts whose page bundle contains no `.gpx` or `.fit` track file.

**Example infraction:**
A walk post bundle at `content/posts/2025/05/01/cliff-walk/` containing only `index.md` and `.jpg` files.

**Fix:** Drop a `.gpx` or `.fit` track file into the bundle directory, or if no GPS track exists for that walk, suppress with:
```yaml
maintenance_ignore: [missing-track]
```

---

### `near-misses`
- **Severity:** `info`
- **What it checks:** Flags walks whose GPS track passed close to a DoBIH summit that was not automatically matched (and is not listed in `hills`). The Site Lint inspector offers a one-click `hills: [<id>]` snippet.

**Example infraction:**
A track passes 75 m from a summit (DoBIH `#1234`) without `1234` in `hills:`.

**Fix:** Claim the summit in front matter, ignore that specific summit, or dismiss all near-misses on the post:
```yaml
# If you bagged it:
hills: [1234]

# If you skirted past this specific summit:
hills_ignored: [1234]

# Or dismiss all near-misses on this post:
maintenance_ignore: [near-misses]
```

---

## Privacy

### `location-warning`
- **Severity:** `warning`
- **What it checks:** Flags geotagged bundle photos or GPX/FIT tracks that fall inside an exclusion zone's `warn_radius_m` (defined in `data/location_exclusions.yaml`).

**Example infraction:**
A post includes a photo taken 600 m from a configured home exclusion zone (`strip_radius_m: 250`, `warn_radius_m: 1000`).

**Fix:** Either enable full location stripping for the post, or dismiss the advisory warning if the location is safe to publish:
```yaml
# Strip all photo/track locations for this post:
strip_location: true

# Or acknowledge the advisory warning:
maintenance_ignore: [location-warning]
```

---

## Media, Accessibility & Migration Hygiene

### `legacy-self-links`
- **Severity:** `warning`
- **What it checks:** Scans post bodies (ignoring fenced/inline code) for hardcoded `http://` or `https://` URLs pointing to the site's own `baseURL` host, `params.prelaunch.host`, or any host listed in `[params.lint] legacyHosts`. Hardcoded absolute self-links break staging/localhost previews and domain migrations.

**Example infraction:**
```markdown
We visited [this headland before](https://old.example.com/2020/07/12/cliff-head/).
```

**Fix:** Use a root-relative path or Hugo `relref`:
```markdown
We visited [this headland before](/2020/07/12/cliff-head/).
```

---

### `unused-bundle-file`
- **Severity:** `info`
- **What it checks:** Scans each post's page bundle for image files (`.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`, `.svg`, `.avif`) that are never referenced in `index.md` (via Markdown images, HTML `<img>`, `{{< gallery >}}`, or front-matter `resources`).
- **Track files excluded:** `.gpx` and `.fit` files are **never** flagged, because `prebuild.py` automatically compiles all track files in a bundle into the post's map and elevation profile without requiring explicit references in `index.md`.

**Example infraction:**
`content/posts/2025/05/01/cliff-walk/IMG_9999.jpg` exists in the folder but is never mentioned in `index.md`.

**Fix:** Embed the photo in `index.md`, delete the unused file from the bundle, or dismiss with `maintenance_ignore: [unused-bundle-file]`.

---

### `missing-image-alt`
- **Severity:** `info`
- **What it checks:** Inspects Markdown `![alt](src)` and HTML `<img src="..." alt="...">` tags (ignoring fenced/inline code) and flags images whose alt text is:
  - **Empty** (`![](photo.jpg)` or `<img src="photo.jpg">`), **or**
  - **Filename-only** — merely repeating the image filename or stem (case-insensitive, ignoring surrounding `[...]` brackets, file extension, spaces, `-`, `_`, and `.`).

**Example infractions:**
```markdown
![](cliffs.jpg)
![cliffs.jpg](cliffs.jpg)
![my_cliff_photo](my_cliff_photo.jpg)
![[IMG_1234.JPG]](IMG_1234.JPG)
```

**Fix:** Write a brief descriptive caption for screen readers and hover/lightbox display:
```markdown
![Sunlight hitting the sea cliffs above the harbour](cliffs.jpg)
```

---

### `oversized-image`
- **Severity:** `info`
- **What it checks:** Flags bundle image files (`.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`, `.svg`, `.avif`) larger than `[params.lint] maxImageMB` (default **4.0 MB**), catching uncompressed camera originals before they bloat the published site.

**Example infraction:**
`content/posts/2025/05/01/cliff-walk/panorama.jpg` is 11.4 MB.

**Fix:** Resize or re-compress the image (for example to ~2000 px wide at JPEG quality 82–85), raise `[params.lint] maxImageMB` in `hugo.toml`, or dismiss with `maintenance_ignore: [oversized-image]`.
