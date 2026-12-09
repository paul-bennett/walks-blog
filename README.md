# walks-blog

A Hugo theme and Python pre/post-build pipeline for walking, long-distance trail, and UK hill-bagging blogs.

## Features

- **Chained long-distance walks:** Define hierarchical walk categories in `data/taxonomy_tree.yaml` with `chained: true` (automatic prev/next stage navigation and cumulative distance) and `completed: true` (shows `Stage X of Y` totals on finished trails while keeping ongoing walks incremental-build friendly).
- **GPX & Garmin FIT tracks:** Drop a `.gpx` or `.fit` file in a post bundle to render an interactive Leaflet map, elevation profile, track-derived start/end markers, and a sanitised GPX download (location, altitude, and time only).
- **Photo EXIF GPS markers & location privacy:** Automatically plots geotagged bundle photos on post maps with clickable thumbnail popups, and supports `strip_location: true` (on categories in `taxonomy_tree.yaml` or individual post front matter) to omit map locations and losslessly strip EXIF/XMP GPS metadata from published photos via `tools/postbuild.py`.
- **UK hill-bagging (DoBIH):** Tracks Munros, Corbetts, Marilyns, County Tops, etc., auto-matches hills from GPX/FIT tracks, and renders progress bars, interactive maps, sortable tables, and hill-bagging.co.uk CSV exports.
- **Selective incremental builds:** Renders the dynamic sidebar once into `/sidebar.html` and uses stable minified CSS/JS filenames so adding a post only updates genuinely impacted pages.
- **Calendar archives, staging preview & pull-based hosting:** Year/month/day calendar archives, staging-only Maintenance dashboard, and zero-credential pull-based deployment ([`docs/HOSTING.md`](docs/HOSTING.md)).

## Quick Start (Example Site)

Requires **Hugo Extended** (v0.140+, tested with v0.171.0) and **Python 3.12+** (`pip install pyyaml fitdecode`).

```bash
python3 tools/prebuild.py --root exampleSite
hugo server --source exampleSite --themesDir ..
```

## Using in Your Own Site Repo

Add `walks-blog` as a git submodule in your content repo:

```bash
git submodule add https://github.com/paul-bennett/walks-blog.git themes/walks-blog
```

Set `theme = "walks-blog"` in your site's `hugo.toml` (see `exampleSite/hugo.toml` for all supported options, including `params.featuredWalk`, `params.defaultAuthor`, and optional `params.prelaunch`), then build with:

```bash
python3 themes/walks-blog/tools/prebuild.py
hugo --minify --gc --destination public
python3 themes/walks-blog/tools/postbuild.py public
```

See [`docs/IMPORTING.md`](docs/IMPORTING.md) for front-matter conventions and [`docs/HOSTING.md`](docs/HOSTING.md) for pull-based hosting via GitHub Actions.
