/* Leaflet map & elevation profile helper for walk posts, walk landing pages, hill lists, and site map */
(function () {
  // Show a blue sticky banner at the top of the page on localhost or a configured pre-launch host
  (function showHostBanner() {
    const h = window.location.hostname.toLowerCase();
    const isLocal = h === "localhost" || h === "127.0.0.1" || h === "::1" || h === "[::1]" || h.endsWith(".localhost");
    const preMeta = document.querySelector('meta[name="prelaunch-banner"]');
    const preHost = preMeta ? (preMeta.dataset.host || "").toLowerCase() : "";
    const isPrelaunch = Boolean(preHost && h === preHost);
    if (!isLocal && !isPrelaunch) return;

    const banner = document.createElement("div");
    banner.className = "localhost-banner";
    if (isLocal) {
      banner.textContent = "LOCAL PREVIEW — served from " + window.location.host;
    } else {
      const preUrl = preMeta.dataset.url || "";
      const preText = preMeta.dataset.text || "Pre-launch preview site";
      if (preUrl && preText.includes("{url}")) {
        const parts = preText.split("{url}");
        banner.appendChild(document.createTextNode(parts[0]));
        const a = document.createElement("a");
        a.href = preUrl;
        a.textContent = preUrl;
        banner.appendChild(a);
        banner.appendChild(document.createTextNode(parts.slice(1).join("{url}")));
      } else {
        banner.textContent = preText;
      }
    }
    const staging = document.querySelector(".staging-banner");
    if (staging) {
      const wrap = document.createElement("div");
      wrap.className = "preview-banners";
      wrap.appendChild(banner);
      staging.parentNode.insertBefore(wrap, staging);
      wrap.appendChild(staging);
    } else {
      document.body.prepend(banner);
    }
  })();

  function initBaseLayers() {
    const osm = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
      maxZoom: 19,
    });
    const topo = L.tileLayer("https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenTopoMap (CC-BY-SA)",
      maxZoom: 17,
    });
    const layers = { OpenStreetMap: osm, OpenTopoMap: topo };
    return { defaultLayer: osm, layers };
  }

  function renderElevation(container, pts) {
    if (!container || !pts || pts.length < 2) return;
    const maxDist = pts[pts.length - 1][0] || 1;
    let minE = Infinity, maxE = -Infinity;
    pts.forEach((p) => { if (p[1] < minE) minE = p[1]; if (p[1] > maxE) maxE = p[1]; });
    const span = Math.max(10, maxE - minE);
    const W = 600, H = 120, pad = 10;
    const coords = pts.map(([d, e]) => {
      const x = pad + (d / maxDist) * (W - 2 * pad);
      const y = H - pad - ((e - minE) / span) * (H - 2 * pad);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    const area = `${pad},${H - pad} ` + coords.join(" ") + ` ${W - pad},${H - pad}`;
    container.innerHTML =
      `<div style="font-size:0.82rem;color:#a6a6a6;margin-bottom:4px;">Elevation profile: ${Math.round(minE).toLocaleString("en-GB")} m – ${Math.round(maxE).toLocaleString("en-GB")} m</div>` +
      `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">` +
      `<polygon points="${area}" fill="rgba(204,153,51,0.22)"/>` +
      `<polyline points="${coords.join(" ")}" fill="none" stroke="#cc9933" stroke-width="2"/>` +
      `</svg>`;
  }

  document.addEventListener("DOMContentLoaded", function () {
    if (typeof L === "undefined") return;

    function resolveRootUrl(root, url) {
      if (!url) return "";
      if (root && root !== "/" && url.startsWith("/") && !url.startsWith("//")) {
        return root + url.slice(1);
      }
      return url;
    }

    function escapeHtml(s) {
      return String(s || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function extractGeoJsonLines(gj) {
      const lines = [];
      function pushGeom(g) {
        if (!g) return;
        if (g.type === "LineString" && Array.isArray(g.coordinates) && g.coordinates.length >= 2) {
          lines.push(g.coordinates.map(function (c) { return L.latLng(c[1], c[0]); }));
        } else if (g.type === "MultiLineString" && Array.isArray(g.coordinates)) {
          g.coordinates.forEach(function (part) {
            if (Array.isArray(part) && part.length >= 2) {
              lines.push(part.map(function (c) { return L.latLng(c[1], c[0]); }));
            }
          });
        }
      }
      if (gj.type === "FeatureCollection" && Array.isArray(gj.features)) {
        gj.features.forEach(function (f) { pushGeom(f && f.geometry); });
      } else if (gj.type === "Feature") {
        pushGeom(gj.geometry);
      } else {
        pushGeom(gj);
      }
      return lines;
    }

    const ChevronTrackLayer = L.Layer.extend({
      initialize: function (lines, options) {
        this._lines = lines || [];
        this._step = (options && options.step) || 9;
        this._color = (options && options.color) || "#7c3aed";
      },
      onAdd: function (map) {
        this._map = map;
        const ns = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(ns, "svg");
        svg.setAttribute("class", "leaflet-zoom-hide map-chevron-layer");
        svg.style.position = "absolute";
        svg.style.pointerEvents = "none";

        const halo = document.createElementNS(ns, "path");
        halo.setAttribute("fill", "none");
        halo.setAttribute("stroke", "#ffffff");
        halo.setAttribute("stroke-width", "3.6");
        halo.setAttribute("stroke-opacity", "0.7");
        halo.setAttribute("stroke-linecap", "round");
        halo.setAttribute("stroke-linejoin", "round");

        const path = document.createElementNS(ns, "path");
        path.setAttribute("fill", "none");
        path.setAttribute("stroke", this._color);
        path.setAttribute("stroke-width", "2.1");
        path.setAttribute("stroke-linecap", "round");
        path.setAttribute("stroke-linejoin", "round");

        svg.appendChild(halo);
        svg.appendChild(path);
        this._svg = svg;
        this._halo = halo;
        this._path = path;

        map.getPanes().overlayPane.appendChild(svg);
        map.on("viewreset zoomend moveend", this._reset, this);
        this._reset();
      },
      onRemove: function (map) {
        map.off("viewreset zoomend moveend", this._reset, this);
        if (this._svg && this._svg.parentNode) {
          this._svg.parentNode.removeChild(this._svg);
        }
      },
      _reset: function () {
        if (!this._map || !this._svg) return;
        const map = this._map;
        const pad = 48;
        const size = map.getSize();
        const topLeft = map.containerPointToLayerPoint([-pad, -pad]);
        const w = size.x + pad * 2;
        const h = size.y + pad * 2;

        L.DomUtil.setPosition(this._svg, topLeft);
        this._svg.setAttribute("width", String(w));
        this._svg.setAttribute("height", String(h));
        this._svg.setAttribute("viewBox", `0 0 ${w} ${h}`);

        const step = this._step;
        const parts = [];
        for (let li = 0; li < this._lines.length; li++) {
          const line = this._lines[li];
          if (line.length < 2) continue;
          let carry = step * 0.5;
          let prev = map.latLngToLayerPoint(line[0]);
          let px = prev.x - topLeft.x;
          let py = prev.y - topLeft.y;
          for (let i = 1; i < line.length; i++) {
            const cur = map.latLngToLayerPoint(line[i]);
            const cx = cur.x - topLeft.x;
            const cy = cur.y - topLeft.y;
            const dx = cx - px;
            const dy = cy - py;
            const segLen = Math.hypot(dx, dy);
            if (segLen < 0.01) continue;
            const ux = dx / segLen;
            const uy = dy / segLen;
            const nx = -uy;
            const ny = ux;
            let dist = carry;
            while (dist <= segLen) {
              const x = px + ux * dist;
              const y = py + uy * dist;
              if (x >= -16 && x <= w + 16 && y >= -16 && y <= h + 16) {
                const tx = x + ux * 2.2;
                const ty = y + uy * 2.2;
                const bx = x - ux * 2.2;
                const by = y - uy * 2.2;
                const lx = bx + nx * 3.3;
                const ly = by + ny * 3.3;
                const rx = bx - nx * 3.3;
                const ry = by - ny * 3.3;
                parts.push(
                  `M${lx.toFixed(1)},${ly.toFixed(1)}L${tx.toFixed(1)},${ty.toFixed(1)}L${rx.toFixed(1)},${ry.toFixed(1)}`
                );
              }
              dist += step;
            }
            carry = dist - segLen;
            px = cx;
            py = cy;
          }
        }
        const d = parts.join("");
        this._halo.setAttribute("d", d);
        this._path.setAttribute("d", d);
      },
    });

    document.querySelectorAll(".walk-map[data-geojson]").forEach(function (el) {
      const { defaultLayer, layers } = initBaseLayers();
      const map = L.map(el, { layers: [defaultLayer] }).setView([54.5, -2.5], 6);
      L.control.layers(layers).addTo(map);
      const root = el.dataset.root || "";

      fetch(el.dataset.geojson)
        .then((r) => (r.ok ? r.json() : null))
        .then((gj) => {
          if (!gj) return;
          const allBounds = L.latLngBounds([]);

          if (gj.geometry || (gj.type === "FeatureCollection" && gj.features && gj.features.length)) {
            const layer = L.geoJSON(gj, {
              style: { color: "#7c3aed", weight: 2, opacity: 0.28 },
              onEachFeature: function (feature, lyr) {
                const p = feature.properties || {};
                if (p.title) {
                  const href = resolveRootUrl(root, p.url);
                  lyr.bindPopup(href ? `<a href="${href}">${escapeHtml(p.title)}</a>` : escapeHtml(p.title));
                }
              },
            }).addTo(map);
            const trackLines = extractGeoJsonLines(gj);
            if (trackLines.length) {
              new ChevronTrackLayer(trackLines, { step: 9, color: "#7c3aed" }).addTo(map);
            }
            if (layer.getBounds().isValid()) {
              allBounds.extend(layer.getBounds());
            }
          }

          const props = gj.properties || {};

          const cameraSvg =
            '<svg viewBox="0 0 24 24" aria-hidden="true">' +
            '<path d="M9 4 7.17 6H4a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-3.17L15 4H9zm3 13a4.5 4.5 0 1 1 0-9 4.5 4.5 0 0 1 0 9zm0-2.2a2.3 2.3 0 1 0 0-4.6 2.3 2.3 0 0 0 0 4.6z"/>' +
            "</svg>";

          const hillSvg =
            '<svg viewBox="0 0 24 24" aria-hidden="true">' +
            '<path d="M12 4 3 19h18L12 4zm0 4.2 3.3 5.5-1.9-1.1-1.4 1.5-1.4-1.5-1.9 1.1L12 8.2z"/>' +
            "</svg>";

          // Plot start/end place markers linking to /places/<slug>/
          if (Array.isArray(props.places)) {
            props.places.forEach(function (pl) {
              if (pl.lat == null || pl.lon == null) return;
              const isStart = pl.role === "start";
              const isBoth = pl.role === "start_end";
              const label = isBoth ? "S/E" : isStart ? "S" : "E";
              const roleText = isBoth ? "Start / End" : isStart ? "Start" : "End";
              const cls = isBoth ? "map-place-start map-place-both" : isStart ? "map-place-start" : "map-place-end";
              const icon = L.divIcon({
                className: `map-place-marker ${cls}`,
                html: `<span>${label}</span>`,
                iconSize: [24, 24],
                iconAnchor: [12, 12],
              });
              const href = resolveRootUrl(root, pl.url);
              const nameHtml = href ? `<a href="${href}">${escapeHtml(pl.name)}</a>` : escapeHtml(pl.name);
              const popupHtml = pl.name ? `<strong>${roleText}:</strong> ${nameHtml}` : `<strong>${roleText}</strong>`;
              const titleText = pl.name ? `${roleText}: ${pl.name}` : roleText;
              L.marker([pl.lat, pl.lon], { icon, title: titleText })
                .bindPopup(popupHtml)
                .addTo(map);
              allBounds.extend([pl.lat, pl.lon]);
            });
          }

          // Plot visited hill summit markers linking to /hills/<slug>/
          if (Array.isArray(props.hills)) {
            props.hills.forEach(function (h) {
              if (h.lat == null || h.lon == null) return;
              const icon = L.divIcon({
                className: "map-hill-marker",
                html: hillSvg,
                iconSize: [24, 24],
                iconAnchor: [12, 12],
              });
              const href = resolveRootUrl(root, h.url);
              const nameHtml = href ? `<a href="${href}">${escapeHtml(h.name)}</a>` : escapeHtml(h.name);
              const heightParts = [];
              if (h.metres) heightParts.push(`${Math.round(h.metres).toLocaleString("en-GB")} m`);
              if (h.feet) heightParts.push(`(${Math.round(h.feet).toLocaleString("en-GB")} ft)`);
              const heightHtml = heightParts.length ? `<br>${heightParts.join(" ")}` : "";
              const titleText = h.metres ? `${h.name} (${Math.round(h.metres)} m)` : h.name;
              L.marker([h.lat, h.lon], { icon, title: titleText })
                .bindPopup(`<strong>${nameHtml}</strong>${heightHtml}`)
                .addTo(map);
              allBounds.extend([h.lat, h.lon]);
            });
          }

          // Plot photo EXIF GPS markers with clickable thumbnail popups
          if (Array.isArray(props.photos)) {
            props.photos.forEach(function (ph) {
              if (ph.lat == null || ph.lon == null) return;
              const icon = L.divIcon({
                className: "map-photo-marker",
                html: cameraSvg,
                iconSize: [24, 24],
                iconAnchor: [12, 12],
              });
              const imgUrl = resolveRootUrl(root, ph.url);
              const cap = escapeHtml(ph.caption || ph.file || "Photo");
              const popupHtml =
                `<div class="map-photo-popup">` +
                `<a href="${imgUrl}" target="_blank" rel="noopener"><img src="${imgUrl}" alt="${cap}" loading="lazy"></a>` +
                `<div class="map-photo-caption">${cap}</div>` +
                `</div>`;
              L.marker([ph.lat, ph.lon], { icon, title: ph.caption || ph.file || "Photo" })
                .bindPopup(popupHtml, { maxWidth: 240 })
                .addTo(map);
              allBounds.extend([ph.lat, ph.lon]);
            });
          }

          if (allBounds.isValid()) {
            map.fitBounds(allBounds, { padding: [24, 24], maxZoom: 15 });
          }
          if (props.elevation && el.dataset.elevationId) {
            const chartEl = document.getElementById(el.dataset.elevationId);
            renderElevation(chartEl, props.elevation);
          }
        })
        .catch(() => {});
    });

    const photoMapCameraSvg =
      '<svg viewBox="0 0 24 24" aria-hidden="true">' +
      '<path d="M9 4 7.17 6H4a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-3.17L15 4H9zm3 13a4.5 4.5 0 1 1 0-9 4.5 4.5 0 0 1 0 9zm0-2.2a2.3 2.3 0 1 0 0-4.6 2.3 2.3 0 0 0 0 4.6z"/>' +
      "</svg>";

    document.querySelectorAll(".walk-map[data-photo-map]").forEach(function (el) {
      const { defaultLayer, layers } = initBaseLayers();
      const map = L.map(el, { layers: [defaultLayer] }).setView([54.5, -2.5], 6);
      L.control.layers(layers).addTo(map);
      const root = el.dataset.root || "";

      fetch(el.dataset.photoMap)
        .then((r) => (r.ok ? r.json() : null))
        .then((data) => {
          if (!data) return;
          const photos = Array.isArray(data) ? data : (data.photos || []);
          const zones = Array.isArray(data) ? [] : (data.zones || []);
          const allBounds = L.latLngBounds([]);

          // Draw exclusion (strip) and warning zone circles
          zones.forEach(function (z) {
            if (z.lat == null || z.lon == null) return;
            const pc = z.postcode ? ` (${escapeHtml(z.postcode)})` : "";
            const label = escapeHtml(z.label || "Exclusion zone") + pc;
            if (z.warn_radius_m && z.warn_radius_m > (z.strip_radius_m || 0)) {
              const warnCircle = L.circle([z.lat, z.lon], {
                radius: z.warn_radius_m,
                color: "#d97706",
                fillColor: "#d97706",
                fillOpacity: 0.08,
                weight: 1.5,
                dashArray: "6 4",
              })
                .bindPopup(`<strong>Warning zone:</strong> ${label}<br>Radius: ${Number(z.warn_radius_m).toLocaleString("en-GB")} m`)
                .addTo(map);
              allBounds.extend(warnCircle.getBounds());
            }
            if (z.strip_radius_m) {
              const stripCircle = L.circle([z.lat, z.lon], {
                radius: z.strip_radius_m,
                color: "#dc2626",
                fillColor: "#dc2626",
                fillOpacity: 0.16,
                weight: 2,
              })
                .bindPopup(`<strong>Exclusion zone:</strong> ${label}<br>Strip radius: ${Number(z.strip_radius_m).toLocaleString("en-GB")} m`)
                .addTo(map);
              allBounds.extend(stripCircle.getBounds());
            }
          });

          if (photos.length) {
            const group =
              typeof L.markerClusterGroup === "function"
                ? L.markerClusterGroup({
                    maxClusterRadius: 45,
                    spiderfyOnMaxZoom: true,
                    showCoverageOnHover: false,
                    iconCreateFunction: function (cluster) {
                      const count = cluster.getChildCount();
                      const hasWarn = cluster.getAllChildMarkers().some(function (m) {
                        return Boolean(m.options && m.options.isWarning);
                      });
                      const size = count >= 100 ? 36 : count >= 10 ? 32 : 28;
                      const cls = hasWarn ? "map-photo-cluster map-photo-cluster-warn" : "map-photo-cluster";
                      return L.divIcon({
                        html: `<span>${count}</span>`,
                        className: cls,
                        iconSize: [size, size],
                        iconAnchor: [size / 2, size / 2],
                      });
                    },
                  })
                : L.featureGroup();

            photos.forEach(function (ph) {
              if (ph.lat == null || ph.lon == null) return;
              const cls = ph.warning ? "map-photo-marker map-photo-marker-warn" : "map-photo-marker";
              const icon = L.divIcon({
                className: cls,
                html: photoMapCameraSvg,
                iconSize: [24, 24],
                iconAnchor: [12, 12],
              });
              const imgUrl = resolveRootUrl(root, ph.url);
              const postUrl = resolveRootUrl(root, ph.post_url);
              const cap = escapeHtml(ph.caption || ph.file || "Photo");
              const postLink = postUrl
                ? `<a href="${postUrl}">${escapeHtml(ph.post_title || ph.post_url)}</a>`
                : escapeHtml(ph.post_title || "");
              const dateStr = ph.date ? ` &middot; ${escapeHtml(ph.date)}` : "";
              const warnHtml = ph.warning ? `<div class="map-photo-warn">${escapeHtml(ph.warning)}</div>` : "";
              const popupHtml =
                `<div class="map-photo-popup">` +
                `<a href="${imgUrl}" target="_blank" rel="noopener"><img src="${imgUrl}" alt="${cap}" loading="lazy"></a>` +
                `<div class="map-photo-caption">${cap}</div>` +
                `<div class="map-photo-meta">${postLink}${dateStr}</div>` +
                warnHtml +
                `</div>`;
              const marker = L.marker([ph.lat, ph.lon], {
                icon,
                title: ph.caption || ph.file || "Photo",
                isWarning: Boolean(ph.warning),
              }).bindPopup(popupHtml, { maxWidth: 250 });
              group.addLayer(marker);
              allBounds.extend([ph.lat, ph.lon]);
            });

            map.addLayer(group);
          }

          if (allBounds.isValid()) {
            map.fitBounds(allBounds, { padding: [24, 24], maxZoom: 14 });
          }
        })
        .catch(() => {});
    });

    document.querySelectorAll(".walk-map[data-points]").forEach(function (el) {
      const { defaultLayer, layers } = initBaseLayers();
      const map = L.map(el, { layers: [defaultLayer] }).setView([55.5, -4.0], 6);
      L.control.layers(layers).addTo(map);
      try {
        const pts = JSON.parse(el.dataset.points || "[]");
        const bounds = [];
        pts.forEach((p) => {
          if (p.lat == null || p.lon == null) return;
          bounds.push([p.lat, p.lon]);
          const color = p.bagged ? "#6db87a" : "#cc9933";
          const m = L.circleMarker([p.lat, p.lon], { radius: 5, color, fillColor: color, fillOpacity: 0.85 }).addTo(map);
          const link = p.url ? `<a href="${p.url}">${p.name}</a>` : p.name;
          m.bindPopup(`${link}${p.metres ? " (" + Number(p.metres).toLocaleString("en-GB") + " m)" : ""}`);
        });
        if (bounds.length) map.fitBounds(bounds, { padding: [24, 24], maxZoom: 12 });
      } catch (e) {}
    });
  });

  // Close open category parent popovers when clicking elsewhere or pressing Escape
  document.addEventListener("click", function (ev) {
    document.querySelectorAll("details.cat-popover[open]").forEach(function (d) {
      if (!d.contains(ev.target)) d.removeAttribute("open");
    });
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") {
      document.querySelectorAll("details.cat-popover[open]").forEach(function (d) {
        d.removeAttribute("open");
      });
    }
  });

  // Client-side column sorting for tables marked with data-sortable
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("table[data-sortable]").forEach(function (table) {
      const tbody = table.tBodies[0];
      if (!tbody) return;
      const headers = Array.from(table.querySelectorAll("thead th"));
      Array.from(tbody.rows).forEach(function (row, i) {
        row.dataset.origIdx = String(i);
      });

      function sortBy(colIdx, th) {
        const cur = th.getAttribute("aria-sort");
        const defDir = th.dataset.sortDefault === "desc" ? "descending" : "ascending";
        const nextDir = cur === "ascending" ? "descending" : cur === "descending" ? "ascending" : defDir;
        const mult = nextDir === "ascending" ? 1 : -1;
        const isNum = th.dataset.sortType === "num";

        headers.forEach(function (h) {
          h.setAttribute("aria-sort", h === th ? nextDir : "none");
        });

        const rows = Array.from(tbody.rows);
        rows.sort(function (a, b) {
          const cellA = a.cells[colIdx];
          const cellB = b.cells[colIdx];
          const valA = (cellA && cellA.dataset.sort !== undefined ? cellA.dataset.sort : (cellA ? cellA.textContent : "")).trim();
          const valB = (cellB && cellB.dataset.sort !== undefined ? cellB.dataset.sort : (cellB ? cellB.textContent : "")).trim();

          // Always push empty values (e.g. unbagged First Ascent) to the bottom
          if (valA === "" && valB === "") return Number(a.dataset.origIdx) - Number(b.dataset.origIdx);
          if (valA === "") return 1;
          if (valB === "") return -1;

          let cmp = 0;
          if (isNum) {
            cmp = parseFloat(valA) - parseFloat(valB);
          } else {
            cmp = valA.localeCompare(valB, undefined, { numeric: true, sensitivity: "base" });
          }
          if (cmp !== 0) return cmp * mult;
          return Number(a.dataset.origIdx) - Number(b.dataset.origIdx);
        });

        const frag = document.createDocumentFragment();
        rows.forEach(function (r) { frag.appendChild(r); });
        tbody.appendChild(frag);
      }

      headers.forEach(function (th, colIdx) {
        th.addEventListener("click", function () { sortBy(colIdx, th); });
        th.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            sortBy(colIdx, th);
          }
        });
      });
    });
  });

  // Load shared sidebar fragment (/sidebar.html) so dynamic counts don't dirty every HTML page
  (function loadSidebar() {
    const aside = document.getElementById("site-sidebar");
    if (!aside || !aside.dataset.sidebar) return;
    const root = aside.dataset.root || "";
    fetch(aside.dataset.sidebar)
      .then((r) => (r.ok ? r.text() : null))
      .then((html) => {
        if (!html) return;
        const tpl = document.createElement("template");
        tpl.innerHTML = html;
        if (root) {
          tpl.content.querySelectorAll("a[href]").forEach(function (a) {
            const href = a.getAttribute("href");
            if (href && !/^(?:[a-z][a-z0-9+.-]*:|\/\/|\/|#)/i.test(href)) {
              a.setAttribute("href", root + href);
            }
          });
        }
        aside.innerHTML = "";
        aside.appendChild(tpl.content);
      })
      .catch(() => {});
  })();
})();
