---
title: "Acknowledgments"
---

This site draws on open data and open-source software maintained by generous communities of volunteers and public organisations. Many thanks to all of them:

## Theme & Build Toolkit

- **[walks-blog](https://github.com/paul-bennett/walks-blog)** — the Hugo theme and walking-blog build toolkit powering this site (route maps, elevation profiles, hill-bagging lists, walk statistics, EXIF photo mapping, and location privacy tools) was put together by me and is available on GitHub under the [Apache 2.0 licence](https://github.com/paul-bennett/walks-blog/blob/main/LICENSE) for anyone else who would like to reuse or adapt it for their own walking blog.

## Hill Data

- **[Database of British and Irish Hills (DoBIH)](https://www.hills-database.co.uk/)** {{< dobih-version >}} — summit names, heights, coordinates, and hill classifications (Munros, Corbetts, Grahams, Donalds, Wainwrights, Hewitts, Nuttalls, Marilyns, County Tops, and more). Licensed under [Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/).
- **[Hill Bagging](https://www.hill-bagging.co.uk/)** — the online home of the Database of British and Irish Hills, whose hill detail pages and CSV import/export format this site links to and supports.

## Mapping, Gazetteer & Location Data

- **[OpenStreetMap](https://www.openstreetmap.org/copyright)** — map data &copy; OpenStreetMap contributors, licensed under the [Open Database License (ODbL 1.0)](https://opendatacommons.org/licenses/odbl/). Place-name lookups outside Great Britain use [Nominatim](https://nominatim.org/).
- **[OpenTopoMap](https://opentopomap.org/)** — topographic map tiles rendered from OpenStreetMap and SRTM elevation data, licensed under [CC-BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/).
- **[Ordnance Survey](https://osdatahub.os.uk/)** — contains OS data &copy; Crown copyright and database right (OS Maps API and OS Names API).
- **[postcodes.io](https://postcodes.io/)** — free UK postcode geolocation API (MIT licence; backed by ONS Postcode Directory / OS Open Data under the [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/)), used to resolve UK postcodes for location exclusion zones.
- **[Leaflet](https://leafletjs.com/)** — open-source JavaScript library for interactive maps, released under the BSD 2-Clause licence.
- **[Leaflet.markercluster](https://github.com/Leaflet/Leaflet.markercluster)** — marker clustering plugin for Leaflet, released under the MIT licence.

## Site Generation & Tooling

- **[Hugo](https://gohugo.io/)** — static site generator, licensed under the Apache 2.0 licence.
- **[Python](https://www.python.org/)** — powers the pre-build, post-build, and import scripts (PSF licence), using **[PyYAML](https://pyyaml.org/)** (MIT licence) for YAML parsing, **[fitdecode](https://github.com/polyvertex/fitdecode)** (MIT licence) for decoding Garmin `.fit` track files, and **[Beautiful Soup](https://www.crummy.com/software/BeautifulSoup/)** (MIT licence) for HTML migration.
- **[Pandoc](https://pandoc.org/)** — used during the migration from Movable Type to convert historical posts to Markdown (GPL-2.0-or-later).
- **[Giscus](https://giscus.app/)** — optional comments system powered by GitHub Discussions, released under the MIT licence.
