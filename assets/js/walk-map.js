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
      const preUrl = (preMeta.dataset.url || "").trim();
      const safePreUrl = /^(https?:\/\/|\/(?!\/))/i.test(preUrl) ? preUrl : "";
      const preText = preMeta.dataset.text || "Pre-launch preview site";
      if (safePreUrl && preText.includes("{url}")) {
        const parts = preText.split("{url}");
        banner.appendChild(document.createTextNode(parts[0]));
        const a = document.createElement("a");
        a.href = safePreUrl;
        a.textContent = safePreUrl;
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

  const KM_PER_MILE = 1.609344;
  const FT_PER_M = 3.28084;

  // URL fragment (#key=value&...) helpers for map & hill pre-filtering and live address-bar sync
  function parseFilterHash(hashStr) {
    const raw = String(hashStr != null ? hashStr : window.location.hash || "").replace(/^#/, "").trim();
    // Ignore empty fragments and plain in-page anchors (no "=")
    if (!raw || !raw.includes("=")) return null;
    try {
      return new URLSearchParams(raw);
    } catch (e) {
      return null;
    }
  }

  function slugifyFilterToken(str) {
    return String(str || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "");
  }

  function parseYearsFromHash(raw, validYears) {
    const out = new Set();
    if (!raw) return out;
    const validSet = validYears instanceof Set ? validYears : new Set(validYears || []);
    String(raw)
      .split(",")
      .forEach(function (part) {
        const tok = part.trim();
        if (!tok) return;
        const rangeMatch = /^(\d{4})-(\d{4})$/.exec(tok);
        if (rangeMatch) {
          let a = parseInt(rangeMatch[1], 10);
          let b = parseInt(rangeMatch[2], 10);
          if (a > b) {
            const tmp = a;
            a = b;
            b = tmp;
          }
          if (b - a <= 200) {
            for (let y = a; y <= b; y++) {
              const ys = String(y);
              if (validSet.has(ys)) out.add(ys);
            }
          }
        } else if (/^\d{4}$/.test(tok) && validSet.has(tok)) {
          out.add(tok);
        }
      });
    return out;
  }

  function writeFilterHash(pairs) {
    // Keep commas unencoded for readable shareable URLs (#years=2019,2020,2021)
    const parts = [];
    pairs.forEach(function (kv) {
      const k = kv[0];
      const v = kv[1];
      if (v != null && String(v) !== "") {
        parts.push(encodeURIComponent(k) + "=" + encodeURIComponent(String(v)).replace(/%2C/gi, ","));
      }
    });
    const base = window.location.pathname + window.location.search;
    const target = parts.length ? base + "#" + parts.join("&") : base;
    if (window.location.pathname + window.location.search + window.location.hash !== target) {
      try {
        window.history.replaceState(null, "", target);
      } catch (e) {}
    }
  }

  function niceTicks(minVal, maxVal, targetCount) {
    const span = Math.max(1e-6, maxVal - minVal);
    const rawStep = span / Math.max(1, targetCount);
    const mag = Math.pow(10, Math.floor(Math.log10(rawStep)));
    const norm = rawStep / mag;
    let step;
    if (norm <= 1.2) step = 1 * mag;
    else if (norm <= 2.5) step = 2 * mag;
    else if (norm <= 5.5) step = 5 * mag;
    else step = 10 * mag;
    const start = Math.floor(minVal / step) * step;
    const end = Math.ceil(maxVal / step) * step;
    const ticks = [];
    for (let v = start; v <= end + step * 0.001; v += step) {
      ticks.push(Number(v.toFixed(6)));
    }
    return { ticks, min: start, max: end, step };
  }

  function niceTimeTicks(minSec, maxSec, targetCount, isWall) {
    const span = Math.max(60, maxSec - minSec);
    const steps = [60, 120, 300, 600, 900, 1200, 1800, 3600, 7200, 10800, 14400, 21600];
    let step = steps[steps.length - 1];
    for (let i = 0; i < steps.length; i++) {
      if (span / steps[i] <= targetCount + 1) {
        step = steps[i];
        break;
      }
    }
    const ticks = [];
    if (isWall) {
      // Align wall-clock ticks to clean local-time multiples of `step`
      const d0 = new Date(minSec * 1000);
      const tzOffsetSec = d0.getTimezoneOffset() * 60;
      const localMin = minSec - tzOffsetSec;
      const localMax = maxSec - tzOffsetSec;
      const firstLocal = Math.ceil(localMin / step) * step;
      for (let lv = firstLocal; lv <= localMax + 0.5; lv += step) {
        ticks.push(lv + tzOffsetSec);
      }
      if (!ticks.length) ticks.push(minSec, maxSec);
    } else {
      for (let v = 0; v <= maxSec + 0.5; v += step) {
        ticks.push(v);
      }
    }
    return { ticks, step };
  }

  function formatElapsed(sec) {
    const s = Math.max(0, Math.round(sec));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    return `${h}:${String(m).padStart(2, "0")}`;
  }

  function formatWallTime(epochSec) {
    const d = new Date(epochSec * 1000);
    return d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });
  }

  function formatDistTick(v, step) {
    if (step >= 1) return String(Math.round(v));
    if (step >= 0.1) return v.toFixed(1);
    return v.toFixed(2);
  }

  function buildLineDistanceLookup(trackLines) {
    if (!trackLines || !trackLines.length) return null;
    const pts = [];
    let total = 0;
    for (let li = 0; li < trackLines.length; li++) {
      const line = trackLines[li];
      for (let i = 0; i < line.length; i++) {
        const ll = line[i];
        if (pts.length > 0 && i > 0) {
          total += pts[pts.length - 1].ll.distanceTo(ll);
        }
        pts.push({ ll, dist: total });
      }
    }
    return pts.length >= 2 && total > 0 ? { pts, total } : null;
  }

  function lookupLatLngByFraction(lookup, frac) {
    if (!lookup) return null;
    const target = Math.max(0, Math.min(1, frac)) * lookup.total;
    const arr = lookup.pts;
    let lo = 0, hi = arr.length - 1;
    while (lo < hi - 1) {
      const mid = (lo + hi) >> 1;
      if (arr[mid].dist <= target) lo = mid;
      else hi = mid;
    }
    const a = arr[lo], b = arr[hi];
    const seg = b.dist - a.dist;
    const t = seg > 0 ? (target - a.dist) / seg : 0;
    return [
      a.ll.lat + (b.ll.lat - a.ll.lat) * t,
      a.ll.lng + (b.ll.lng - a.ll.lng) * t,
    ];
  }

  function resolveRootUrl(root, url) {
    if (!url) return "";
    const trimmed = String(url).trim();
    if (!trimmed || trimmed.startsWith("//")) return "";
    if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(trimmed) && !/^https?:/i.test(trimmed)) {
      return "";
    }
    if (root && root !== "/" && trimmed.startsWith("/")) {
      return root + trimmed.slice(1);
    }
    return trimmed;
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function hexToRgba(hex, alpha) {
    const m = /^#?([0-9a-f]{6}|[0-9a-f]{3})$/i.exec(String(hex || "").trim());
    if (!m) return `rgba(204,153,51,${alpha})`;
    let h = m[1];
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    const r = parseInt(h.slice(0, 2), 16);
    const g = parseInt(h.slice(2, 4), 16);
    const b = parseInt(h.slice(4, 6), 16);
    return `rgba(${r},${g},${b},${alpha})`;
  }

  function renderElevation(container, pts, map, trackLines, elevSegments, elevGaps, hills, root, elevGapLabels, elevSegStyles, legCallbacks) {
    if (!container || !pts || pts.length < 2) return null;
    const hillList = Array.isArray(hills) ? hills.filter((h) => h && h.lat != null && h.lon != null) : [];
    const rootPrefix = root || "";
    const rawSegs =
      Array.isArray(elevSegments) && elevSegments.length > 1
        ? elevSegments.filter((s) => Array.isArray(s) && s.length >= 2)
        : [pts];
    const isMultiSeg = rawSegs.length > 1;
    const gapsKm = Array.isArray(elevGaps) ? elevGaps : [];
    const gapLabels = Array.isArray(elevGapLabels) ? elevGapLabels : [];
    const rawSegStyles =
      Array.isArray(elevSegStyles) && elevSegStyles.length === rawSegs.length
        ? elevSegStyles
        : null;
    const hasLegStyles = Boolean(rawSegStyles);

    const distinctLegStyles = [];
    const seenLegStyleKeys = new Set();
    let hasDefaultLeg = false;
    let hasNonDefaultLeg = false;
    if (rawSegStyles) {
      rawSegStyles.forEach((st) => {
        if (!st) return;
        if (st.is_default) hasDefaultLeg = true;
        else hasNonDefaultLeg = true;
        const key = String(st.style || "walk");
        if (!seenLegStyleKeys.has(key)) {
          seenLegStyleKeys.add(key);
          distinctLegStyles.push(st);
        }
      });
    }
    const canFilterLegs = hasLegStyles && ((hasDefaultLeg && hasNonDefaultLeg) || distinctLegStyles.length > 1);
    let legFilter = "all";
    let highlightedStyle = null;
    let applyHighlightFn = function () {};

    const VALID_Y_METRICS = new Set(["off", "ele_m", "ele_ft", "spd_mph", "spd_kmh", "pace_mi", "pace_km", "temp_c", "temp_f"]);

    let leftMetric = "ele_m";
    let rightMetricPref = null; // null => auto ("temp_c" when temp recorded, else "off")
    let xMode = "mi";
    try {
      const savedL = window.localStorage && window.localStorage.getItem("walks-blog-elev-left");
      if (savedL && VALID_Y_METRICS.has(savedL)) {
        leftMetric = savedL;
      } else {
        const legacyY = window.localStorage && window.localStorage.getItem("walks-blog-elev-yunit");
        if (legacyY === "ft") leftMetric = "ele_ft";
      }
      const savedR = window.localStorage && window.localStorage.getItem("walks-blog-elev-right");
      if (savedR && VALID_Y_METRICS.has(savedR)) {
        rightMetricPref = savedR;
      } else {
        const legacyT = window.localStorage && window.localStorage.getItem("walks-blog-elev-tunit");
        if (legacyT === "F") rightMetricPref = "temp_f";
        else if (legacyT === "off") rightMetricPref = "off";
      }
      const savedX = window.localStorage && window.localStorage.getItem("walks-blog-elev-xmode");
      if (savedX === "mi" || savedX === "km" || savedX === "elapsed" || savedX === "wall") {
        xMode = savedX;
      } else {
        const legacy = window.localStorage && window.localStorage.getItem("walks-blog-elev-unit");
        if (legacy === "mi" || legacy === "km") xMode = legacy;
      }
    } catch (_) {}

    function formatPace(minVal) {
      const totalSec = Math.max(0, Math.round(minVal * 60));
      const m = Math.floor(totalSec / 60);
      const s = totalSec % 60;
      return `${m}:${String(s).padStart(2, "0")}`;
    }

    function isMetricAvailable(m, hasSpeed, hasTemp) {
      if (m === "off" || m === "ele_m" || m === "ele_ft") return true;
      if (m === "spd_mph" || m === "spd_kmh" || m === "pace_mi" || m === "pace_km") return hasSpeed;
      if (m === "temp_c" || m === "temp_f") return hasTemp;
      return false;
    }

    function getMetricSpec(m) {
      switch (m) {
        case "ele_m":
          return {
            key: m,
            family: "ele",
            axisLabel: "Height (m)",
            summaryName: "Elevation",
            inverted: false,
            secColour: "#cc9933",
            secLabelColour: "#e5c158",
            secSelectClass: " elevation-select-elev-sec",
            valueOf: (pt) => (typeof pt[1] === "number" && isFinite(pt[1]) ? pt[1] : null),
            formatTick: (v) => Math.round(v).toLocaleString("en-GB"),
            formatHover: (v) => `${Math.round(v).toLocaleString("en-GB")} m`,
            formatReadout: (v) => `${Math.round(v).toLocaleString("en-GB")} m`,
            formatRange: (lo, hi) => `${Math.round(lo).toLocaleString("en-GB")}–${Math.round(hi).toLocaleString("en-GB")} m`,
          };
        case "ele_ft":
          return {
            key: m,
            family: "ele",
            axisLabel: "Height (ft)",
            summaryName: "Elevation",
            inverted: false,
            secColour: "#cc9933",
            secLabelColour: "#e5c158",
            secSelectClass: " elevation-select-elev-sec",
            valueOf: (pt) => (typeof pt[1] === "number" && isFinite(pt[1]) ? pt[1] * FT_PER_M : null),
            formatTick: (v) => Math.round(v).toLocaleString("en-GB"),
            formatHover: (v) => `${Math.round(v).toLocaleString("en-GB")} ft`,
            formatReadout: (v) => `${Math.round(v).toLocaleString("en-GB")} ft`,
            formatRange: (lo, hi) => `${Math.round(lo).toLocaleString("en-GB")}–${Math.round(hi).toLocaleString("en-GB")} ft`,
          };
        case "spd_mph":
          return {
            key: m,
            family: "spd",
            axisLabel: "Speed (mph)",
            summaryName: "Speed",
            inverted: false,
            secColour: "#38bdf8",
            secLabelColour: "#7dd3fc",
            secSelectClass: " elevation-select-speed",
            valueOf: (_pt, kmh) => (kmh != null && isFinite(kmh) ? kmh / KM_PER_MILE : null),
            formatTick: (v, step) => (step < 1 ? v.toFixed(1) : String(Math.round(v))),
            formatHover: (v) => `${v.toFixed(1)} mph`,
            formatReadout: (v) => `${v.toFixed(1)} mph`,
            formatRange: (lo, hi) => `${lo.toFixed(1)}–${hi.toFixed(1)} mph`,
          };
        case "spd_kmh":
          return {
            key: m,
            family: "spd",
            axisLabel: "Speed (km/h)",
            summaryName: "Speed",
            inverted: false,
            secColour: "#38bdf8",
            secLabelColour: "#7dd3fc",
            secSelectClass: " elevation-select-speed",
            valueOf: (_pt, kmh) => (kmh != null && isFinite(kmh) ? kmh : null),
            formatTick: (v, step) => (step < 1 ? v.toFixed(1) : String(Math.round(v))),
            formatHover: (v) => `${v.toFixed(1)} km/h`,
            formatReadout: (v) => `${v.toFixed(1)} km/h`,
            formatRange: (lo, hi) => `${lo.toFixed(1)}–${hi.toFixed(1)} km/h`,
          };
        case "pace_mi":
          return {
            key: m,
            family: "spd",
            axisLabel: "Pace (min/mi)",
            summaryName: "Pace",
            inverted: true,
            secColour: "#38bdf8",
            secLabelColour: "#7dd3fc",
            secSelectClass: " elevation-select-speed",
            valueOf: (_pt, kmh) => {
              if (kmh == null || !isFinite(kmh)) return null;
              const mph = kmh / KM_PER_MILE;
              if (mph < 0.35) return null;
              return Math.min(60, 60 / mph);
            },
            formatTick: (v) => formatPace(v),
            formatHover: (v) => `${formatPace(v)}/mi`,
            formatReadout: (v) => `${formatPace(v)} /mi`,
            formatRange: (lo, hi) => `${formatPace(lo)}–${formatPace(hi)} /mi`,
          };
        case "pace_km":
          return {
            key: m,
            family: "spd",
            axisLabel: "Pace (min/km)",
            summaryName: "Pace",
            inverted: true,
            secColour: "#38bdf8",
            secLabelColour: "#7dd3fc",
            secSelectClass: " elevation-select-speed",
            valueOf: (_pt, kmh) => {
              if (kmh == null || !isFinite(kmh) || kmh < 0.55) return null;
              return Math.min(40, 60 / kmh);
            },
            formatTick: (v) => formatPace(v),
            formatHover: (v) => `${formatPace(v)}/km`,
            formatReadout: (v) => `${formatPace(v)} /km`,
            formatRange: (lo, hi) => `${formatPace(lo)}–${formatPace(hi)} /km`,
          };
        case "temp_c":
          return {
            key: m,
            family: "temp",
            axisLabel: "Temp (°C)",
            summaryName: "Temperature",
            inverted: false,
            secColour: "#a78bfa",
            secLabelColour: "#c4b5fd",
            secSelectClass: " elevation-select-temp",
            valueOf: (pt) => (pt.length >= 6 && typeof pt[5] === "number" && isFinite(pt[5]) ? pt[5] : null),
            formatTick: (v) => String(Math.round(v)),
            formatHover: (v) => `${v.toFixed(1)}°C`,
            formatReadout: (v) => `${v.toFixed(1)} °C`,
            formatRange: (lo, hi) => `${lo.toFixed(1)}–${hi.toFixed(1)} °C`,
          };
        case "temp_f":
          return {
            key: m,
            family: "temp",
            axisLabel: "Temp (°F)",
            summaryName: "Temperature",
            inverted: false,
            secColour: "#a78bfa",
            secLabelColour: "#c4b5fd",
            secSelectClass: " elevation-select-temp",
            valueOf: (pt) => (pt.length >= 6 && typeof pt[5] === "number" && isFinite(pt[5]) ? pt[5] * 1.8 + 32 : null),
            formatTick: (v) => String(Math.round(v)),
            formatHover: (v) => `${v.toFixed(1)}°F`,
            formatReadout: (v) => `${v.toFixed(1)} °F`,
            formatRange: (lo, hi) => `${lo.toFixed(1)}–${hi.toFixed(1)} °F`,
          };
        default:
          return null;
      }
    }

    function computeSegmentSpeedsKmh(segPts) {
      const n = segPts.length;
      const out = new Array(n).fill(null);
      const validTime = (p) => p.length >= 5 && typeof p[4] === "number" && isFinite(p[4]);
      for (let i = 0; i < n; i++) {
        if (!validTime(segPts[i])) continue;
        let lo = i;
        let hi = i;
        while (hi - lo < 16) {
          const dt = segPts[hi][4] - segPts[lo][4];
          const dd = Math.max(0, segPts[hi][0] - segPts[lo][0]);
          if (dt >= 120 || dd >= 0.15) break;
          let moved = false;
          if (lo > 0 && validTime(segPts[lo - 1])) {
            const stepDt = segPts[lo][4] - segPts[lo - 1][4];
            if (stepDt > 0 && stepDt <= 600) {
              lo--;
              moved = true;
            }
          }
          if (hi < n - 1 && validTime(segPts[hi + 1])) {
            const stepDt = segPts[hi + 1][4] - segPts[hi][4];
            if (stepDt > 0 && stepDt <= 600) {
              hi++;
              moved = true;
            }
          }
          if (!moved) break;
        }
        const dt = segPts[hi][4] - segPts[lo][4];
        if (dt >= 5) {
          const ddKm = Math.max(0, segPts[hi][0] - segPts[lo][0]);
          const kmh = ddKm / (dt / 3600);
          if (isFinite(kmh) && kmh >= 0 && kmh <= 80) {
            out[i] = kmh;
          }
        }
      }
      return out;
    }

    function buildAxisOptionsHtml(selectedVal, otherVal, hasSpeed, hasTemp) {
      const opt = (val, label, disabled) =>
        `<option value="${val}"${selectedVal === val ? " selected" : ""}${disabled ? " disabled" : ""}>${label}</option>`;
      let html = opt("off", "Off", otherVal === "off");
      html +=
        `<optgroup label="Elevation">` +
          opt("ele_m", "m", false) +
          opt("ele_ft", "ft", false) +
        `</optgroup>`;
      if (hasSpeed) {
        html +=
          `<optgroup label="Speed">` +
            opt("spd_mph", "mph", false) +
            opt("spd_kmh", "km/h", false) +
          `</optgroup>` +
          `<optgroup label="Pace">` +
            opt("pace_mi", "min/mi", false) +
            opt("pace_km", "min/km", false) +
          `</optgroup>`;
      }
      if (hasTemp) {
        html +=
          `<optgroup label="Temp">` +
            opt("temp_c", "°C", false) +
            opt("temp_f", "°F", false) +
          `</optgroup>`;
      }
      return html;
    }

    const lineLookup = buildLineDistanceLookup(trackLines);
    let hoverMapMarker = null;

    function updateMapMarker(lat, lon) {
      if (!map || typeof L === "undefined") return;
      if (lat == null || lon == null) {
        if (hoverMapMarker) {
          map.removeLayer(hoverMapMarker);
          hoverMapMarker = null;
        }
        return;
      }
      if (!hoverMapMarker) {
        hoverMapMarker = L.marker([lat, lon], {
          icon: L.divIcon({
            className: "map-elev-hover-dot",
            html: "",
            iconSize: [14, 14],
            iconAnchor: [7, 7],
          }),
          interactive: false,
          zIndexOffset: 1000,
        }).addTo(map);
      } else {
        hoverMapMarker.setLatLng([lat, lon]);
      }
    }

    let onMapHover = null;
    let onMapLeave = null;

    if (map && typeof L !== "undefined") {
      map.on("mousemove", function (e) {
        if (onMapHover && e && e.containerPoint) onMapHover(e.containerPoint);
      });
      map.on("mouseout", function () {
        if (onMapLeave) onMapLeave();
      });
    }

    function draw() {
      // Apply leg filter and rebase distances when zoomed into a subset of legs
      let filteredSegs = [];
      let filteredStyles = hasLegStyles ? [] : null;
      let filteredGapsKm = [];
      let filteredGapLabels = [];
      if (legFilter === "all" || !hasLegStyles) {
        filteredSegs = rawSegs;
        filteredStyles = rawSegStyles;
        filteredGapsKm = gapsKm;
        filteredGapLabels = gapLabels;
      } else {
        const keptIdx = [];
        for (let i = 0; i < rawSegs.length; i++) {
          const st = rawSegStyles[i];
          const match = legFilter === "default" ? Boolean(st && st.is_default) : Boolean(st && st.style === legFilter);
          if (match) keptIdx.push(i);
        }
        if (!keptIdx.length) {
          legFilter = "all";
          filteredSegs = rawSegs;
          filteredStyles = rawSegStyles;
          filteredGapsKm = gapsKm;
          filteredGapLabels = gapLabels;
        } else {
          let cumDistKm = 0;
          for (let ki = 0; ki < keptIdx.length; ki++) {
            const origIdx = keptIdx[ki];
            const origSeg = rawSegs[origIdx];
            const d0 = origSeg[0][0];
            const rebased = origSeg.map((p) => {
              const copy = p.slice();
              copy[0] = Math.max(0, p[0] - d0) + cumDistKm;
              return copy;
            });
            cumDistKm = rebased[rebased.length - 1][0];
            filteredSegs.push(rebased);
            filteredStyles.push(rawSegStyles[origIdx]);
            if (ki < keptIdx.length - 1) {
              const nextOrig = keptIdx[ki + 1];
              if (nextOrig === origIdx + 1) {
                filteredGapsKm.push(gapsKm[origIdx] != null ? gapsKm[origIdx] : 0);
                filteredGapLabels.push(gapLabels[origIdx] || null);
              } else {
                filteredGapsKm.push(0);
                filteredGapLabels.push(null);
              }
            }
          }
        }
      }

      const flatFilteredPts = [];
      for (let i = 0; i < filteredSegs.length; i++) {
        for (let j = 0; j < filteredSegs[i].length; j++) flatFilteredPts.push(filteredSegs[i][j]);
      }
      if (flatFilteredPts.length < 2) return;

      const maxDistKm = flatFilteredPts[flatFilteredPts.length - 1][0] || 0.01;
      const timedPts = flatFilteredPts.filter((p) => p.length >= 5 && typeof p[4] === "number" && isFinite(p[4]));
      const hasTime = timedPts.length >= 2 && timedPts[timedPts.length - 1][4] > timedPts[0][4];
      const t0 = hasTime ? timedPts[0][4] : 0;

      const tempPtsAll = flatFilteredPts.filter((p) => p.length >= 6 && typeof p[5] === "number" && isFinite(p[5]));
      const hasTemp = tempPtsAll.length >= 2;

      const activeXMode = !hasTime && (xMode === "elapsed" || xMode === "wall") ? "mi" : xMode;
      const isTimeMode = activeXMode === "elapsed" || activeXMode === "wall";
      let activeSegs = [];
      let activeSegStyles = filteredStyles ? [] : null;
      if (isTimeMode) {
        for (let i = 0; i < filteredSegs.length; i++) {
          const ts = filteredSegs[i].filter((p) => p.length >= 5 && typeof p[4] === "number" && isFinite(p[4]));
          if (ts.length >= 2) {
            activeSegs.push(ts);
            if (activeSegStyles) activeSegStyles.push(filteredStyles[i]);
          }
        }
      } else {
        activeSegs = filteredSegs;
        activeSegStyles = filteredStyles;
      }
      if (!activeSegs.length) return;
      const multiActive = activeSegs.length > 1;

      const segSpeedsKmh = activeSegs.map((s) => computeSegmentSpeedsKmh(s));
      let validSpeedCount = 0;
      for (let si = 0; si < segSpeedsKmh.length; si++) {
        for (let pi = 0; pi < segSpeedsKmh[si].length; pi++) {
          if (segSpeedsKmh[si][pi] != null) validSpeedCount++;
        }
      }
      const hasSpeed = hasTime && validSpeedCount >= 2;

      let activeLeft = isMetricAvailable(leftMetric, hasSpeed, hasTemp) ? leftMetric : "ele_m";
      let activeRight;
      if (rightMetricPref != null && isMetricAvailable(rightMetricPref, hasSpeed, hasTemp)) {
        activeRight = rightMetricPref;
      } else {
        activeRight = hasTemp ? "temp_c" : "off";
      }
      if (activeLeft === "off" && activeRight === "off") {
        activeLeft = "ele_m";
      }

      const leftSpec = getMetricSpec(activeLeft);
      const rightSpec = getMetricSpec(activeRight);

      const showHills = Boolean(
        hillList.length && ((leftSpec && leftSpec.family === "ele") || (rightSpec && rightSpec.family === "ele"))
      );
      const showLegRibbon = Boolean(
        filteredStyles && (filteredStyles.length > 1 || (filteredStyles[0] && !filteredStyles[0].is_default))
      );
      const ribbonH = showLegRibbon ? 16 : 0;
      const W = 640;
      const H = (showHills ? 220 : 205) + ribbonH;
      const padL = leftSpec ? 72 : 18;
      const padR = rightSpec ? 72 : 18;
      const padT = (showHills ? 30 : 14) + ribbonH;
      const padB = 42;
      const plotH = H - padT - padB;
      const baseY = padT + plotH;
      const plotW = W - padL - padR;
      const rightX = padL + plotW;

      const distFactor = activeXMode === "mi" ? 1 / KM_PER_MILE : 1;

      const segElapsedOffsets = [];
      const segDistGapOffsets = [];
      let cumElapsed = 0;
      let cumGapDist = 0;
      for (let si = 0; si < activeSegs.length; si++) {
        segElapsedOffsets.push(cumElapsed);
        segDistGapOffsets.push(cumGapDist);
        if (isTimeMode) {
          const s = activeSegs[si];
          cumElapsed += Math.max(0, s[s.length - 1][4] - s[0][4]);
        }
        if (si < activeSegs.length - 1 && filteredGapsKm[si] > 0) {
          cumGapDist += filteredGapsKm[si] * distFactor;
        }
      }
      const totalGapDist = cumGapDist;

      let useBrokenAxis = false;
      if (multiActive) {
        if (isTimeMode) {
          const wallSpan =
            activeSegs[activeSegs.length - 1][activeSegs[activeSegs.length - 1].length - 1][4] -
            activeSegs[0][0][4];
          let overlapping = false;
          for (let si = 1; si < activeSegs.length; si++) {
            const prevEnd = activeSegs[si - 1][activeSegs[si - 1].length - 1][4];
            if (activeSegs[si][0][4] <= prevEnd) overlapping = true;
          }
          useBrokenAxis = overlapping || wallSpan > 86400;
        } else {
          const allGapsKnown = hasLegStyles && filteredGapsKm.length === activeSegs.length - 1;
          useBrokenAxis = !allGapsKnown && totalGapDist <= 0;
        }
      }

      function rawSegXValOf(origSi, p) {
        if (activeXMode === "elapsed") {
          if (multiActive && useBrokenAxis) return segElapsedOffsets[origSi] + (p[4] - activeSegs[origSi][0][4]);
          return p[4] - t0;
        }
        if (activeXMode === "wall") return p[4];
        return p[0] * distFactor + (multiActive && !useBrokenAxis ? segDistGapOffsets[origSi] : 0);
      }

      let xAxisLabel;
      if (activeXMode === "elapsed") xAxisLabel = "Elapsed time (h:mm)";
      else if (activeXMode === "wall") xAxisLabel = "Time of day";
      else xAxisLabel = activeXMode === "mi" ? "Distance (mi)" : "Distance (km)";

      const segLayouts = [];
      const gapBands = [];
      let totalXSpan = 1e-6;
      let contGMin = 0;
      let contGMax = 1;

      if (useBrokenAxis) {
        const GAP_PX = Math.min(20, Math.max(14, plotW / (activeSegs.length * 10)));
        const usableW = Math.max(20, plotW - GAP_PX * (activeSegs.length - 1));
        const spans = activeSegs.map((s, si) => Math.max(1e-6, rawSegXValOf(si, s[s.length - 1]) - rawSegXValOf(si, s[0])));
        totalXSpan = spans.reduce((a, b) => a + b, 0) || 1e-6;
        let curPx = padL;
        for (let si = 0; si < activeSegs.length; si++) {
          const s = activeSegs[si];
          const sMin = rawSegXValOf(si, s[0]);
          const sMax = rawSegXValOf(si, s[s.length - 1]);
          const segW = (spans[si] / totalXSpan) * usableW;
          segLayouts.push({ pts: s, speeds: segSpeedsKmh[si], segIdx: si, origSi: si, xMin: sMin, xMax: sMax, pxStart: curPx, pxEnd: curPx + segW });
          if (si < activeSegs.length - 1) {
            const nextS = activeSegs[si + 1];
            const prevT = s[s.length - 1].length >= 5 && typeof s[s.length - 1][4] === "number" ? s[s.length - 1][4] : null;
            const nextT = nextS[0].length >= 5 && typeof nextS[0][4] === "number" ? nextS[0][4] : null;
            const timeGapSec = prevT != null && nextT != null && nextT > prevT ? nextT - prevT : null;
            gapBands.push({
              pxStart: curPx + segW,
              pxEnd: curPx + segW + GAP_PX,
              ptStart: s[s.length - 1],
              ptEnd: nextS[0],
              spdStart: segSpeedsKmh[si][s.length - 1],
              spdEnd: segSpeedsKmh[si + 1][0],
              gapKm: filteredGapsKm[si] != null ? filteredGapsKm[si] : null,
              ferryName: filteredGapLabels[si] || null,
              timeGapSec,
              broken: true,
            });
          }
          curPx += segW + GAP_PX;
        }
      } else {
        if (activeXMode === "elapsed") {
          const lastS = activeSegs[activeSegs.length - 1];
          contGMin = 0;
          contGMax = Math.max(60, lastS[lastS.length - 1][4] - t0);
        } else if (activeXMode === "wall") {
          contGMin = activeSegs[0][0][4];
          const lastS = activeSegs[activeSegs.length - 1];
          contGMax = Math.max(contGMin + 60, lastS[lastS.length - 1][4]);
        } else {
          contGMin = 0;
          contGMax = maxDistKm * distFactor + totalGapDist;
        }
        totalXSpan = Math.max(1e-6, contGMax - contGMin);
        const linX = (xv) => padL + ((xv - contGMin) / totalXSpan) * plotW;
        for (let si = 0; si < activeSegs.length; si++) {
          const s = activeSegs[si];
          const sMin = rawSegXValOf(si, s[0]);
          const sMax = rawSegXValOf(si, s[s.length - 1]);
          segLayouts.push({ pts: s, speeds: segSpeedsKmh[si], segIdx: si, origSi: si, xMin: sMin, xMax: sMax, pxStart: linX(sMin), pxEnd: linX(sMax) });
          if (si > 0) {
            const prevS = activeSegs[si - 1];
            const prevT = prevS[prevS.length - 1].length >= 5 && typeof prevS[prevS.length - 1][4] === "number" ? prevS[prevS.length - 1][4] : null;
            const nextT = s[0].length >= 5 && typeof s[0][4] === "number" ? s[0][4] : null;
            const timeGapSec = prevT != null && nextT != null && nextT > prevT ? nextT - prevT : null;
            gapBands.push({
              pxStart: segLayouts[si - 1].pxEnd,
              pxEnd: segLayouts[si].pxStart,
              ptStart: prevS[prevS.length - 1],
              ptEnd: s[0],
              spdStart: segSpeedsKmh[si - 1][prevS.length - 1],
              spdEnd: segSpeedsKmh[si][0],
              gapKm: filteredGapsKm[si - 1] != null ? filteredGapsKm[si - 1] : null,
              ferryName: filteredGapLabels[si - 1] || null,
              timeGapSec,
              broken: false,
            });
          }
        }
      }

      function buildYAxis(spec) {
        if (!spec) return null;
        let minV = Infinity;
        let maxV = -Infinity;
        let count = 0;
        for (let si = 0; si < segLayouts.length; si++) {
          const lay = segLayouts[si];
          for (let pi = 0; pi < lay.pts.length; pi++) {
            const v = spec.valueOf(lay.pts[pi], lay.speeds[pi]);
            if (v != null && isFinite(v)) {
              if (v < minV) minV = v;
              if (v > maxV) maxV = v;
              count++;
            }
          }
        }
        if (count < 2 || !isFinite(minV) || !isFinite(maxV)) return null;
        let lo = minV;
        let hi = maxV;
        if (spec.key === "spd_mph" || spec.key === "spd_kmh") {
          lo = 0;
          hi = Math.max(2, maxV);
        } else if (spec.inverted) {
          lo = Math.max(1, minV);
          hi = Math.max(lo + 2, maxV);
        } else if (spec.family === "ele") {
          hi = Math.max(lo + (spec.key === "ele_ft" ? 30 : 10), maxV);
        } else if (spec.family === "temp") {
          hi = Math.max(lo + (spec.key === "temp_f" ? 5 : 2), maxV);
        }
        const ticksObj = niceTicks(lo, hi, 4);
        const span = Math.max(1e-6, ticksObj.max - ticksObj.min);
        const yForVal = (v) =>
          spec.inverted
            ? padT + ((v - ticksObj.min) / span) * plotH
            : baseY - ((v - ticksObj.min) / span) * plotH;
        return {
          spec,
          minData: minV,
          maxData: maxV,
          ticks: ticksObj.ticks,
          step: ticksObj.step,
          axisMin: ticksObj.min,
          axisMax: ticksObj.max,
          span,
          yForVal,
        };
      }

      const leftAxis = buildYAxis(leftSpec);
      const rightAxis = buildYAxis(rightSpec);

      function segXValOf(si, p) {
        const origSi = segLayouts[si] ? segLayouts[si].origSi : si;
        return rawSegXValOf(origSi, p);
      }

      function xForSegVal(si, xv) {
        const lay = segLayouts[si];
        const span = lay.xMax - lay.xMin;
        if (span <= 1e-9) return lay.pxStart;
        return lay.pxStart + ((xv - lay.xMin) / span) * (lay.pxEnd - lay.pxStart);
      }

      function interpolateBetween(si, idxA, idxB, t) {
        const lay = segLayouts[si];
        const a = lay.pts[idxA];
        const b = lay.pts[idxB];
        const xa = segXValOf(si, a), xb = segXValOf(si, b);
        const xVal = xa + (xb - xa) * t;
        const eleM = a[1] + (b[1] - a[1]) * t;
        const dKm = a[0] + (b[0] - a[0]) * t;
        const epoch = hasTime && a.length >= 5 && b.length >= 5 && a[4] != null && b[4] != null
          ? a[4] + (b[4] - a[4]) * t
          : null;
        let tempC = null;
        const ta = a.length >= 6 && typeof a[5] === "number" ? a[5] : null;
        const tb = b.length >= 6 && typeof b[5] === "number" ? b[5] : null;
        if (ta != null && tb != null) tempC = ta + (tb - ta) * t;
        else if (ta != null) tempC = ta;
        else if (tb != null) tempC = tb;

        let kmh = null;
        const sa = lay.speeds[idxA];
        const sb = lay.speeds[idxB];
        if (sa != null && sb != null) kmh = sa + (sb - sa) * t;
        else if (sa != null) kmh = sa;
        else if (sb != null) kmh = sb;

        const synthPt = [dKm, eleM, null, null, epoch, tempC];
        const leftVal = leftAxis ? leftAxis.spec.valueOf(synthPt, kmh) : null;
        const rightVal = rightAxis ? rightAxis.spec.valueOf(synthPt, kmh) : null;

        let lat = null, lon = null;
        if (a.length >= 4 && b.length >= 4 && a[2] != null && b[2] != null) {
          lat = a[2] + (b[2] - a[2]) * t;
          lon = a[3] + (b[3] - a[3]) * t;
        } else if (lineLookup) {
          const ll = lookupLatLngByFraction(lineLookup, dKm / maxDistKm);
          if (ll) { lat = ll[0]; lon = ll[1]; }
        }
        return { segIdx: si, xVal, dKm, eleM, epoch, tempC, kmh, leftVal, rightVal, lat, lon };
      }

      function sampleInSegment(si, xv) {
        const lay = segLayouts[si];
        const sPts = lay.pts;
        const clamped = Math.max(lay.xMin, Math.min(lay.xMax, xv));
        let lo = 0, hi = sPts.length - 1;
        while (lo < hi - 1) {
          const mid = (lo + hi) >> 1;
          if (segXValOf(si, sPts[mid]) <= clamped) lo = mid;
          else hi = mid;
        }
        const a = sPts[lo], b = sPts[hi];
        const xa = segXValOf(si, a), xb = segXValOf(si, b);
        const seg = xb - xa;
        const t = seg > 0 ? (clamped - xa) / seg : 0;
        return interpolateBetween(si, lo, hi, t);
      }

      function extractRuns(si, axisObj) {
        const lay = segLayouts[si];
        const runs = [];
        let cur = [];
        for (let pi = 0; pi < lay.pts.length; pi++) {
          const p = lay.pts[pi];
          const v = axisObj.spec.valueOf(p, lay.speeds[pi]);
          if (v != null && isFinite(v)) {
            cur.push({ x: xForSegVal(si, segXValOf(si, p)), y: axisObj.yForVal(v) });
          } else if (cur.length) {
            if (cur.length >= 2) runs.push(cur);
            cur = [];
          }
        }
        if (cur.length >= 2) runs.push(cur);
        return runs;
      }

      // Build per-segment area fills, primary polylines, shaded bands, top leg ribbon, and secondary polylines
      const legBandSvgParts = [];
      const legDividerSvgParts = [];
      const legRibbonSvgParts = [];
      const areaSvgParts = [];
      const lineSvgParts = [];
      const secSvgParts = [];
      const ribbonY = padT - 15;
      const ribbonBoxH = 12;
      for (let si = 0; si < segLayouts.length; si++) {
        const lay = segLayouts[si];
        const st = activeSegStyles && activeSegStyles[si] ? activeSegStyles[si] : null;
        const stKey = st ? escapeHtml(st.style || "walk") : "";
        const col = st ? (st.colour || st.color || "#cc9933") : "#cc9933";
        const safeCol = escapeHtml(col);
        const isGhostLeg = Boolean(st && st.ghost);
        const rawStrokeOp = st && st.opacity != null ? Math.max(0.45, Math.min(1, Number(st.opacity))) : 0.95;
        const strokeOp = isGhostLeg ? Math.min(rawStrokeOp, 0.74) : rawStrokeOp;
        const isDayLeg = st ? /^day-\d+$/.test(String(st.style || "")) : false;
        const fillOp = isGhostLeg ? 0.12 : ((!st || st.is_default || isDayLeg) ? 0.22 : 0.14);
        const pat = st ? (st.pattern || "chevrons") : "chevrons";
        let dashAttr = "";
        if (st) {
          if (pat === "dashed") {
            dashAttr = ` stroke-dasharray="${escapeHtml(st.dash_array || "6 4")}"`;
          } else if (pat === "cycle") {
            dashAttr = ` stroke-dasharray="4 2.5" stroke-linecap="round"`;
          } else if (pat === "ferry") {
            dashAttr = ` stroke-dasharray="2 4" stroke-linecap="round"`;
          } else if (isGhostLeg) {
            dashAttr = ` stroke-dasharray="5 4" stroke-linecap="round"`;
          }
        }
        const segW = Math.max(0, lay.pxEnd - lay.pxStart);
        if (st && !st.is_default && !isDayLeg && segW >= 1) {
          legBandSvgParts.push(
            `<rect class="elev-leg-band" data-leg-style="${stKey}" x="${lay.pxStart.toFixed(1)}" y="${padT}" width="${segW.toFixed(1)}" height="${plotH}" fill="${hexToRgba(col, 0.08)}"/>`
          );
        }
        if (si > 0 && lay.pxStart - segLayouts[si - 1].pxEnd < 2) {
          const xDiv = lay.pxStart.toFixed(1);
          legDividerSvgParts.push(
            `<line class="elev-leg-divider" x1="${xDiv}" y1="${showLegRibbon ? ribbonY : padT}" x2="${xDiv}" y2="${baseY}" stroke="rgba(255,255,255,0.22)" stroke-dasharray="2 3" stroke-width="1"/>`
          );
        }
        if (st && showLegRibbon && segW >= 2) {
          const lbl = String(st.label || st.style || "Track");
          const rx = lay.pxStart;
          const midX = rx + segW / 2;
          const hasBike = pat === "cycle" && segW >= 18;
          const hasFerry = pat === "ferry" && segW >= 14;
          const hasGlyph = hasBike || hasFerry;
          const textNeedW = lbl.length * 5.6 + (hasGlyph ? 22 : 10);
          const showLabel = segW >= textNeedW;
          let contentSvg = "";
          if (hasBike) {
            const gx = showLabel ? midX - (lbl.length * 2.8) - 8 : midX - 7;
            const gy = ribbonY + 1.5;
            contentSvg +=
              `<g transform="translate(${gx.toFixed(1)},${gy.toFixed(1)}) scale(0.65)" fill="none" stroke="${safeCol}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">` +
                `<circle cx="4.5" cy="9.5" r="3"/><circle cx="15.5" cy="9.5" r="3"/>` +
                `<path d="M4.5 9.5 L9.5 9.5 L13.2 4.5 L7.2 4.5 Z M15.5 9.5 L12.8 3.2 L14.8 3.2 M7.2 4.5 L6.8 3.2 M5.6 3.2 L8.2 3.2"/>` +
              `</g>`;
          } else if (hasFerry) {
            const gx = showLabel ? midX - (lbl.length * 2.8) - 6 : midX;
            contentSvg += `<text x="${gx.toFixed(1)}" y="${(ribbonY + ribbonBoxH / 2 + 0.5).toFixed(1)}" text-anchor="middle" dominant-baseline="middle" fill="${safeCol}" font-size="11" font-weight="700">~</text>`;
          }
          if (showLabel) {
            const tx = hasGlyph ? midX + 7 : midX;
            contentSvg += `<text x="${tx.toFixed(1)}" y="${(ribbonY + ribbonBoxH / 2 + 0.5).toFixed(1)}" text-anchor="middle" dominant-baseline="middle" fill="#d4d4d8" font-size="9" font-weight="600">${escapeHtml(lbl)}</text>`;
          }
          legRibbonSvgParts.push(
            `<g class="elev-leg-ribbon" data-leg-style="${stKey}" tabindex="0" role="button" aria-label="Filter telemetry to ${escapeHtml(lbl)}">` +
              `<title>${escapeHtml(lbl)} (click to filter)</title>` +
              `<rect x="${rx.toFixed(1)}" y="${ribbonY}" width="${segW.toFixed(1)}" height="${ribbonBoxH}" rx="2" fill="${hexToRgba(col, st.is_default ? 0.24 : 0.18)}"/>` +
              `<line x1="${rx.toFixed(1)}" y1="${ribbonY + ribbonBoxH}" x2="${(rx + segW).toFixed(1)}" y2="${ribbonY + ribbonBoxH}" stroke="${safeCol}" stroke-opacity="${strokeOp.toFixed(2)}" stroke-width="1.8"${dashAttr}/>` +
              contentSvg +
            `</g>`
          );
        }

        if (leftAxis) {
          const runs = extractRuns(si, leftAxis);
          runs.forEach((run) => {
            const ptsStr = run.map((pt) => `${pt.x.toFixed(1)},${pt.y.toFixed(1)}`).join(" ");
            const area = `${run[0].x.toFixed(1)},${baseY} ${ptsStr} ${run[run.length - 1].x.toFixed(1)},${baseY}`;
            if (st) {
              areaSvgParts.push(
                `<polygon class="elev-leg-area" data-leg-style="${stKey}" points="${area}" fill="${hexToRgba(col, fillOp)}"/>`
              );
              lineSvgParts.push(
                `<polyline class="elev-leg-line" data-leg-style="${stKey}" points="${ptsStr}" fill="none" stroke="${safeCol}" stroke-opacity="${strokeOp.toFixed(2)}" stroke-width="2" stroke-linejoin="round"${dashAttr}/>`
              );
            } else {
              areaSvgParts.push(`<polygon points="${area}" fill="rgba(204,153,51,0.22)"/>`);
              lineSvgParts.push(`<polyline points="${ptsStr}" fill="none" stroke="#cc9933" stroke-width="2" stroke-linejoin="round"/>`);
            }
          });
        }

        if (rightAxis) {
          const runs = extractRuns(si, rightAxis);
          runs.forEach((run) => {
            const ptsStr = run.map((pt) => `${pt.x.toFixed(1)},${pt.y.toFixed(1)}`).join(" ");
            secSvgParts.push(
              `<polyline points="${ptsStr}" fill="none" stroke="${rightAxis.spec.secColour}" stroke-width="1.6" stroke-opacity="0.88" stroke-linejoin="round"/>`
            );
          });
        }
      }

      // Build S/E (and ghost S/E) + blue changeover badges (tent / bicycle / boot) on the top leg ribbon
      const ribbonBadgeSvgParts = [];
      if (showLegRibbon && segLayouts.length && Array.isArray(activeSegStyles) && activeSegStyles.length === segLayouts.length) {
        const badgeCy = ribbonY + ribbonBoxH / 2;
        const badgeR = 6.2;
        const mainIdxs = [];
        for (let si = 0; si < activeSegStyles.length; si++) {
          if (activeSegStyles[si] && activeSegStyles[si].overview !== false) mainIdxs.push(si);
        }
        const firstMain = mainIdxs.length ? mainIdxs[0] : 0;
        const lastMain = mainIdxs.length ? mainIdxs[mainIdxs.length - 1] : segLayouts.length - 1;

        function pushSeBadge(cx, letter, fillCol, titleTxt, isGhost) {
          const xClamped = Math.max(padL, Math.min(padL + plotW, cx));
          if (isGhost) {
            const ghostCol = letter === "E" ? "#f87171" : "#4ade80";
            const rGhost = 5.2;
            ribbonBadgeSvgParts.push(
              `<g class="elev-ribbon-badge elev-ribbon-badge-ghost" opacity="0.82">` +
                `<title>${escapeHtml(titleTxt)}</title>` +
                `<circle cx="${xClamped.toFixed(1)}" cy="${badgeCy.toFixed(1)}" r="${rGhost}" fill="rgba(24,24,27,0.78)" stroke="${ghostCol}" stroke-width="1.2" stroke-dasharray="2.2 1.6"/>` +
                `<text x="${xClamped.toFixed(1)}" y="${(badgeCy + 0.5).toFixed(1)}" text-anchor="middle" dominant-baseline="middle" fill="${ghostCol}" font-size="7" font-weight="700">${letter}</text>` +
              `</g>`
            );
            return;
          }
          ribbonBadgeSvgParts.push(
            `<g class="elev-ribbon-badge">` +
              `<title>${escapeHtml(titleTxt)}</title>` +
              `<circle cx="${xClamped.toFixed(1)}" cy="${badgeCy.toFixed(1)}" r="${badgeR}" fill="${fillCol}" stroke="#fff" stroke-width="1.2"/>` +
              `<text x="${xClamped.toFixed(1)}" y="${(badgeCy + 0.5).toFixed(1)}" text-anchor="middle" dominant-baseline="middle" fill="#fff" font-size="8" font-weight="700">${letter}</text>` +
            `</g>`
          );
        }

        function pushChangeoverBadge(cx, kind, titleTxt) {
          const xClamped = Math.max(padL, Math.min(padL + plotW, cx));
          let glyph = "";
          if (kind === "tent") {
            glyph =
              `<g transform="translate(${(xClamped - 4.4).toFixed(1)},${(badgeCy - 4.4).toFixed(1)}) scale(0.365)" fill="#fff">` +
                `<path d="M3 19h18L12 5 3 19zm9-6.2L14.9 19H9.1L12 12.8z"/>` +
              `</g>`;
          } else if (kind === "cycle") {
            glyph =
              `<g transform="translate(${(xClamped - 4.8).toFixed(1)},${(badgeCy - 3.6).toFixed(1)}) scale(0.48)" fill="none" stroke="#fff" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">` +
                `<circle cx="4.5" cy="9.5" r="3"/><circle cx="15.5" cy="9.5" r="3"/>` +
                `<path d="M4.5 9.5 L9.5 9.5 L13.2 4.5 L7.2 4.5 Z M15.5 9.5 L12.8 3.2 L14.8 3.2 M7.2 4.5 L6.8 3.2 M5.6 3.2 L8.2 3.2"/>` +
              `</g>`;
          } else if (kind === "boot") {
            glyph =
              `<g transform="translate(${(xClamped - 4.3).toFixed(1)},${(badgeCy - 4.4).toFixed(1)}) scale(0.365)" fill="#fff">` +
                `<path d="M6 4h5v6.5l4.2 2.1c1.1.5 1.8 1.6 1.8 2.8V17H5v-2.2L6 4zm-1 14.5h12V20H5v-1.5z"/>` +
              `</g>`;
          }
          ribbonBadgeSvgParts.push(
            `<g class="elev-ribbon-badge elev-ribbon-changeover" data-changeover="${kind}">` +
              `<title>${escapeHtml(titleTxt)}</title>` +
              `<circle cx="${xClamped.toFixed(1)}" cy="${badgeCy.toFixed(1)}" r="${badgeR}" fill="#29b6f6" stroke="#fff" stroke-width="1.2"/>` +
              glyph +
            `</g>`
          );
        }

        // Ghost S/E at far ends if auxiliary legs precede/follow main walk
        if (firstMain > 0) {
          pushSeBadge(segLayouts[0].pxStart, "S", "#2e7d32", `Start (${activeSegStyles[0].label || "approach"})`, true);
        }
        if (lastMain < segLayouts.length - 1) {
          pushSeBadge(
            segLayouts[segLayouts.length - 1].pxEnd,
            "E",
            "#b91c1c",
            `End (${activeSegStyles[activeSegStyles.length - 1].label || "return"})`,
            true
          );
        }

        // Internal changeover badges (solid S/E take precedence at firstMain / lastMain+1)
        for (let si = 1; si < segLayouts.length; si++) {
          if (si === firstMain || si === lastMain + 1) continue;
          const prevSt = activeSegStyles[si - 1] || {};
          const curSt = activeSegStyles[si] || {};
          const dPrev = String(prevSt.day_ymd || "");
          const dCur = String(curSt.day_ymd || "");
          const pPrev = String(prevSt.pattern || "");
          const pCur = String(curSt.pattern || "");
          let kind = "";
          let tTitle = "";
          if (dPrev && dCur && dPrev !== dCur) {
            kind = "tent";
            tTitle = `Overnight (${prevSt.label || dPrev} → ${curSt.label || dCur})`;
          } else if (pPrev !== pCur) {
            if (pCur === "cycle") {
              kind = "cycle";
              tTitle = "Switch to cycling";
            } else if (pPrev === "cycle" && (pCur === "chevrons" || pCur === "dashed" || pCur === "solid")) {
              kind = "boot";
              tTitle = "Switch to walking";
            }
          }
          if (kind) {
            const bx = (segLayouts[si - 1].pxEnd + segLayouts[si].pxStart) / 2;
            pushChangeoverBadge(bx, kind, tTitle);
          }
        }

        // Solid S/E drawn last so they always sit on top
        pushSeBadge(segLayouts[firstMain].pxStart, "S", "#2e7d32", "Start", false);
        pushSeBadge(segLayouts[lastMain].pxEnd, "E", "#b91c1c", "End", false);
      }

      // Build gap band visuals and X-axis baseline segments
      const gapBandsSvg = gapBands
        .map((g) => {
          const gw = Math.max(0, g.pxEnd - g.pxStart);
          if (gw < 1) return "";
          const midX = (g.pxStart + g.pxEnd) / 2;
          let breakGlyph = "";
          if (g.broken) {
            breakGlyph =
              `<line x1="${(midX - 4.5).toFixed(1)}" y1="${baseY + 5}" x2="${(midX - 0.5).toFixed(1)}" y2="${baseY - 5}" stroke="#999" stroke-width="1.3"/>` +
              `<line x1="${(midX + 0.5).toFixed(1)}" y1="${baseY + 5}" x2="${(midX + 4.5).toFixed(1)}" y2="${baseY - 5}" stroke="#999" stroke-width="1.3"/>`;
          } else {
            breakGlyph = `<line x1="${g.pxStart.toFixed(1)}" y1="${baseY}" x2="${g.pxEnd.toFixed(1)}" y2="${baseY}" stroke="#555" stroke-dasharray="3 3" stroke-width="1"/>`;
          }
          const isFerry = Boolean(g.ferryName);
          const bandFill = isFerry ? "rgba(56,189,248,0.10)" : "rgba(255,255,255,0.04)";
          const edgeCol = isFerry ? "rgba(56,189,248,0.45)" : "#555";
          const lineCol = isFerry ? "#38bdf8" : "#cc9933";
          let dottedConn = "";
          if (leftAxis && g.ptStart && g.ptEnd) {
            const v1 = leftAxis.spec.valueOf(g.ptStart, g.spdStart);
            const v2 = leftAxis.spec.valueOf(g.ptEnd, g.spdEnd);
            if (v1 != null && v2 != null) {
              const y1 = leftAxis.yForVal(v1).toFixed(1);
              const y2 = leftAxis.yForVal(v2).toFixed(1);
              dottedConn =
                `<line x1="${g.pxStart.toFixed(1)}" y1="${y1}" x2="${g.pxEnd.toFixed(1)}" y2="${y2}" ` +
                `stroke="${lineCol}" stroke-width="2" stroke-dasharray="2 4" stroke-linecap="round" stroke-opacity="0.88"/>` +
                `<circle cx="${g.pxEnd.toFixed(1)}" cy="${y2}" r="2.2" fill="${lineCol}"/>`;
            }
          }
          const ferryBadge = isFerry
            ? `<text x="${midX.toFixed(1)}" y="${(padT + 12).toFixed(1)}" text-anchor="middle" fill="#38bdf8" font-size="13" font-weight="600" aria-label="${escapeHtml(g.ferryName)}">~</text>`
            : "";
          return (
            `<rect x="${g.pxStart.toFixed(1)}" y="${padT}" width="${gw.toFixed(1)}" height="${plotH}" fill="${bandFill}"/>` +
            `<line x1="${g.pxStart.toFixed(1)}" y1="${padT}" x2="${g.pxStart.toFixed(1)}" y2="${baseY}" stroke="${edgeCol}" stroke-dasharray="3 3" stroke-width="1"/>` +
            `<line x1="${g.pxEnd.toFixed(1)}" y1="${padT}" x2="${g.pxEnd.toFixed(1)}" y2="${baseY}" stroke="${edgeCol}" stroke-dasharray="3 3" stroke-width="1"/>` +
            breakGlyph +
            dottedConn +
            ferryBadge
          );
        })
        .join("");

      const xAxisBaseSvg = useBrokenAxis
        ? segLayouts
            .map(
              (lay) =>
                `<line x1="${lay.pxStart.toFixed(1)}" y1="${baseY}" x2="${lay.pxEnd.toFixed(1)}" y2="${baseY}" stroke="#666" stroke-width="1"/>`
            )
            .join("")
        : `<line x1="${padL}" y1="${baseY}" x2="${rightX}" y2="${baseY}" stroke="#666" stroke-width="1"/>`;

      const yGridSvg = leftAxis
        ? `<line x1="${padL}" y1="${padT}" x2="${padL}" y2="${baseY}" stroke="#666" stroke-width="1"/>` +
          leftAxis.ticks
            .map((v) => {
              const y = leftAxis.yForVal(v).toFixed(1);
              const isZero = Math.abs(v) < 1e-6;
              const gridLine = isZero
                ? `<line x1="${padL}" y1="${y}" x2="${rightX}" y2="${y}" stroke="#666" stroke-width="1.2"/>`
                : `<line x1="${padL}" y1="${y}" x2="${rightX}" y2="${y}" stroke="#3a3a3a" stroke-dasharray="3 3" stroke-width="1"/>`;
              return (
                gridLine +
                `<line x1="${padL - 4}" y1="${y}" x2="${padL}" y2="${y}" stroke="#666" stroke-width="1"/>` +
                `<text x="${padL - 7}" y="${y}" text-anchor="end" dominant-baseline="middle" fill="#a6a6a6" font-size="10.5">${leftAxis.spec.formatTick(v, leftAxis.step)}</text>`
              );
            })
            .join("") +
          `<text x="12" y="${(padT + plotH / 2).toFixed(1)}" text-anchor="middle" fill="#a6a6a6" font-size="11" transform="rotate(-90 12 ${(padT + plotH / 2).toFixed(1)})">${leftAxis.spec.axisLabel}</text>`
        : "";

      const rightGridSvg = rightAxis
        ? `<line x1="${rightX}" y1="${padT}" x2="${rightX}" y2="${baseY}" stroke="#666" stroke-width="1"/>` +
          rightAxis.ticks
            .map((v) => {
              const y = rightAxis.yForVal(v).toFixed(1);
              const isZero = Math.abs(v) < 1e-6 && rightAxis.axisMin < 0 && rightAxis.axisMax > 0;
              const gridOrZero = !leftAxis
                ? `<line x1="${padL}" y1="${y}" x2="${rightX}" y2="${y}" stroke="#3a3a3a" stroke-dasharray="3 3" stroke-width="1"/>`
                : isZero
                  ? `<line x1="${padL}" y1="${y}" x2="${rightX}" y2="${y}" stroke="${rightAxis.spec.secColour}" stroke-opacity="0.55" stroke-width="1.2"/>`
                  : "";
              return (
                gridOrZero +
                `<line x1="${rightX}" y1="${y}" x2="${rightX + 4}" y2="${y}" stroke="${rightAxis.spec.secColour}" stroke-width="1"/>` +
                `<text x="${rightX + 7}" y="${y}" text-anchor="start" dominant-baseline="middle" fill="${rightAxis.spec.secLabelColour}" font-size="10.5">${rightAxis.spec.formatTick(v, rightAxis.step)}</text>`
              );
            })
            .join("") +
          `<text x="${W - 12}" y="${(padT + plotH / 2).toFixed(1)}" text-anchor="middle" fill="${rightAxis.spec.secLabelColour}" font-size="11" transform="rotate(90 ${W - 12} ${(padT + plotH / 2).toFixed(1)})">${rightAxis.spec.axisLabel}</text>`
        : "";

      // Build X-axis tick marks & labels (preventing collisions across broken-axis gaps)
      const xTickItems = [];
      const xTargetTicks = 5;
      if (!useBrokenAxis) {
        const gMin = contGMin;
        const gMax = contGMax;
        const linX = (xv) => padL + ((xv - gMin) / totalXSpan) * plotW;
        if (activeXMode === "elapsed") {
          const tt = niceTimeTicks(gMin, Math.max(gMin + 60, gMax), xTargetTicks, false);
          tt.ticks
            .filter((v) => v >= gMin - 1e-6 && v <= gMax + 1e-6)
            .forEach((v) => xTickItems.push({ x: linX(v), label: formatElapsed(v) }));
        } else if (activeXMode === "wall") {
          const tt = niceTimeTicks(gMin, Math.max(gMin + 60, gMax), xTargetTicks, true);
          tt.ticks
            .filter((v) => v >= gMin - 1e-6 && v <= gMax + 1e-6)
            .forEach((v) => xTickItems.push({ x: linX(v), label: formatWallTime(v) }));
        } else {
          const xa = niceTicks(gMin, gMax, xTargetTicks);
          const ticks = xa.ticks.filter((v) => v >= gMin - 1e-6 && v <= gMax + 1e-6);
          if (!ticks.length || ticks[0] > 0) ticks.unshift(0);
          ticks.forEach((v) => xTickItems.push({ x: linX(v), label: formatDistTick(v, xa.step) }));
        }
      } else {
        const usableW = Math.max(20, plotW - (gapBands.length ? (gapBands[0].pxEnd - gapBands[0].pxStart) * gapBands.length : 0));
        let lastLabelX = -1e9;
        const MIN_TICK_PX = 34;
        for (let si = 0; si < segLayouts.length; si++) {
          const lay = segLayouts[si];
          const segW = lay.pxEnd - lay.pxStart;
          const targetN = Math.max(1, Math.round(5 * (segW / usableW)));
          let segTicks = [];
          let fmt;
          if (activeXMode === "elapsed") {
            const tt = niceTimeTicks(lay.xMin, lay.xMax, targetN, false);
            segTicks = tt.ticks.filter((v) => v >= lay.xMin - 1e-6 && v <= lay.xMax + 1e-6);
            fmt = (v) => formatElapsed(v);
          } else if (activeXMode === "wall") {
            const tt = niceTimeTicks(lay.xMin, lay.xMax, targetN, true);
            segTicks = tt.ticks.filter((v) => v >= lay.xMin - 1e-6 && v <= lay.xMax + 1e-6);
            fmt = (v) => formatWallTime(v);
          } else {
            const xa = niceTicks(lay.xMin, lay.xMax, targetN);
            segTicks = xa.ticks.filter((v) => v >= lay.xMin - 1e-6 && v <= lay.xMax + 1e-6);
            if (si === 0 && (!segTicks.length || segTicks[0] > 0)) segTicks.unshift(0);
            fmt = (v) => formatDistTick(v, xa.step);
          }
          if (!segTicks.length) segTicks.push((lay.xMin + lay.xMax) / 2);
          for (let ti = 0; ti < segTicks.length; ti++) {
            const px = xForSegVal(si, segTicks[ti]);
            if (px - lastLabelX >= MIN_TICK_PX) {
              xTickItems.push({ x: px, label: fmt(segTicks[ti]) });
              lastLabelX = px;
            }
          }
        }
      }

      const xGridSvg = xTickItems
        .map(
          (tk) =>
            `<line x1="${tk.x.toFixed(1)}" y1="${baseY}" x2="${tk.x.toFixed(1)}" y2="${baseY + 4}" stroke="#666" stroke-width="1"/>` +
            `<text x="${tk.x.toFixed(1)}" y="${baseY + 15}" text-anchor="middle" fill="#a6a6a6" font-size="10.5">${tk.label}</text>`
        )
        .join("");

      const allDayLegs = Boolean(
        distinctLegStyles.length > 1 &&
        distinctLegStyles.every((st) => /^day-\d+$/.test(String((st && st.style) || "")))
      );
      const defLegObj = distinctLegStyles.find((st) => st && st.is_default);
      const defLegFilterLabel =
        defLegObj && /^day-\d+$/.test(String(defLegObj.style || ""))
          ? String(defLegObj.label || "Day 1")
          : "Walk only";
      const segNote = isMultiSeg && legFilter === "all"
        ? (allDayLegs ? ` · ${distinctLegStyles.length} days` : ` · ${rawSegs.length} tracks`)
        : "";
      const primaryAxis = leftAxis || rightAxis;
      let summaryPrefix = primaryAxis ? primaryAxis.spec.summaryName : "Telemetry";
      if (legFilter === "default") {
        summaryPrefix = defLegFilterLabel;
      } else if (legFilter !== "all" && activeSegStyles && activeSegStyles[0]) {
        summaryPrefix = activeSegStyles[0].label || legFilter;
      }
      const summaryParts = [];
      if (leftAxis) summaryParts.push(leftAxis.spec.formatRange(leftAxis.minData, leftAxis.maxData));
      if (rightAxis) summaryParts.push(rightAxis.spec.formatRange(rightAxis.minData, rightAxis.maxData));
      const defaultSummary = `${summaryPrefix}: ${summaryParts.join(" · ")}${segNote}`;

      let legSelectHtml = "";
      if (canFilterLegs) {
        const allOptLabel = allDayLegs ? "All days" : "All legs";
        const legOpts = [`<option value="all"${legFilter === "all" ? " selected" : ""}>${allOptLabel}</option>`];
        if (hasDefaultLeg && hasNonDefaultLeg) {
          legOpts.push(`<option value="default"${legFilter === "default" ? " selected" : ""}>${escapeHtml(defLegFilterLabel)}</option>`);
        }
        distinctLegStyles.forEach((st) => {
          if (hasDefaultLeg && hasNonDefaultLeg && st.is_default) return;
          const k = String(st.style || "");
          const lbl = String(st.label || k);
          legOpts.push(`<option value="${escapeHtml(k)}"${legFilter === k ? " selected" : ""}>${escapeHtml(lbl)}</option>`);
        });
        legSelectHtml =
          `<select class="elevation-select elevation-select-leg" data-select="legfilter" aria-label="Track legs" title="Filter track legs">` +
            legOpts.join("") +
          `</select>`;
      }

      const xOptions = [
        `<option value="mi"${activeXMode === "mi" ? " selected" : ""}>mi</option>`,
        `<option value="km"${activeXMode === "km" ? " selected" : ""}>km</option>`,
      ];
      if (hasTime) {
        xOptions.push(
          `<option value="elapsed"${activeXMode === "elapsed" ? " selected" : ""}>Elapsed</option>`,
          `<option value="wall"${activeXMode === "wall" ? " selected" : ""}>Time</option>`
        );
      }

      const yBoxX = 21;
      const yBoxW = Math.max(44, padL - 23);
      const tBoxX = rightX + 3;
      const tBoxW = Math.max(44, padR - 23);

      // Locate visited hills on the plotted elevation profile (using first summit pass)
      const elevHills = [];
      const hillElevAxis =
        leftAxis && leftAxis.spec.family === "ele"
          ? leftAxis
          : rightAxis && rightAxis.spec.family === "ele"
            ? rightAxis
            : null;
      if (hillElevAxis && hillList.length) {
        const toRad = Math.PI / 180;
        const distMeters = function (lat1, lon1, lat2, lon2) {
          const dLat = (lat2 - lat1) * toRad;
          const dLon = (lon2 - lon1) * toRad;
          const a =
            Math.sin(dLat / 2) * Math.sin(dLat / 2) +
            Math.cos(lat1 * toRad) * Math.cos(lat2 * toRad) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
          return 6371000 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
        };
        hillList.forEach(function (h) {
          let bestD = Infinity;
          let bestRec = null;
          const seq = [];
          for (let si = 0; si < segLayouts.length; si++) {
            const lay = segLayouts[si];
            for (let pi = 0; pi < lay.pts.length; pi++) {
              const pt = lay.pts[pi];
              if (pt.length < 4 || pt[2] == null || pt[3] == null) continue;
              const d = distMeters(pt[2], pt[3], h.lat, h.lon);
              const rec = { si, pt, d };
              seq.push(rec);
              if (d < bestD) {
                bestD = d;
                bestRec = rec;
              }
            }
          }
          if (!bestRec || bestD > 500) return;
          const passThresh = Math.max(bestD + 35, 90);
          let chosen = bestRec;
          for (let i = 0; i < seq.length; i++) {
            if (seq[i].d <= passThresh) {
              let j = i;
              while (j + 1 < seq.length && seq[j + 1].d <= seq[j].d) j++;
              chosen = seq[j];
              break;
            }
          }
          const hx = xForSegVal(chosen.si, segXValOf(chosen.si, chosen.pt));
          const hv = hillElevAxis.spec.valueOf(chosen.pt, null);
          if (hv == null) return;
          const hy = hillElevAxis.yForVal(hv);
          elevHills.push({ hill: h, x: hx, y: hy, href: resolveRootUrl(rootPrefix, h.url) });
        });
      }

      const hillMarkerY = 11;
      const hillMarkerR = 7;
      let hillDropsSvg = "";
      let hillMarkersSvg = "";
      if (elevHills.length) {
        elevHills.sort((a, b) => a.x - b.x);
        const mxList = layoutNonOverlappingCenters(
          elevHills.map((eh) => eh.x),
          hillMarkerR * 2,
          3,
          padL + hillMarkerR + 1,
          padL + plotW - hillMarkerR - 1
        );
        elevHills.forEach((eh, idx) => {
          eh.mx = mxList[idx];
          eh.my = hillMarkerY;
        });

        hillDropsSvg =
          `<g class="elev-hill-drops" style="pointer-events:none;">` +
          elevHills
            .map((eh, idx) => {
              const x1 = eh.mx.toFixed(1);
              const y1 = (eh.my + hillMarkerR).toFixed(1);
              const x2 = eh.x.toFixed(1);
              const y2 = eh.y.toFixed(1);
              return (
                `<g class="elev-hill-drop" data-hill-drop-idx="${idx}">` +
                  `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="rgba(167,139,250,0.45)" stroke-width="1" stroke-dasharray="2 2"/>` +
                  `<circle cx="${x2}" cy="${y2}" r="2.4" fill="#7c3aed" stroke="#ffffff" stroke-width="0.9"/>` +
                `</g>`
              );
            })
            .join("") +
          `</g>`;

        hillMarkersSvg =
          `<g class="elev-hills">` +
          elevHills
            .map((eh, idx) => {
              const h = eh.hill;
              const label = h.metres ? `${h.name} (${Math.round(h.metres)} m)` : h.name;
              const inner =
                `<circle cx="0" cy="0" r="${hillMarkerR}" fill="#7c3aed" stroke="#ffffff" stroke-width="1.3"/>` +
                `<path d="M12 4 3 19h18L12 4zm0 4.2 3.3 5.5-1.9-1.1-1.4 1.5-1.4-1.5-1.9 1.1L12 8.2z" fill="#ffffff" transform="translate(-5.04,-5.04) scale(0.42)"/>`;
              const body = eh.href
                ? `<a href="${eh.href}" class="elev-hill-link" aria-label="${escapeHtml(label)}">${inner}</a>`
                : inner;
              return `<g class="elev-hill-marker" data-hill-idx="${idx}" transform="translate(${eh.mx.toFixed(1)},${eh.my.toFixed(1)})">${body}</g>`;
            })
            .join("") +
          `</g>`;
      }

      const rightSelectClass = rightSpec ? rightSpec.secSelectClass : "";
      const secCol = rightAxis ? rightAxis.spec.secColour : "#a78bfa";

      container.innerHTML =
        `<div class="elevation-header">` +
          `<span class="elevation-title">${defaultSummary}</span>` +
          legSelectHtml +
        `</div>` +
        `<svg viewBox="0 0 ${W} ${H}" aria-label="Walk telemetry profile">` +
          legBandSvgParts.join("") +
          yGridSvg +
          rightGridSvg +
          gapBandsSvg +
          legDividerSvgParts.join("") +
          xGridSvg +
          xAxisBaseSvg +
          `<text x="${(padL + plotW / 2).toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="#a6a6a6" font-size="11">${xAxisLabel}</text>` +
          areaSvgParts.join("") +
          secSvgParts.join("") +
          lineSvgParts.join("") +
          hillDropsSvg +
          `<g class="elev-hover-extra" style="pointer-events:none;"></g>` +
          `<g class="elev-hover" style="display:none;pointer-events:none;">` +
            `<line class="elev-vline" x1="0" y1="0" x2="0" y2="${baseY}" stroke="#e5c158" stroke-width="1.2" stroke-dasharray="4 3"/>` +
            (leftAxis
              ? `<line class="elev-hline" x1="${padL}" y1="0" x2="0" y2="0" stroke="#e5c158" stroke-width="1.2" stroke-dasharray="4 3"/>` +
                `<circle class="elev-dot" cx="0" cy="0" r="4.5" fill="#cc9933" stroke="#ffffff" stroke-width="1.8"/>` +
                `<rect class="elev-ybox" x="${yBoxX}" y="0" width="${yBoxW}" height="17" rx="3" fill="#cc9933"/>` +
                `<text class="elev-ylabel" x="${yBoxX + yBoxW / 2}" y="0" text-anchor="middle" dominant-baseline="middle" fill="#1a1a1a" font-size="9.5" font-weight="700"></text>`
              : "") +
            `<rect class="elev-xbox" x="0" y="${baseY + 2}" width="54" height="17" rx="3" fill="#cc9933"/>` +
            `<text class="elev-xlabel" x="0" y="${baseY + 10.5}" text-anchor="middle" dominant-baseline="middle" fill="#1a1a1a" font-size="10" font-weight="700"></text>` +
            (rightAxis
              ? `<line class="elev-thline" x1="0" y1="0" x2="${rightX}" y2="0" stroke="${secCol}" stroke-width="1.2" stroke-dasharray="4 3"/>` +
                `<circle class="elev-tdot" cx="0" cy="0" r="3.8" fill="${secCol}" stroke="#ffffff" stroke-width="1.5"/>` +
                `<rect class="elev-tbox" x="${tBoxX}" y="0" width="${tBoxW}" height="17" rx="3" fill="${secCol}"/>` +
                `<text class="elev-tlabel" x="${tBoxX + tBoxW / 2}" y="0" text-anchor="middle" dominant-baseline="middle" fill="#1a1a1a" font-size="9.5" font-weight="700"></text>`
              : "") +
          `</g>` +
          `<rect class="elev-hit" x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="transparent" style="cursor:crosshair;"/>` +
          legRibbonSvgParts.join("") +
          ribbonBadgeSvgParts.join("") +
          hillMarkersSvg +
        `</svg>` +
        `<div class="elevation-controls">` +
          `<select class="elevation-select elevation-control-left" data-select="yaxis-left" aria-label="Primary vertical axis" title="Primary vertical axis">` +
            buildAxisOptionsHtml(activeLeft, activeRight, hasSpeed, hasTemp) +
          `</select>` +
          `<select class="elevation-select elevation-control-center" data-select="xmode" aria-label="Horizontal axis" title="Horizontal axis">` +
            xOptions.join("") +
          `</select>` +
          `<select class="elevation-select elevation-control-right${rightSelectClass}" data-select="yaxis-right" aria-label="Secondary vertical axis" title="Secondary vertical axis">` +
            buildAxisOptionsHtml(activeRight, activeLeft, hasSpeed, hasTemp) +
          `</select>` +
        `</div>` +
        (elevHills.length ? `<div class="elev-hill-tooltip" role="tooltip" hidden></div>` : "");

      applyHighlightFn = function (styleKey) {
        highlightedStyle = styleKey || null;
        if (!hasLegStyles) return;
        const els = container.querySelectorAll(".elev-leg-area, .elev-leg-line, .elev-leg-band, .elev-leg-ribbon");
        els.forEach((node) => {
          const match = !highlightedStyle || node.getAttribute("data-leg-style") === highlightedStyle;
          node.classList.toggle("is-leg-dimmed", Boolean(highlightedStyle) && !match);
          node.classList.toggle("is-leg-active", Boolean(highlightedStyle) && match);
        });
      };
      if (highlightedStyle) applyHighlightFn(highlightedStyle);

      const legSel = container.querySelector('select[data-select="legfilter"]');
      if (legSel) {
        legSel.addEventListener("change", () => {
          legFilter = legSel.value;
          if (legCallbacks && typeof legCallbacks.onFilterChange === "function") {
            legCallbacks.onFilterChange(legFilter);
          }
          draw();
        });
      }

      if (showLegRibbon) {
        container.querySelectorAll(".elev-leg-ribbon").forEach((rib) => {
          const stKey = rib.getAttribute("data-leg-style");
          const onEnter = () => {
            applyHighlightFn(stKey);
            if (legCallbacks && typeof legCallbacks.onHighlight === "function") legCallbacks.onHighlight(stKey);
          };
          const onLeave = () => {
            applyHighlightFn(null);
            if (legCallbacks && typeof legCallbacks.onHighlight === "function") legCallbacks.onHighlight(null);
          };
          const onToggle = () => {
            if (!canFilterLegs) return;
            const stObj = distinctLegStyles.find((d) => String(d.style) === stKey);
            const target = stObj && stObj.is_default && hasDefaultLeg && hasNonDefaultLeg ? "default" : stKey;
            legFilter = legFilter === target ? "all" : target;
            if (legCallbacks && typeof legCallbacks.onFilterChange === "function") {
              legCallbacks.onFilterChange(legFilter);
            }
            draw();
          };
          rib.addEventListener("mouseenter", onEnter);
          rib.addEventListener("mouseleave", onLeave);
          rib.addEventListener("focus", onEnter);
          rib.addEventListener("blur", onLeave);
          rib.addEventListener("click", onToggle);
          rib.addEventListener("keydown", (e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onToggle();
            }
          });
        });
      }

      const yLeftSel = container.querySelector('select[data-select="yaxis-left"]');
      if (yLeftSel) {
        yLeftSel.addEventListener("change", () => {
          const next = yLeftSel.value;
          if (next === "off" && activeRight === "off") return;
          if (next !== "off" && next === activeRight) {
            rightMetricPref = activeLeft;
          }
          leftMetric = next;
          try {
            if (window.localStorage) {
              window.localStorage.setItem("walks-blog-elev-left", leftMetric);
              if (rightMetricPref != null) window.localStorage.setItem("walks-blog-elev-right", rightMetricPref);
            }
          } catch (_) {}
          draw();
        });
      }

      const yRightSel = container.querySelector('select[data-select="yaxis-right"]');
      if (yRightSel) {
        yRightSel.addEventListener("change", () => {
          const next = yRightSel.value;
          if (next === "off" && activeLeft === "off") return;
          if (next !== "off" && next === activeLeft) {
            leftMetric = activeRight;
          }
          rightMetricPref = next;
          try {
            if (window.localStorage) {
              window.localStorage.setItem("walks-blog-elev-right", rightMetricPref);
              window.localStorage.setItem("walks-blog-elev-left", leftMetric);
            }
          } catch (_) {}
          draw();
        });
      }

      const xSel = container.querySelector('select[data-select="xmode"]');
      if (xSel) {
        xSel.addEventListener("change", () => {
          xMode = xSel.value;
          try {
            if (window.localStorage) window.localStorage.setItem("walks-blog-elev-xmode", xMode);
          } catch (_) {}
          draw();
        });
      }

      const svg = container.querySelector("svg");
      const hit = container.querySelector(".elev-hit");
      const titleEl = container.querySelector(".elevation-title");
      const hoverExtra = container.querySelector(".elev-hover-extra");
      const hoverG = container.querySelector(".elev-hover");
      const hline = container.querySelector(".elev-hline");
      const vline = container.querySelector(".elev-vline");
      const dot = container.querySelector(".elev-dot");
      const ybox = container.querySelector(".elev-ybox");
      const ylabel = container.querySelector(".elev-ylabel");
      const xbox = container.querySelector(".elev-xbox");
      const xlabel = container.querySelector(".elev-xlabel");
      const thline = container.querySelector(".elev-thline");
      const tdot = container.querySelector(".elev-tdot");
      const tbox = container.querySelector(".elev-tbox");
      const tlabel = container.querySelector(".elev-tlabel");

      function layoutNonOverlappingCenters(targets, boxW, gap, minCenter, maxCenter) {
        const n = targets.length;
        if (!n) return [];
        const step = boxW + gap;
        const blocks = [];
        for (let i = 0; i < n; i++) {
          blocks.push({ start: i, end: i, sum: targets[i] - i * step, count: 1 });
          while (blocks.length >= 2) {
            const b = blocks[blocks.length - 1];
            const a = blocks[blocks.length - 2];
            if (a.sum / a.count > b.sum / b.count) {
              a.end = b.end;
              a.sum += b.sum;
              a.count += b.count;
              blocks.pop();
            } else {
              break;
            }
          }
        }
        const centers = new Array(n);
        for (let bi = 0; bi < blocks.length; bi++) {
          const blk = blocks[bi];
          const meanU = blk.sum / blk.count;
          for (let i = blk.start; i <= blk.end; i++) {
            centers[i] = meanU + i * step;
          }
        }
        if (centers[0] < minCenter) {
          const shift = minCenter - centers[0];
          for (let i = 0; i < n; i++) centers[i] += shift;
        }
        if (centers[n - 1] > maxCenter) {
          const shift = centers[n - 1] - maxCenter;
          for (let i = 0; i < n; i++) centers[i] -= shift;
        }
        for (let i = 0; i < n; i++) {
          const lo = i === 0 ? minCenter : centers[i - 1] + step;
          if (centers[i] < lo) centers[i] = lo;
        }
        return centers;
      }

      function formatXVal(xv) {
        if (activeXMode === "elapsed") return formatElapsed(xv);
        if (activeXMode === "wall") return formatWallTime(xv);
        return `${xv.toFixed(2)} ${activeXMode}`;
      }

      function showSamples(samples, mapPointSample) {
        if (!samples || !samples.length) {
          hideHover();
          return;
        }
        const primary = samples[0];
        const hasSpanFor = (s) =>
          s.xStart != null &&
          s.xEnd != null &&
          xForSegVal(s.segIdx, s.xEnd) - xForSegVal(s.segIdx, s.xStart) >= 6;
        const labelFor = (s) =>
          hasSpanFor(s) ? `${formatXVal(s.xStart)}–${formatXVal(s.xEnd)}` : formatXVal(s.xVal);

        const xLabels = samples.map(labelFor);
        const anySpan = samples.some(hasSpanFor);
        const xBoxW = anySpan ? 78 : isTimeMode ? 44 : 54;
        const xGap = 4;
        const targets = samples.map((s) => xForSegVal(s.segIdx, s.xVal));
        const boxCenters = layoutNonOverlappingCenters(
          targets,
          xBoxW,
          xGap,
          padL + xBoxW / 2,
          padL + plotW - xBoxW / 2
        );

        const extraSvg = [];
        const primarySpan = hasSpanFor(primary);
        const px = targets[0];

        hoverG.style.display = "";

        const hasLeftPt = Boolean(leftAxis && primary.leftVal != null);
        const hasRightPt = Boolean(rightAxis && primary.rightVal != null);
        const pyLeft = hasLeftPt ? leftAxis.yForVal(primary.leftVal) : null;
        const pyRight = hasRightPt ? rightAxis.yForVal(primary.rightVal) : null;
        const vlineTop =
          pyLeft != null && pyRight != null
            ? Math.min(pyLeft, pyRight)
            : pyLeft != null
              ? pyLeft
              : pyRight != null
                ? pyRight
                : padT;

        if (primarySpan) {
          const sx1 = xForSegVal(primary.segIdx, primary.xStart);
          const sx2 = xForSegVal(primary.segIdx, primary.xEnd);
          vline.style.display = "none";
          if (dot) dot.style.display = "none";
          if (hline) {
            if (pyLeft != null) {
              hline.style.display = "";
              hline.setAttribute("y1", pyLeft.toFixed(1));
              hline.setAttribute("x2", sx1.toFixed(1));
              hline.setAttribute("y2", pyLeft.toFixed(1));
            } else {
              hline.style.display = "none";
            }
          }
          const spanY = pyLeft != null ? pyLeft : pyRight != null ? pyRight : padT;
          extraSvg.push(
            `<rect x="${sx1.toFixed(1)}" y="${spanY.toFixed(1)}" width="${(sx2 - sx1).toFixed(1)}" height="${Math.max(0, baseY - spanY).toFixed(1)}" fill="rgba(204,153,51,0.26)"/>`,
            `<line x1="${sx1.toFixed(1)}" y1="${spanY.toFixed(1)}" x2="${sx1.toFixed(1)}" y2="${baseY}" stroke="#e5c158" stroke-width="1.2" stroke-dasharray="4 3"/>`,
            `<line x1="${sx2.toFixed(1)}" y1="${spanY.toFixed(1)}" x2="${sx2.toFixed(1)}" y2="${baseY}" stroke="#e5c158" stroke-width="1.2" stroke-dasharray="4 3"/>`,
            `<line x1="${sx1.toFixed(1)}" y1="${spanY.toFixed(1)}" x2="${sx2.toFixed(1)}" y2="${spanY.toFixed(1)}" stroke="#ffffff" stroke-width="2.5" stroke-linecap="round"/>`,
            `<line x1="${sx1.toFixed(1)}" y1="${spanY.toFixed(1)}" x2="${sx2.toFixed(1)}" y2="${spanY.toFixed(1)}" stroke="#cc9933" stroke-width="1.5" stroke-linecap="round"/>`
          );
        } else {
          vline.style.display = "";
          vline.setAttribute("x1", px.toFixed(1));
          vline.setAttribute("y1", vlineTop.toFixed(1));
          vline.setAttribute("x2", px.toFixed(1));
          if (hline && dot) {
            if (pyLeft != null) {
              hline.style.display = "";
              dot.style.display = "";
              hline.setAttribute("y1", pyLeft.toFixed(1));
              hline.setAttribute("x2", px.toFixed(1));
              hline.setAttribute("y2", pyLeft.toFixed(1));
              dot.setAttribute("cx", px.toFixed(1));
              dot.setAttribute("cy", pyLeft.toFixed(1));
            } else {
              hline.style.display = "none";
              dot.style.display = "none";
            }
          }
        }

        let leftReadout = "";
        if (leftAxis && ybox && ylabel) {
          if (pyLeft != null) {
            ybox.style.display = "";
            ylabel.style.display = "";
            const yBoxTop = Math.max(2, Math.min(baseY - 17, pyLeft - 8.5));
            ybox.setAttribute("y", yBoxTop.toFixed(1));
            ylabel.setAttribute("y", (yBoxTop + 8.5).toFixed(1));
            ylabel.textContent = leftAxis.spec.formatHover(primary.leftVal);
            leftReadout = ` &middot; ${leftAxis.spec.formatReadout(primary.leftVal)}`;
          } else {
            ybox.style.display = "none";
            ylabel.style.display = "none";
          }
        }

        const xBoxLeft = boxCenters[0] - xBoxW / 2;
        xbox.setAttribute("width", String(xBoxW));
        xbox.setAttribute("x", xBoxLeft.toFixed(1));
        xlabel.setAttribute("x", boxCenters[0].toFixed(1));
        xlabel.textContent = xLabels[0];

        let rightReadout = "";
        if (rightAxis && thline && tdot && tbox && tlabel) {
          if (pyRight != null) {
            const tStartX = primarySpan ? xForSegVal(primary.segIdx, primary.xEnd) : px;
            thline.style.display = "";
            tdot.style.display = primarySpan ? "none" : "";
            tbox.style.display = "";
            tlabel.style.display = "";
            thline.setAttribute("x1", tStartX.toFixed(1));
            thline.setAttribute("y1", pyRight.toFixed(1));
            thline.setAttribute("y2", pyRight.toFixed(1));
            tdot.setAttribute("cx", px.toFixed(1));
            tdot.setAttribute("cy", pyRight.toFixed(1));
            const tBoxTop = Math.max(2, Math.min(baseY - 17, pyRight - 8.5));
            tbox.setAttribute("y", tBoxTop.toFixed(1));
            tlabel.setAttribute("y", (tBoxTop + 8.5).toFixed(1));
            tlabel.textContent = rightAxis.spec.formatHover(primary.rightVal);
            rightReadout = ` &middot; ${rightAxis.spec.formatReadout(primary.rightVal)}`;
          } else {
            thline.style.display = "none";
            tdot.style.display = "none";
            tbox.style.display = "none";
            tlabel.style.display = "none";
          }
        }

        for (let i = 1; i < samples.length; i++) {
          const s = samples[i];
          const sx = targets[i];
          const sy =
            leftAxis && s.leftVal != null
              ? leftAxis.yForVal(s.leftVal)
              : rightAxis && s.rightVal != null
                ? rightAxis.yForVal(s.rightVal)
                : padT;
          const sXStr = xLabels[i];
          const sCenter = boxCenters[i];
          const sBoxLeft = sCenter - xBoxW / 2;
          if (hasSpanFor(s)) {
            const sx1 = xForSegVal(s.segIdx, s.xStart);
            const sx2 = xForSegVal(s.segIdx, s.xEnd);
            extraSvg.push(
              `<rect x="${sx1.toFixed(1)}" y="${sy.toFixed(1)}" width="${(sx2 - sx1).toFixed(1)}" height="${Math.max(0, baseY - sy).toFixed(1)}" fill="rgba(204,153,51,0.26)"/>`,
              `<line x1="${sx1.toFixed(1)}" y1="${sy.toFixed(1)}" x2="${sx1.toFixed(1)}" y2="${baseY}" stroke="#e5c158" stroke-width="1.2" stroke-dasharray="4 3"/>`,
              `<line x1="${sx2.toFixed(1)}" y1="${sy.toFixed(1)}" x2="${sx2.toFixed(1)}" y2="${baseY}" stroke="#e5c158" stroke-width="1.2" stroke-dasharray="4 3"/>`,
              `<line x1="${sx1.toFixed(1)}" y1="${sy.toFixed(1)}" x2="${sx2.toFixed(1)}" y2="${sy.toFixed(1)}" stroke="#ffffff" stroke-width="2.5" stroke-linecap="round"/>`,
              `<line x1="${sx1.toFixed(1)}" y1="${sy.toFixed(1)}" x2="${sx2.toFixed(1)}" y2="${sy.toFixed(1)}" stroke="#cc9933" stroke-width="1.5" stroke-linecap="round"/>`
            );
          } else {
            extraSvg.push(
              `<line x1="${sx.toFixed(1)}" y1="${sy.toFixed(1)}" x2="${sx.toFixed(1)}" y2="${baseY}" stroke="#e5c158" stroke-width="1.2" stroke-dasharray="4 3"/>`,
              `<circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="4.5" fill="#cc9933" stroke="#ffffff" stroke-width="1.8"/>`
            );
          }
          extraSvg.push(
            `<rect x="${sBoxLeft.toFixed(1)}" y="${baseY + 2}" width="${xBoxW}" height="17" rx="3" fill="#cc9933"/>`,
            `<text x="${sCenter.toFixed(1)}" y="${baseY + 10.5}" text-anchor="middle" dominant-baseline="middle" fill="#1a1a1a" font-size="10" font-weight="700">${sXStr}</text>`
          );
        }
        hoverExtra.innerHTML = extraSvg.join("");

        let headerXStr;
        if (samples.length === 1) {
          headerXStr = isTimeMode
            ? `${xLabels[0]} (${(primary.dKm / KM_PER_MILE).toFixed(2)} mi)`
            : xLabels[0];
        } else {
          headerXStr = xLabels.join(" &amp; ");
        }
        const activeLegSt = activeSegStyles && activeSegStyles[primary.segIdx] ? activeSegStyles[primary.segIdx] : null;
        let legReadout = "";
        if (activeLegSt) {
          const legCol = escapeHtml(activeLegSt.colour || activeLegSt.color || "#cc9933");
          const legLbl = escapeHtml(activeLegSt.label || activeLegSt.style || "Track");
          legReadout = `<span class="elev-readout-leg"><span class="elev-readout-dot" style="background:${legCol};"></span>${legLbl}</span> &middot; `;
          if (dot) dot.setAttribute("fill", activeLegSt.colour || activeLegSt.color || "#cc9933");
          applyHighlightFn(activeLegSt.style || null);
          if (legCallbacks && typeof legCallbacks.onHighlight === "function") {
            legCallbacks.onHighlight(activeLegSt.style || null);
          }
        }
        titleEl.innerHTML = `<span class="elevation-readout">${legReadout}${headerXStr}${leftReadout}${rightReadout}</span>`;
        const mp = mapPointSample || primary;
        updateMapMarker(mp.lat, mp.lon);
      }

      function showAtClientX(clientX) {
        const rect = svg.getBoundingClientRect();
        if (!rect.width) return;
        const svgX = ((clientX - rect.left) / rect.width) * W;

        // If hovering inside a disjointed-track gap band, acknowledge the gap without interpolating
        for (let gi = 0; gi < gapBands.length; gi++) {
          const g = gapBands[gi];
          if (svgX > g.pxStart && svgX < g.pxEnd) {
            hoverG.style.display = "none";
            hoverExtra.innerHTML = "";
            updateMapMarker(null, null);
            applyHighlightFn(null);
            if (legCallbacks && typeof legCallbacks.onHighlight === "function") {
              legCallbacks.onHighlight(null);
            }
            const parts = [g.ferryName ? `~ ${escapeHtml(g.ferryName)}` : "Track gap"];
            if (g.gapKm != null) {
              if (activeXMode === "km") parts.push(`${g.gapKm.toFixed(1)} km${g.ferryName ? "" : " apart"}`);
              else parts.push(`${(g.gapKm / KM_PER_MILE).toFixed(1)} mi${g.ferryName ? "" : " apart"}`);
            }
            if (g.timeGapSec != null && g.timeGapSec >= 60) {
              parts.push(formatElapsed(g.timeGapSec));
            }
            titleEl.innerHTML = `<span class="elevation-readout">${parts.join(" &middot; ")}</span>`;
            return;
          }
        }

        // Find matching (or nearest) segment
        let targetSi = 0;
        let bestDist = Infinity;
        for (let si = 0; si < segLayouts.length; si++) {
          const lay = segLayouts[si];
          if (svgX >= lay.pxStart && svgX <= lay.pxEnd) {
            targetSi = si;
            bestDist = 0;
            break;
          }
          const d = Math.min(Math.abs(svgX - lay.pxStart), Math.abs(svgX - lay.pxEnd));
          if (d < bestDist) {
            bestDist = d;
            targetSi = si;
          }
        }
        const lay = segLayouts[targetSi];
        const segW = Math.max(1e-6, lay.pxEnd - lay.pxStart);
        const frac = Math.max(0, Math.min(1, (svgX - lay.pxStart) / segW));
        const sample = sampleInSegment(targetSi, lay.xMin + frac * (lay.xMax - lay.xMin));
        showSamples([sample], sample);
      }

      function hideHover() {
        hoverG.style.display = "none";
        hoverExtra.innerHTML = "";
        titleEl.textContent = defaultSummary;
        updateMapMarker(null, null);
        applyHighlightFn(null);
        if (legCallbacks && typeof legCallbacks.onHighlight === "function") {
          legCallbacks.onHighlight(null);
        }
      }

      // Hill marker hover/focus tooltips with clickable link to /hills/<slug>/
      const hillTip = container.querySelector(".elev-hill-tooltip");
      if (hillTip && elevHills.length) {
        let hideTipTimer = null;
        const cancelHideTip = function () {
          if (hideTipTimer) {
            clearTimeout(hideTipTimer);
            hideTipTimer = null;
          }
        };
        const clearActiveDrop = function () {
          container.querySelectorAll(".elev-hill-drop.is-active").forEach((el) => el.classList.remove("is-active"));
        };
        const hideHillTip = function () {
          cancelHideTip();
          hillTip.hidden = true;
          clearActiveDrop();
          updateMapMarker(null, null);
        };
        const scheduleHideTip = function () {
          cancelHideTip();
          hideTipTimer = setTimeout(hideHillTip, 180);
        };
        const showHillTip = function (idx) {
          const eh = elevHills[idx];
          if (!eh) return;
          cancelHideTip();
          clearActiveDrop();
          const dropEl = container.querySelector(`.elev-hill-drop[data-hill-drop-idx="${idx}"]`);
          if (dropEl) dropEl.classList.add("is-active");
          hoverG.style.display = "none";
          hoverExtra.innerHTML = "";
          titleEl.textContent = defaultSummary;
          const h = eh.hill;
          const nameHtml = eh.href
            ? `<a href="${eh.href}">${escapeHtml(h.name)}</a>`
            : `<strong>${escapeHtml(h.name)}</strong>`;
          const heightParts = [];
          if (h.metres) heightParts.push(`${Math.round(h.metres).toLocaleString("en-GB")} m`);
          if (h.feet) heightParts.push(`(${Math.round(h.feet).toLocaleString("en-GB")} ft)`);
          const heightHtml = heightParts.length
            ? `<div class="elev-hill-tooltip-meta">${heightParts.join(" ")}</div>`
            : "";
          hillTip.innerHTML = `<div class="elev-hill-tooltip-name">${nameHtml}</div>${heightHtml}`;
          hillTip.hidden = false;

          const contRect = container.getBoundingClientRect();
          const svgRect = svg.getBoundingClientRect();
          const pxX = svgRect.left - contRect.left + (eh.mx / W) * svgRect.width;
          const pxY = svgRect.top - contRect.top + (eh.my / H) * svgRect.height;
          const tipW = hillTip.offsetWidth;
          const left = Math.max(8, Math.min(contRect.width - tipW - 8, pxX - tipW / 2));
          const top = pxY + 13;
          hillTip.style.left = `${left.toFixed(1)}px`;
          hillTip.style.top = `${top.toFixed(1)}px`;
          updateMapMarker(h.lat, h.lon);
        };

        container.querySelectorAll(".elev-hill-marker").forEach(function (gEl) {
          const idx = parseInt(gEl.getAttribute("data-hill-idx"), 10);
          gEl.addEventListener("mouseenter", () => showHillTip(idx));
          gEl.addEventListener("mouseleave", scheduleHideTip);
          gEl.addEventListener("focusin", () => showHillTip(idx));
          gEl.addEventListener("focusout", scheduleHideTip);
        });
        hillTip.addEventListener("mouseenter", cancelHideTip);
        hillTip.addEventListener("mouseleave", scheduleHideTip);
      }

      // Map -> elevation profile hover: find all distinct local-minimum passes near the cursor (handles there-and-back & multi-track walks)
      const hasGeo = segLayouts.some((lay) => lay.pts.some((p) => p.length >= 4 && p[2] != null && p[3] != null));
      onMapHover = function (cursorPt) {
        if (!hasGeo || !map) return;
        const ENTER_PX = 20;
        const PROMINENCE_PX = 5;
        const MIN_SEP_X = totalXSpan * 0.015;
        const cx = cursorPt.x, cy = cursorPt.y;

        const passes = [];
        for (let si = 0; si < segLayouts.length; si++) {
          const sPts = segLayouts[si].pts;
          let curMin = null;
          let peakSinceMin = 0;
          let prevPt = null;
          let prevIdx = -1;
          for (let i = 0; i < sPts.length; i++) {
            const p = sPts[i];
            if (p.length < 4 || p[2] == null || p[3] == null) {
              prevPt = null;
              continue;
            }
            const curPt = map.latLngToContainerPoint([p[2], p[3]]);
            if (prevPt !== null) {
              const dx = curPt.x - prevPt.x;
              const dy = curPt.y - prevPt.y;
              const len2 = dx * dx + dy * dy;
              let t = 0;
              if (len2 > 1e-6) {
                t = Math.max(0, Math.min(1, ((cx - prevPt.x) * dx + (cy - prevPt.y) * dy) / len2));
              }
              const projX = prevPt.x + t * dx;
              const projY = prevPt.y + t * dy;
              const distPx = Math.hypot(cx - projX, cy - projY);

              if (curMin === null) {
                if (distPx <= ENTER_PX) {
                  curMin = { distPx, segIdx: si, idx: prevIdx, idxB: i, t };
                  peakSinceMin = distPx;
                }
              } else {
                if (distPx > peakSinceMin) peakSinceMin = distPx;
                const rise = peakSinceMin - curMin.distPx;
                if (distPx < curMin.distPx && rise < PROMINENCE_PX) {
                  curMin = { distPx, segIdx: si, idx: prevIdx, idxB: i, t };
                  peakSinceMin = distPx;
                } else if (rise >= PROMINENCE_PX && distPx <= ENTER_PX && distPx < peakSinceMin) {
                  passes.push(curMin);
                  curMin = { distPx, segIdx: si, idx: prevIdx, idxB: i, t };
                  peakSinceMin = distPx;
                } else if (distPx > ENTER_PX + PROMINENCE_PX) {
                  passes.push(curMin);
                  curMin = null;
                  peakSinceMin = 0;
                }
              }
            }
            prevPt = curPt;
            prevIdx = i;
          }
          if (curMin !== null) passes.push(curMin);
        }

        if (!passes.length) {
          hideHover();
          return;
        }

        // Convert to samples and expand stationary dwells in time mode into stable shaded spans
        const rawSamples = passes.map((ps) => {
          const sPts = segLayouts[ps.segIdx].pts;
          const sample = interpolateBetween(ps.segIdx, ps.idx, ps.idxB, ps.t);
          if (isTimeMode && sample.lat != null && sample.lon != null) {
            const DWELL_M = 35;
            const anchor = L.latLng(sample.lat, sample.lon);
            let lo = ps.idx;
            while (lo > 0) {
              const q = sPts[lo - 1];
              if (q.length < 4 || q[2] == null || q[3] == null) break;
              if (anchor.distanceTo(L.latLng(q[2], q[3])) <= DWELL_M) lo--;
              else break;
            }
            let hi = Math.min(sPts.length - 1, ps.idxB);
            while (hi < sPts.length - 1) {
              const q = sPts[hi + 1];
              if (q.length < 4 || q[2] == null || q[3] == null) break;
              if (anchor.distanceTo(L.latLng(q[2], q[3])) <= DWELL_M) hi++;
              else break;
            }
            const xStart = segXValOf(ps.segIdx, sPts[lo]);
            const xEnd = segXValOf(ps.segIdx, sPts[hi]);
            if (xForSegVal(ps.segIdx, xEnd) - xForSegVal(ps.segIdx, xStart) >= 6) {
              sample.xStart = xStart;
              sample.xEnd = xEnd;
              sample.xVal = (xStart + xEnd) / 2;
            }
          }
          return { distPx: ps.distPx, sample };
        });

        const merged = [rawSamples[0]];
        for (let i = 1; i < rawSamples.length; i++) {
          const prev = merged[merged.length - 1];
          const cur = rawSamples[i];
          const sameSeg = prev.sample.segIdx === cur.sample.segIdx;
          const spansOverlap =
            sameSeg &&
            prev.sample.xEnd != null &&
            cur.sample.xStart != null &&
            cur.sample.xStart <= prev.sample.xEnd;
          if (sameSeg && (spansOverlap || Math.abs(cur.sample.xVal - prev.sample.xVal) < MIN_SEP_X)) {
            if (cur.distPx < prev.distPx) merged[merged.length - 1] = cur;
          } else {
            merged.push(cur);
          }
        }

        let closest = merged[0];
        for (let i = 1; i < merged.length; i++) {
          if (merged[i].distPx < closest.distPx) closest = merged[i];
        }
        // Keep only passes that are genuinely near the cursor relative to the closest pass
        const maxKeepDist = Math.max(closest.distPx + 8, 12);
        const filtered = merged.filter((m) => m.distPx <= maxKeepDist);
        showSamples(
          filtered.map((m) => m.sample),
          closest.sample
        );
      };
      onMapLeave = hideHover;

      hit.addEventListener("pointerdown", (e) => showAtClientX(e.clientX));
      hit.addEventListener("pointermove", (e) => showAtClientX(e.clientX));
      hit.addEventListener("pointerleave", hideHover);
      hit.addEventListener("pointercancel", hideHover);
    }

    draw();
    return {
      setHighlight: function (styleKey) {
        applyHighlightFn(styleKey || null);
      },
      setLegFilter: function (styleKey) {
        if (!canFilterLegs) return;
        const stObj = styleKey && styleKey !== "all" && styleKey !== "default"
          ? distinctLegStyles.find((d) => String(d.style) === String(styleKey))
          : null;
        const target = !styleKey || styleKey === "all"
          ? "all"
          : (styleKey === "default" || (stObj && stObj.is_default && hasDefaultLeg && hasNonDefaultLeg))
            ? "default"
            : String(styleKey);
        legFilter = legFilter === target && target !== "all" ? "all" : target;
        if (legCallbacks && typeof legCallbacks.onFilterChange === "function") {
          legCallbacks.onFilterChange(legFilter);
        }
        draw();
      },
      getLegFilter: function () {
        return legFilter;
      },
    };
  }

  document.addEventListener("DOMContentLoaded", function () {
    if (typeof L === "undefined") return;

    const DEFAULT_TRACK_COLOR = "#7c3aed";

    function extractGeoJsonLines(gj) {
      const tracks = [];
      function pushGeom(g, color, ghost) {
        if (!g) return;
        const col = color || DEFAULT_TRACK_COLOR;
        const isGhost = Boolean(ghost);
        if (g.type === "LineString" && Array.isArray(g.coordinates) && g.coordinates.length >= 2) {
          const latLngs = g.coordinates.map(function (c) { return L.latLng(c[1], c[0]); });
          tracks.push({ latLngs, color: col, ghost: isGhost, bounds: L.latLngBounds(latLngs) });
        } else if (g.type === "MultiLineString" && Array.isArray(g.coordinates)) {
          g.coordinates.forEach(function (part) {
            if (Array.isArray(part) && part.length >= 2) {
              const latLngs = part.map(function (c) { return L.latLng(c[1], c[0]); });
              tracks.push({ latLngs, color: col, ghost: isGhost, bounds: L.latLngBounds(latLngs) });
            }
          });
        }
      }
      if (gj.type === "FeatureCollection" && Array.isArray(gj.features)) {
        gj.features.forEach(function (f) {
          const fp = f && f.properties;
          if (fp && (fp.kind === "ferry" || (fp.pattern && fp.pattern !== "chevrons"))) return;
          const col = fp && (fp.colour || fp.color) ? (fp.colour || fp.color) : DEFAULT_TRACK_COLOR;
          pushGeom(f && f.geometry, col, fp && fp.ghost);
        });
      } else if (gj.type === "Feature") {
        const fp = gj.properties;
        if (!(fp && (fp.kind === "ferry" || (fp.pattern && fp.pattern !== "chevrons")))) {
          const col = fp && (fp.colour || fp.color) ? (fp.colour || fp.color) : DEFAULT_TRACK_COLOR;
          pushGeom(gj.geometry, col, fp && fp.ghost);
        }
      } else {
        pushGeom(gj, DEFAULT_TRACK_COLOR, false);
      }
      return tracks;
    }

    function extractGeoJsonCycles(gj) {
      const cycles = [];
      function pushCoords(coords, color, meta) {
        if (!Array.isArray(coords) || coords.length < 2) return;
        const latLngs = coords.map(function (c) { return L.latLng(c[1], c[0]); });
        const opacity = meta && meta.opacity != null ? meta.opacity : 0.95;
        const ghost = Boolean(meta && meta.ghost);
        cycles.push({ latLngs, color: color || DEFAULT_TRACK_COLOR, opacity, ghost, bounds: L.latLngBounds(latLngs), meta: meta || {} });
      }
      if (gj.type === "FeatureCollection" && Array.isArray(gj.features)) {
        gj.features.forEach(function (f) {
          const fp = f && f.properties;
          if (!fp || fp.pattern !== "cycle" || !f.geometry) return;
          const col = fp.colour || fp.color || DEFAULT_TRACK_COLOR;
          if (f.geometry.type === "LineString") pushCoords(f.geometry.coordinates, col, fp);
          else if (f.geometry.type === "MultiLineString") {
            (f.geometry.coordinates || []).forEach(function (part) { pushCoords(part, col, fp); });
          }
        });
      } else if (gj.type === "Feature" && gj.properties && Array.isArray(gj.properties.styled_tracks)) {
        gj.properties.styled_tracks.forEach(function (st) {
          if (!st || st.pattern !== "cycle" || !Array.isArray(st.coords)) return;
          const col = st.colour || st.color || gj.properties.colour || gj.properties.color || DEFAULT_TRACK_COLOR;
          st.coords.forEach(function (part) { pushCoords(part, col, st); });
        });
      }
      return cycles;
    }

    function extractGeoJsonFerries(gj) {
      const ferries = [];
      function pushCoords(coords, meta, fallbackColor) {
        if (!Array.isArray(coords) || coords.length < 2) return;
        const latLngs = coords.map(function (c) { return L.latLng(c[1], c[0]); });
        const color = (meta && (meta.colour || meta.color)) || fallbackColor || DEFAULT_TRACK_COLOR;
        const ghost = Boolean(meta && meta.ghost);
        ferries.push({ latLngs, bounds: L.latLngBounds(latLngs), meta: meta || {}, color, ghost });
      }
      if (gj.type === "FeatureCollection" && Array.isArray(gj.features)) {
        gj.features.forEach(function (f) {
          if (!f || !f.properties || f.properties.kind !== "ferry" || !f.geometry) return;
          if (f.geometry.type === "LineString") {
            pushCoords(f.geometry.coordinates, f.properties, null);
          } else if (f.geometry.type === "MultiLineString" && Array.isArray(f.geometry.coordinates)) {
            f.geometry.coordinates.forEach(function (part) { pushCoords(part, f.properties, null); });
          }
        });
      } else if (gj.type === "Feature" && gj.properties && Array.isArray(gj.properties.ferries)) {
        const parentColor = gj.properties.colour || gj.properties.color || DEFAULT_TRACK_COLOR;
        gj.properties.ferries.forEach(function (fc) {
          if (fc && Array.isArray(fc.coords) && fc.coords.length >= 2) {
            pushCoords(fc.coords, fc, parentColor);
          }
        });
      }
      return ferries;
    }

    const GAP_CONNECTOR_MAX_M = 5000;
    const FERRY_GAP_MATCH_M = 250;

    function extractGeoJsonGapConnectors(gj, ferries) {
      const gaps = [];
      const ferryEndpoints = (ferries || []).map(function (fr) {
        const pts = fr.latLngs || [];
        return pts.length >= 2 ? [pts[0], pts[pts.length - 1]] : null;
      }).filter(Boolean);

      function isCoveredByFerry(a, b) {
        for (let i = 0; i < ferryEndpoints.length; i++) {
          const [fa, fb] = ferryEndpoints[i];
          if (
            (a.distanceTo(fa) <= FERRY_GAP_MATCH_M && b.distanceTo(fb) <= FERRY_GAP_MATCH_M) ||
            (a.distanceTo(fb) <= FERRY_GAP_MATCH_M && b.distanceTo(fa) <= FERRY_GAP_MATCH_M)
          ) {
            return true;
          }
        }
        return false;
      }

      function scanGeom(g, color) {
        if (!g || g.type !== "MultiLineString" || !Array.isArray(g.coordinates) || g.coordinates.length < 2) return;
        const col = color || DEFAULT_TRACK_COLOR;
        const parts = g.coordinates.filter(function (part) { return Array.isArray(part) && part.length >= 2; });
        for (let i = 0; i + 1 < parts.length; i++) {
          const prev = parts[i];
          const next = parts[i + 1];
          const endCoord = prev[prev.length - 1];
          const startCoord = next[0];
          const a = L.latLng(endCoord[1], endCoord[0]);
          const b = L.latLng(startCoord[1], startCoord[0]);
          const distM = a.distanceTo(b);
          if (distM > 0 && distM < GAP_CONNECTOR_MAX_M && !isCoveredByFerry(a, b)) {
            gaps.push({ latLngs: [a, b], color: col });
          }
        }
      }

      if (gj && gj.type === "FeatureCollection" && Array.isArray(gj.features)) {
        gj.features.forEach(function (f) {
          if (!f || (f.properties && f.properties.kind === "ferry")) return;
          const col = (f.properties && f.properties.color) || DEFAULT_TRACK_COLOR;
          scanGeom(f.geometry, col);
        });
      } else if (gj && gj.type === "Feature") {
        if (!(gj.properties && gj.properties.kind === "ferry")) {
          const col = (gj.properties && gj.properties.color) || DEFAULT_TRACK_COLOR;
          scanGeom(gj.geometry, col);
        }
      } else if (gj) {
        scanGeom(gj, DEFAULT_TRACK_COLOR);
      }
      return gaps;
    }

    function buildGapConnectorLayer(gj, ferries) {
      const gaps = extractGeoJsonGapConnectors(gj, ferries);
      if (!gaps.length) return null;
      const group = L.layerGroup();
      gaps.forEach(function (gap) {
        L.polyline(gap.latLngs, {
          color: gap.color,
          weight: 2.5,
          opacity: 0.75,
          dashArray: "2, 7",
          lineCap: "round",
          interactive: false,
          className: "map-gap-connector",
        }).addTo(group);
      });
      return group;
    }

    // Smoothly blend from solid line (0) when viewport >= 22 km wide to full chevrons (1) when <= 9 km wide
    function computeChevronBlend(map) {
      const b = map.getBounds();
      if (!b || !b.isValid()) return 0;
      const lat = map.getCenter().lat;
      const widthKm = L.latLng(lat, b.getWest()).distanceTo(L.latLng(lat, b.getEast())) / 1000;
      const HI_KM = 22.0;
      const LO_KM = 9.0;
      if (widthKm >= HI_KM) return 0;
      if (widthKm <= LO_KM) return 1;
      const t = (Math.log(HI_KM) - Math.log(widthKm)) / (Math.log(HI_KM) - Math.log(LO_KM));
      return t * t * (3 - 2 * t); // smoothstep
    }

    // Detect symbols on overlapping opposite-direction legs in screen space and compute a
    // smooth UK keep-left lateral offset (0 on single-pass sections, tapering smoothly at transitions).
    function computeOppositeOverlapOffsets(placements, radiusPx, minAlongPx, maxOffsetPx) {
      const n = placements.length;
      const offsets = new Float32Array(n);
      if (n < 2 || maxOffsetPx <= 0.05) return offsets;
      const cell = Math.max(4, radiusPx);
      const r2 = radiusPx * radiusPx;
      const grid = new Map();
      for (let i = 0; i < n; i++) {
        const p = placements[i];
        const gx = Math.floor(p.x / cell);
        const gy = Math.floor(p.y / cell);
        const key = `${gx},${gy}`;
        let bucket = grid.get(key);
        if (!bucket) {
          bucket = [];
          grid.set(key, bucket);
        }
        bucket.push(i);
      }

      const rawHit = new Uint8Array(n);
      for (let i = 0; i < n; i++) {
        const a = placements[i];
        const gx = Math.floor(a.x / cell);
        const gy = Math.floor(a.y / cell);
        let found = false;
        for (let dy = -1; dy <= 1 && !found; dy++) {
          for (let dx = -1; dx <= 1 && !found; dx++) {
            const bucket = grid.get(`${gx + dx},${gy + dy}`);
            if (!bucket) continue;
            for (let k = 0; k < bucket.length; k++) {
              const j = bucket[k];
              if (j === i) continue;
              const b = placements[j];
              if (a.trackIdx === b.trackIdx && Math.abs(a.cumPx - b.cumPx) < minAlongPx) continue;
              const ddx = a.x - b.x;
              const ddy = a.y - b.y;
              if (ddx * ddx + ddy * ddy > r2) continue;
              if (a.ux * b.ux + a.uy * b.uy < -0.5) {
                found = true;
                break;
              }
            }
          }
        }
        if (found) rawHit[i] = 1;
      }

      // Taper smoothly over 1 placement on each side of an overlapping stretch
      for (let i = 0; i < n; i++) {
        if (rawHit[i]) {
          offsets[i] = maxOffsetPx;
        } else {
          const prevSame = i > 0 && placements[i - 1].trackIdx === placements[i].trackIdx && rawHit[i - 1];
          const nextSame = i + 1 < n && placements[i + 1].trackIdx === placements[i].trackIdx && rawHit[i + 1];
          if (prevSame || nextSame) offsets[i] = maxOffsetPx * 0.5;
        }
      }
      return offsets;
    }

    const ChevronTrackLayer = L.Layer.extend({
      initialize: function (tracks, options) {
        this._tracks = tracks || [];
        this._step = (options && options.step) || 9;
        this._baseLayer = (options && options.baseLayer) || null;
        this._colorPaths = new Map();
      },
      setTracks: function (tracks) {
        this._tracks = tracks || [];
        this._reset();
      },
      setBaseLayer: function (baseLayer) {
        this._baseLayer = baseLayer || null;
        this._reset();
      },
      onAdd: function (map) {
        this._map = map;
        const ns = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(ns, "svg");
        svg.setAttribute("class", "leaflet-zoom-hide map-chevron-layer");
        svg.style.position = "absolute";
        svg.style.pointerEvents = "none";
        svg.style.transition = "opacity 160ms ease";

        const halo = document.createElementNS(ns, "path");
        halo.setAttribute("fill", "none");
        halo.setAttribute("stroke", "#ffffff");
        halo.setAttribute("stroke-width", "3.2");
        halo.setAttribute("stroke-opacity", "0.72");
        halo.setAttribute("stroke-linecap", "round");
        halo.setAttribute("stroke-linejoin", "round");

        const colorGroup = document.createElementNS(ns, "g");

        svg.appendChild(halo);
        svg.appendChild(colorGroup);
        this._svg = svg;
        this._halo = halo;
        this._colorGroup = colorGroup;
        this._colorPaths = new Map();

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
      _updateBaseStyle: function (blend) {
        if (!this._baseLayer || typeof this._baseLayer.setStyle !== "function") return;
        const lineOpacity = 0.88 - 0.63 * blend;
        const lineWeight = 3.0 - 1.0 * blend;
        if (typeof L !== "undefined" && this._baseLayer instanceof L.GeoJSON) {
          this._baseLayer.setStyle(function (feature) {
            const fp = feature && feature.properties;
            if (fp && (fp.kind === "ferry" || fp.pattern === "cycle")) {
              return { color: fp.colour || fp.color || "#0284c7", weight: 14, opacity: 0 };
            }
            const col = (fp && (fp.colour || fp.color)) || DEFAULT_TRACK_COLOR;
            if (fp && fp.pattern === "dashed") {
              return { color: col, weight: fp.weight || 3, opacity: fp.opacity != null ? fp.opacity : 0.65, dashArray: fp.dash_array || "6, 6" };
            }
            if (fp && fp.pattern === "solid") {
              return { color: col, weight: fp.weight || 3.5, opacity: fp.opacity != null ? fp.opacity : 0.9 };
            }
            return { color: col, weight: lineWeight, opacity: lineOpacity };
          });
        } else {
          this._baseLayer.setStyle({ weight: lineWeight, opacity: lineOpacity });
        }
      },
      _reset: function () {
        if (!this._map || !this._svg) return;
        const map = this._map;
        const blend = computeChevronBlend(map);
        this._updateBaseStyle(blend);

        if (blend <= 0.01) {
          this._svg.style.opacity = "0";
          this._halo.setAttribute("d", "");
          this._colorPaths.forEach(function (p) { p.setAttribute("d", ""); });
          return;
        }

        const pad = 48;
        const size = map.getSize();
        const topLeft = map.containerPointToLayerPoint([-pad, -pad]);
        const w = size.x + pad * 2;
        const h = size.y + pad * 2;

        L.DomUtil.setPosition(this._svg, topLeft);
        this._svg.setAttribute("width", String(w));
        this._svg.setAttribute("height", String(h));
        this._svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
        this._svg.style.opacity = blend.toFixed(3);
        this._halo.setAttribute("stroke-opacity", (0.72 * blend).toFixed(3));

        const viewBounds = map.getBounds().pad(0.15);
        const step = this._step;
        const wingScale = 0.55 + 0.45 * blend;
        const tipOffset = 2.2 * wingScale;
        const wingOffset = 3.3 * wingScale;
        const dashHalf = 2.4 * wingScale;

        const placements = [];
        for (let li = 0; li < this._tracks.length; li++) {
          const tr = this._tracks[li];
          const line = tr.latLngs;
          if (!line || line.length < 2) continue;
          if (tr.bounds && !viewBounds.intersects(tr.bounds)) continue;
          const col = tr.color || DEFAULT_TRACK_COLOR;
          const ghost = Boolean(tr.ghost);

          let carry = step * 0.5;
          let cumPx = 0;
          let symIdx = 0;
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
            let dist = carry;
            while (dist <= segLen) {
              const x = px + ux * dist;
              const y = py + uy * dist;
              if (x >= -24 && x <= w + 24 && y >= -24 && y <= h + 24) {
                placements.push({
                  x,
                  y,
                  ux,
                  uy,
                  col,
                  ghost,
                  isDash: ghost && (symIdx % 2 === 1),
                  trackIdx: li,
                  cumPx: cumPx + dist,
                });
              }
              symIdx += 1;
              dist += step;
            }
            cumPx += segLen;
            carry = dist - segLen;
            px = cx;
            py = cy;
          }
        }

        const latOffsets = computeOppositeOverlapOffsets(placements, 11, 28, 3.8 * blend);
        const allHaloParts = [];
        const partsByStyle = new Map();

        for (let i = 0; i < placements.length; i++) {
          const p = placements[i];
          const off = latOffsets[i];
          // Screen-space left of travel (ux, uy) is (uy, -ux)
          const x = p.x + p.uy * off;
          const y = p.y - p.ux * off;
          if (x < -16 || x > w + 16 || y < -16 || y > h + 16) continue;
          let seg;
          if (p.isDash) {
            const x1 = x - p.ux * dashHalf;
            const y1 = y - p.uy * dashHalf;
            const x2 = x + p.ux * dashHalf;
            const y2 = y + p.uy * dashHalf;
            seg = `M${x1.toFixed(1)},${y1.toFixed(1)}L${x2.toFixed(1)},${y2.toFixed(1)}`;
          } else {
            const nx = -p.uy;
            const ny = p.ux;
            const tx = x + p.ux * tipOffset;
            const ty = y + p.uy * tipOffset;
            const bx = x - p.ux * tipOffset;
            const by = y - p.uy * tipOffset;
            const lx = bx + nx * wingOffset;
            const ly = by + ny * wingOffset;
            const rx = bx - nx * wingOffset;
            const ry = by - ny * wingOffset;
            seg = `M${lx.toFixed(1)},${ly.toFixed(1)}L${tx.toFixed(1)},${ty.toFixed(1)}L${rx.toFixed(1)},${ry.toFixed(1)}`;
          }
          allHaloParts.push(seg);
          const strokeOp = p.ghost ? "0.72" : "1";
          const skey = `${p.col}|${strokeOp}`;
          let bucket = partsByStyle.get(skey);
          if (!bucket) {
            bucket = { col: p.col, op: strokeOp, parts: [] };
            partsByStyle.set(skey, bucket);
          }
          bucket.parts.push(seg);
        }

        this._halo.setAttribute("d", allHaloParts.join(""));

        const ns = "http://www.w3.org/2000/svg";
        const seenKeys = new Set();
        partsByStyle.forEach((bucket, skey) => {
          seenKeys.add(skey);
          let pEl = this._colorPaths.get(skey);
          if (!pEl) {
            pEl = document.createElementNS(ns, "path");
            pEl.setAttribute("fill", "none");
            pEl.setAttribute("stroke", bucket.col);
            pEl.setAttribute("stroke-opacity", bucket.op);
            pEl.setAttribute("stroke-width", "2.1");
            pEl.setAttribute("stroke-linecap", "round");
            pEl.setAttribute("stroke-linejoin", "round");
            this._colorGroup.appendChild(pEl);
            this._colorPaths.set(skey, pEl);
          }
          pEl.setAttribute("d", bucket.parts.join(""));
        });
        this._colorPaths.forEach((pEl, skey) => {
          if (!seenKeys.has(skey)) pEl.setAttribute("d", "");
        });
      },
    });

    const FERRY_COLOR = "#0284c7";
    const FerryTildeLayer = L.Layer.extend({
      initialize: function (ferries, options) {
        this._ferries = ferries || [];
        this._step = (options && options.step) || 10;
        this._dotColorPaths = new Map();
        this._tildeColorPaths = new Map();
      },
      setTracks: function (ferries) {
        this._ferries = ferries || [];
        this._reset();
      },
      onAdd: function (map) {
        this._map = map;
        const ns = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(ns, "svg");
        svg.setAttribute("class", "leaflet-zoom-hide map-ferry-layer");
        svg.style.position = "absolute";
        svg.style.pointerEvents = "none";

        const dottedGroup = document.createElementNS(ns, "g");
        dottedGroup.setAttribute("class", "map-ferry-dotted");
        dottedGroup.style.transition = "opacity 180ms ease";

        const dotHalo = document.createElementNS(ns, "path");
        dotHalo.setAttribute("fill", "none");
        dotHalo.setAttribute("stroke", "#ffffff");
        dotHalo.setAttribute("stroke-width", "4.4");
        dotHalo.setAttribute("stroke-opacity", "0.86");
        dotHalo.setAttribute("stroke-linecap", "round");
        dotHalo.setAttribute("stroke-linejoin", "round");
        dotHalo.setAttribute("stroke-dasharray", "0.1 6.5");

        const dotColorGroup = document.createElementNS(ns, "g");
        dottedGroup.appendChild(dotHalo);
        dottedGroup.appendChild(dotColorGroup);

        const tildeGroup = document.createElementNS(ns, "g");
        tildeGroup.setAttribute("class", "map-ferry-tildes");
        tildeGroup.style.transition = "opacity 180ms ease";

        const halo = document.createElementNS(ns, "path");
        halo.setAttribute("fill", "none");
        halo.setAttribute("stroke", "#ffffff");
        halo.setAttribute("stroke-width", "4.2");
        halo.setAttribute("stroke-opacity", "0.86");
        halo.setAttribute("stroke-linecap", "round");
        halo.setAttribute("stroke-linejoin", "round");

        const tildeColorGroup = document.createElementNS(ns, "g");
        tildeGroup.appendChild(halo);
        tildeGroup.appendChild(tildeColorGroup);

        svg.appendChild(dottedGroup);
        svg.appendChild(tildeGroup);
        this._svg = svg;
        this._dottedGroup = dottedGroup;
        this._dotHalo = dotHalo;
        this._dotColorGroup = dotColorGroup;
        this._dotColorPaths = new Map();
        this._tildeGroup = tildeGroup;
        this._halo = halo;
        this._tildeColorGroup = tildeColorGroup;
        this._tildeColorPaths = new Map();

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
      _getDotPath: function (color) {
        let p = this._dotColorPaths.get(color);
        if (!p) {
          p = document.createElementNS("http://www.w3.org/2000/svg", "path");
          p.setAttribute("fill", "none");
          p.setAttribute("stroke", color);
          p.setAttribute("stroke-width", "2.6");
          p.setAttribute("stroke-opacity", "0.95");
          p.setAttribute("stroke-linecap", "round");
          p.setAttribute("stroke-linejoin", "round");
          p.setAttribute("stroke-dasharray", "0.1 6.5");
          this._dotColorGroup.appendChild(p);
          this._dotColorPaths.set(color, p);
        }
        return p;
      },
      _getTildePath: function (color, opacity) {
        const key = `${color}|${opacity}`;
        let p = this._tildeColorPaths.get(key);
        if (!p) {
          p = document.createElementNS("http://www.w3.org/2000/svg", "path");
          p.setAttribute("fill", "none");
          p.setAttribute("stroke", color);
          p.setAttribute("stroke-width", "2.2");
          p.setAttribute("stroke-opacity", String(opacity));
          p.setAttribute("stroke-linecap", "round");
          p.setAttribute("stroke-linejoin", "round");
          this._tildeColorGroup.appendChild(p);
          this._tildeColorPaths.set(key, p);
        }
        return p;
      },
      _reset: function () {
        if (!this._map || !this._svg) return;
        const map = this._map;
        const blend = computeChevronBlend(map);
        const pad = 48;
        const size = map.getSize();
        const topLeft = map.containerPointToLayerPoint([-pad, -pad]);
        const w = size.x + pad * 2;
        const h = size.y + pad * 2;

        L.DomUtil.setPosition(this._svg, topLeft);
        this._svg.setAttribute("width", String(w));
        this._svg.setAttribute("height", String(h));
        this._svg.setAttribute("viewBox", `0 0 ${w} ${h}`);

        this._tildeGroup.style.opacity = blend <= 0.01 ? "0" : String(blend);
        this._dottedGroup.style.opacity = blend >= 0.99 ? "0" : String(1 - blend);

        const viewBounds = map.getBounds().pad(0.15);
        const step = this._step;
        const hw = 4.2;
        const amp = 2.6;
        const wantTildes = blend > 0.01;
        const wantDots = blend < 0.99;
        const allTildeParts = [];
        const allDotParts = [];
        const tildePartsByKey = new Map();
        const dotPartsByColor = new Map();

        function pushTilde(x, y, ux, uy, colorBucket) {
          if (x < -16 || x > w + 16 || y < -16 || y > h + 16) return;
          // Rotate 90° relative to track tangent (ux, uy) so each ~ sits perpendicular across the route
          let tx = -uy;
          let ty = ux;
          if (tx < 0 || (tx === 0 && ty < 0)) {
            tx = -tx;
            ty = -ty;
          }
          const nx = -ty;
          const ny = tx;
          const p0x = x - tx * hw;
          const p0y = y - ty * hw;
          const c1x = x - tx * (hw * 0.42) - nx * (amp * 1.65);
          const c1y = y - ty * (hw * 0.42) - ny * (amp * 1.65);
          const c2x = x + tx * (hw * 0.42) + nx * (amp * 1.65);
          const c2y = y + ty * (hw * 0.42) + ny * (amp * 1.65);
          const p1x = x + tx * hw;
          const p1y = y + ty * hw;
          const cmd = `M${p0x.toFixed(1)},${p0y.toFixed(1)}C${c1x.toFixed(1)},${c1y.toFixed(1)} ${c2x.toFixed(1)},${c2y.toFixed(1)} ${p1x.toFixed(1)},${p1y.toFixed(1)}`;
          allTildeParts.push(cmd);
          colorBucket.push(cmd);
        }

        function pushDash(x, y, ux, uy, colorBucket) {
          if (x < -16 || x > w + 16 || y < -16 || y > h + 16) return;
          const dh = 3.0;
          const cmd = `M${(x - ux * dh).toFixed(1)},${(y - uy * dh).toFixed(1)}L${(x + ux * dh).toFixed(1)},${(y + uy * dh).toFixed(1)}`;
          allTildeParts.push(cmd);
          colorBucket.push(cmd);
        }

        for (let fi = 0; fi < this._ferries.length; fi++) {
          const fr = this._ferries[fi];
          const line = fr.latLngs;
          if (!line || line.length < 2) continue;
          if (fr.bounds && !viewBounds.intersects(fr.bounds)) continue;
          const col = fr.color || DEFAULT_TRACK_COLOR;
          const ghost = Boolean(fr.ghost);
          const tildeOp = ghost ? 0.72 : 0.95;
          const tildeKey = `${col}|${tildeOp}`;

          const pts = line.map(function (ll) {
            const lp = map.latLngToLayerPoint(ll);
            return { x: lp.x - topLeft.x, y: lp.y - topLeft.y };
          });
          let totalLen = 0;
          for (let i = 1; i < pts.length; i++) {
            totalLen += Math.hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y);
          }
          if (totalLen < 2.5) continue;

          if (wantDots) {
            let segPath = `M${pts[0].x.toFixed(1)},${pts[0].y.toFixed(1)}`;
            for (let i = 1; i < pts.length; i++) {
              segPath += `L${pts[i].x.toFixed(1)},${pts[i].y.toFixed(1)}`;
            }
            allDotParts.push(segPath);
            if (!dotPartsByColor.has(col)) dotPartsByColor.set(col, []);
            dotPartsByColor.get(col).push(segPath);
          }

          if (!wantTildes) continue;
          if (!tildePartsByKey.has(tildeKey)) tildePartsByKey.set(tildeKey, { col, op: tildeOp, parts: [] });
          const colTildes = tildePartsByKey.get(tildeKey).parts;

          if (totalLen < step) {
            // Short crossing: draw one centred rotated tilde
            const p0 = pts[0];
            const p1 = pts[pts.length - 1];
            const dx = p1.x - p0.x;
            const dy = p1.y - p0.y;
            const len = Math.hypot(dx, dy) || 1;
            pushTilde((p0.x + p1.x) * 0.5, (p0.y + p1.y) * 0.5, dx / len, dy / len, colTildes);
            continue;
          }

          let carry = step * 0.5;
          let symIdx = 0;
          for (let i = 1; i < pts.length; i++) {
            const px = pts[i - 1].x;
            const py = pts[i - 1].y;
            const dx = pts[i].x - px;
            const dy = pts[i].y - py;
            const segLen = Math.hypot(dx, dy);
            if (segLen < 0.01) continue;
            const ux = dx / segLen;
            const uy = dy / segLen;
            let dist = carry;
            while (dist <= segLen) {
              if (ghost && (symIdx % 2 === 1)) {
                pushDash(px + ux * dist, py + uy * dist, ux, uy, colTildes);
              } else {
                pushTilde(px + ux * dist, py + uy * dist, ux, uy, colTildes);
              }
              symIdx += 1;
              dist += step;
            }
            carry = dist - segLen;
          }
        }

        this._dotHalo.setAttribute("d", allDotParts.join(""));
        this._dotColorPaths.forEach(function (p) { p.setAttribute("d", ""); });
        dotPartsByColor.forEach((arr, col) => {
          this._getDotPath(col).setAttribute("d", arr.join(""));
        });

        this._halo.setAttribute("d", allTildeParts.join(""));
        this._tildeColorPaths.forEach(function (p) { p.setAttribute("d", ""); });
        tildePartsByKey.forEach((bucket) => {
          this._getTildePath(bucket.col, bucket.op).setAttribute("d", bucket.parts.join(""));
        });
      },
    });

    const CycleBikeLayer = L.Layer.extend({
      initialize: function (cycles, options) {
        this._cycles = cycles || [];
        this._step = (options && options.step) || 24;
        this._dashColorPaths = new Map();
        this._bikeColorPaths = new Map();
      },
      setTracks: function (cycles) {
        this._cycles = cycles || [];
        this._reset();
      },
      onAdd: function (map) {
        this._map = map;
        const ns = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(ns, "svg");
        svg.setAttribute("class", "leaflet-zoom-hide map-cycle-layer");
        svg.style.position = "absolute";
        svg.style.pointerEvents = "none";

        const dashedGroup = document.createElementNS(ns, "g");
        dashedGroup.setAttribute("class", "map-cycle-dashed");
        dashedGroup.style.transition = "opacity 180ms ease";

        const dashHalo = document.createElementNS(ns, "path");
        dashHalo.setAttribute("fill", "none");
        dashHalo.setAttribute("stroke", "#ffffff");
        dashHalo.setAttribute("stroke-width", "4.6");
        dashHalo.setAttribute("stroke-opacity", "0.86");
        dashHalo.setAttribute("stroke-linecap", "round");
        dashHalo.setAttribute("stroke-dasharray", "6 4");

        const dashColorGroup = document.createElementNS(ns, "g");
        dashedGroup.appendChild(dashHalo);
        dashedGroup.appendChild(dashColorGroup);

        const bikeGroup = document.createElementNS(ns, "g");
        bikeGroup.setAttribute("class", "map-cycle-bikes");
        bikeGroup.style.transition = "opacity 180ms ease";

        const halo = document.createElementNS(ns, "path");
        halo.setAttribute("fill", "none");
        halo.setAttribute("stroke", "#ffffff");
        halo.setAttribute("stroke-width", "3.2");
        halo.setAttribute("stroke-opacity", "0.9");
        halo.setAttribute("stroke-linecap", "round");
        halo.setAttribute("stroke-linejoin", "round");

        const bikeColorGroup = document.createElementNS(ns, "g");
        bikeGroup.appendChild(halo);
        bikeGroup.appendChild(bikeColorGroup);

        svg.appendChild(dashedGroup);
        svg.appendChild(bikeGroup);
        this._svg = svg;
        this._dashedGroup = dashedGroup;
        this._dashHalo = dashHalo;
        this._dashColorGroup = dashColorGroup;
        this._dashColorPaths = new Map();
        this._bikeGroup = bikeGroup;
        this._halo = halo;
        this._bikeColorGroup = bikeColorGroup;
        this._bikeColorPaths = new Map();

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
      _getDashPath: function (color, opacity) {
        const key = `${color}|${opacity}`;
        let p = this._dashColorPaths.get(key);
        if (!p) {
          p = document.createElementNS("http://www.w3.org/2000/svg", "path");
          p.setAttribute("fill", "none");
          p.setAttribute("stroke", color);
          p.setAttribute("stroke-width", "2.8");
          p.setAttribute("stroke-opacity", String(opacity));
          p.setAttribute("stroke-linecap", "round");
          p.setAttribute("stroke-dasharray", "6 4");
          this._dashColorGroup.appendChild(p);
          this._dashColorPaths.set(key, p);
        }
        return p;
      },
      _getBikePath: function (color, opacity) {
        const key = `${color}|${opacity}`;
        let p = this._bikeColorPaths.get(key);
        if (!p) {
          p = document.createElementNS("http://www.w3.org/2000/svg", "path");
          p.setAttribute("fill", "none");
          p.setAttribute("stroke", color);
          p.setAttribute("stroke-width", "1.55");
          p.setAttribute("stroke-opacity", String(opacity));
          p.setAttribute("stroke-linecap", "round");
          p.setAttribute("stroke-linejoin", "round");
          this._bikeColorGroup.appendChild(p);
          this._bikeColorPaths.set(key, p);
        }
        return p;
      },
      _reset: function () {
        if (!this._map || !this._svg) return;
        const map = this._map;
        const blend = computeChevronBlend(map);
        const pad = 48;
        const size = map.getSize();
        const topLeft = map.containerPointToLayerPoint([-pad, -pad]);
        const w = size.x + pad * 2;
        const h = size.y + pad * 2;

        L.DomUtil.setPosition(this._svg, topLeft);
        this._svg.setAttribute("width", String(w));
        this._svg.setAttribute("height", String(h));
        this._svg.setAttribute("viewBox", `0 0 ${w} ${h}`);

        this._bikeGroup.style.opacity = blend <= 0.01 ? "0" : String(blend);
        this._dashedGroup.style.opacity = blend >= 0.99 ? "0" : String(1 - blend);

        const viewBounds = map.getBounds().pad(0.15);
        const step = this._step;
        const wantBikes = blend > 0.01;
        const wantDash = blend < 0.99;
        const allBikeParts = [];
        const allDashParts = [];
        const bikePartsByKey = new Map();
        const dashPartsByKey = new Map();

        // Draw an upright bicycle silhouette aligned along the track tangent (ux, uy)
        function pushBike(cx, cy, ux, uy, colorBucket) {
          if (cx < -20 || cx > w + 20 || cy < -20 || cy > h + 20) return;
          // Keep the bicycle upright (never upside-down)
          let tx = ux;
          let ty = uy;
          if (tx < 0) {
            tx = -tx;
            ty = -ty;
          }
          // Screen-up perpendicular (pointing towards negative y when tx > 0)
          const nx = ty;
          const ny = -tx;
          function pt(lx, ly) {
            const px = cx + tx * lx + nx * ly;
            const py = cy + ty * lx + ny * ly;
            return `${px.toFixed(1)},${py.toFixed(1)}`;
          }
          function wheel(lx, ly, r) {
            const x1 = cx + tx * (lx - r) + nx * ly;
            const y1 = cy + ty * (lx - r) + ny * ly;
            const x2 = cx + tx * (lx + r) + nx * ly;
            const y2 = cy + ty * (lx + r) + ny * ly;
            return (
              `M${x1.toFixed(1)},${y1.toFixed(1)}` +
              `A${r},${r} 0 1,0 ${x2.toFixed(1)},${y2.toFixed(1)}` +
              `A${r},${r} 0 1,0 ${x1.toFixed(1)},${y1.toFixed(1)}`
            );
          }
          // Local coordinates: +lx forward along track, +ly upward
          const r = 2.4;
          const cmd =
            wheel(-4.2, -1.6, r) +
            wheel(4.2, -1.6, r) +
            // Rear stay -> bottom bracket -> down tube -> head tube -> top tube -> seat tube
            `M${pt(-4.2, -1.6)}L${pt(-0.4, -1.6)}L${pt(2.6, 1.8)}L${pt(-1.8, 1.8)}L${pt(-4.2, -1.6)}` +
            `M${pt(-0.4, -1.6)}L${pt(-1.8, 1.8)}` +
            // Front fork + handlebars
            `M${pt(4.2, -1.6)}L${pt(2.4, 2.7)}L${pt(3.7, 2.9)}` +
            // Seat post + saddle
            `M${pt(-1.8, 1.8)}L${pt(-2.1, 2.8)}M${pt(-2.9, 2.8)}L${pt(-1.2, 2.8)}`;
          allBikeParts.push(cmd);
          colorBucket.push(cmd);
        }

        function pushBikeDash(cx, cy, ux, uy, colorBucket) {
          if (cx < -20 || cx > w + 20 || cy < -20 || cy > h + 20) return;
          const dh = 5.5;
          const cmd = `M${(cx - ux * dh).toFixed(1)},${(cy - uy * dh).toFixed(1)}L${(cx + ux * dh).toFixed(1)},${(cy + uy * dh).toFixed(1)}`;
          allBikeParts.push(cmd);
          colorBucket.push(cmd);
        }

        const bikePlacements = [];
        for (let ci = 0; ci < this._cycles.length; ci++) {
          const cyc = this._cycles[ci];
          const line = cyc.latLngs;
          if (!line || line.length < 2) continue;
          if (cyc.bounds && !viewBounds.intersects(cyc.bounds)) continue;
          const col = cyc.color || DEFAULT_TRACK_COLOR;
          const op = cyc.opacity != null ? cyc.opacity : 0.95;
          const ghost = Boolean(cyc.ghost);
          const dashStyleKey = `${col}|${op}`;
          const bikeOp = ghost ? Math.min(op, 0.72) : op;
          const bikeStyleKey = `${col}|${bikeOp}`;

          const pts = line.map(function (ll) {
            const lp = map.latLngToLayerPoint(ll);
            return { x: lp.x - topLeft.x, y: lp.y - topLeft.y };
          });
          let totalLen = 0;
          for (let i = 1; i < pts.length; i++) {
            totalLen += Math.hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y);
          }
          if (totalLen < 2.5) continue;

          if (wantDash) {
            let segPath = `M${pts[0].x.toFixed(1)},${pts[0].y.toFixed(1)}`;
            for (let i = 1; i < pts.length; i++) {
              segPath += `L${pts[i].x.toFixed(1)},${pts[i].y.toFixed(1)}`;
            }
            allDashParts.push(segPath);
            if (!dashPartsByKey.has(dashStyleKey)) dashPartsByKey.set(dashStyleKey, { col, op, parts: [] });
            dashPartsByKey.get(dashStyleKey).parts.push(segPath);
          }

          if (!wantBikes) continue;

          if (totalLen < step) {
            const p0 = pts[0];
            const p1 = pts[pts.length - 1];
            const dx = p1.x - p0.x;
            const dy = p1.y - p0.y;
            const len = Math.hypot(dx, dy) || 1;
            bikePlacements.push({
              x: (p0.x + p1.x) * 0.5,
              y: (p0.y + p1.y) * 0.5,
              ux: dx / len,
              uy: dy / len,
              col,
              op: bikeOp,
              styleKey: bikeStyleKey,
              isDash: false,
              trackIdx: ci,
              cumPx: totalLen * 0.5,
            });
            continue;
          }

          let carry = step * 0.5;
          let cumPx = 0;
          let symIdx = 0;
          for (let i = 1; i < pts.length; i++) {
            const px = pts[i - 1].x;
            const py = pts[i - 1].y;
            const dx = pts[i].x - px;
            const dy = pts[i].y - py;
            const segLen = Math.hypot(dx, dy);
            if (segLen < 0.01) continue;
            const ux = dx / segLen;
            const uy = dy / segLen;
            let dist = carry;
            while (dist <= segLen) {
              bikePlacements.push({
                x: px + ux * dist,
                y: py + uy * dist,
                ux,
                uy,
                col,
                op: bikeOp,
                styleKey: bikeStyleKey,
                isDash: ghost && (symIdx % 2 === 1),
                trackIdx: ci,
                cumPx: cumPx + dist,
              });
              symIdx += 1;
              dist += step;
            }
            cumPx += segLen;
            carry = dist - segLen;
          }
        }

        if (wantBikes && bikePlacements.length) {
          const bikeOffsets = computeOppositeOverlapOffsets(bikePlacements, 18, 40, 5.5 * blend);
          for (let i = 0; i < bikePlacements.length; i++) {
            const bp = bikePlacements[i];
            const off = bikeOffsets[i];
            if (!bikePartsByKey.has(bp.styleKey)) bikePartsByKey.set(bp.styleKey, { col: bp.col, op: bp.op, parts: [] });
            if (bp.isDash) {
              pushBikeDash(bp.x + bp.uy * off, bp.y - bp.ux * off, bp.ux, bp.uy, bikePartsByKey.get(bp.styleKey).parts);
            } else {
              pushBike(bp.x + bp.uy * off, bp.y - bp.ux * off, bp.ux, bp.uy, bikePartsByKey.get(bp.styleKey).parts);
            }
          }
        }

        this._dashHalo.setAttribute("d", allDashParts.join(""));
        this._dashColorPaths.forEach(function (p) { p.setAttribute("d", ""); });
        dashPartsByKey.forEach((bucket) => {
          this._getDashPath(bucket.col, bucket.op).setAttribute("d", bucket.parts.join(""));
        });

        this._halo.setAttribute("d", allBikeParts.join(""));
        this._bikeColorPaths.forEach(function (p) { p.setAttribute("d", ""); });
        bikePartsByKey.forEach((bucket) => {
          this._getBikePath(bucket.col, bucket.op).setAttribute("d", bucket.parts.join(""));
        });
      },
    });

    const expandIconSvg =
      '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">' +
      '<path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" ' +
      'd="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>' +
      "</svg>";
    const collapseIconSvg =
      '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">' +
      '<path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" ' +
      'd="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/>' +
      "</svg>";

    function addFullscreenControl(map, el) {
      const FullscreenControl = L.Control.extend({
        options: { position: "topleft" },
        onAdd: function () {
          const container = L.DomUtil.create("div", "leaflet-bar leaflet-control walk-map-fs-control");
          const btn = L.DomUtil.create("a", "walk-map-fs-btn", container);
          btn.href = "#";
          btn.setAttribute("role", "button");
          btn.setAttribute("aria-label", "Expand map to full window");
          btn.setAttribute("aria-pressed", "false");
          btn.title = "Expand map";
          btn.innerHTML = expandIconSvg;

          let isExpanded = false;
          let placeholder = null;

          const setExpanded = function (next) {
            if (next === isExpanded) return;
            isExpanded = next;
            if (isExpanded) {
              placeholder = document.createElement("div");
              placeholder.className = "walk-map-placeholder";
              placeholder.style.height = el.offsetHeight + "px";
              el.parentNode.insertBefore(placeholder, el);
              el.classList.add("walk-map-fullscreen");
              document.documentElement.classList.add("has-fullscreen-map");
              btn.innerHTML = collapseIconSvg;
              btn.title = "Exit full screen (Esc)";
              btn.setAttribute("aria-label", "Exit full-window map");
              btn.setAttribute("aria-pressed", "true");
              document.addEventListener("keydown", onKeyDown);
            } else {
              el.classList.remove("walk-map-fullscreen");
              document.documentElement.classList.remove("has-fullscreen-map");
              if (placeholder && placeholder.parentNode) {
                placeholder.parentNode.removeChild(placeholder);
              }
              placeholder = null;
              btn.innerHTML = expandIconSvg;
              btn.title = "Expand map";
              btn.setAttribute("aria-label", "Expand map to full window");
              btn.setAttribute("aria-pressed", "false");
              document.removeEventListener("keydown", onKeyDown);
            }
            map.invalidateSize({ animate: false });
            requestAnimationFrame(function () {
              map.invalidateSize({ animate: false });
              map.fire("viewreset");
            });
          };

          const onKeyDown = function (e) {
            if (e.key === "Escape") setExpanded(false);
          };

          L.DomEvent.disableClickPropagation(container);
          L.DomEvent.on(btn, "click", function (e) {
            L.DomEvent.preventDefault(e);
            setExpanded(!isExpanded);
          });

          return container;
        },
      });
      new FullscreenControl().addTo(map);
    }

    document.querySelectorAll(".walk-map[data-geojson]").forEach(function (el) {
      const { defaultLayer, layers } = initBaseLayers();
      const map = L.map(el, { layers: [defaultLayer] }).setView([54.5, -2.5], 6);
      L.control.layers(layers).addTo(map);
      addFullscreenControl(map, el);
      const root = el.dataset.root || "";

      const loadingEl = document.createElement("div");
      loadingEl.className = "map-loading-indicator";
      loadingEl.setAttribute("role", "status");
      loadingEl.setAttribute("aria-live", "polite");
      const spinEl = document.createElement("span");
      spinEl.className = "map-loading-spinner";
      spinEl.setAttribute("aria-hidden", "true");
      const textEl = document.createElement("span");
      textEl.textContent = "Loading routes\u2026";
      loadingEl.appendChild(spinEl);
      loadingEl.appendChild(textEl);
      el.appendChild(loadingEl);

      fetch(el.dataset.geojson)
        .then((r) => (r.ok ? r.json() : null))
        .then((gj) => {
          if (!gj) return;
          const allBounds = L.latLngBounds([]);

          const featureStyle = function (feature) {
            const fp = feature && feature.properties;
            if (fp && (fp.kind === "ferry" || fp.pattern === "cycle")) {
              return { color: fp.color || FERRY_COLOR, weight: 14, opacity: 0 };
            }
            const col = fp && fp.color ? fp.color : DEFAULT_TRACK_COLOR;
            if (fp && fp.pattern === "dashed") {
              return {
                color: col,
                weight: fp.weight || 3,
                opacity: fp.opacity != null ? fp.opacity : 0.65,
                dashArray: fp.dash_array || "6, 6",
              };
            }
            if (fp && fp.pattern === "solid") {
              return {
                color: col,
                weight: fp.weight || 3.5,
                opacity: fp.opacity != null ? fp.opacity : 0.9,
              };
            }
            return { color: col, weight: (fp && fp.weight) || 3, opacity: (fp && fp.opacity != null) ? fp.opacity : 0.88 };
          };
          const formatFerryPopup = function (p) {
            const label = p.title || p.name || "Ferry crossing";
            const href = resolveRootUrl(root, p.url);
            const routePart = p.from && p.to ? `<br><span style="color:#666;">${escapeHtml(p.from)} → ${escapeHtml(p.to)}</span>` : "";
            const datePart = p.date ? ` <span style="color:#666;">(${escapeHtml(p.date)})</span>` : "";
            return `<strong>~ ${href ? `<a href="${escapeHtml(href)}">${escapeHtml(label)}</a>` : escapeHtml(label)}</strong>${datePart}${routePart}`;
          };
          const isMultiTrackMap = gj.type === "FeatureCollection" && Array.isArray(gj.features);
          const bindFeaturePopup = function (feature, lyr) {
            if (isMultiTrackMap) return; // Handled by unified multi-track hover & click controller
            const p = feature.properties || {};
            if (p.kind === "ferry") {
              lyr.bindPopup(formatFerryPopup(p));
              lyr.bindTooltip(`~ ${escapeHtml(p.title || "Ferry crossing")}`, { sticky: true });
              return;
            }
            if (p.title) {
              const href = resolveRootUrl(root, p.url);
              const datePart = p.date ? ` <span style="color:#666;">(${escapeHtml(p.date)})</span>` : "";
              const subPart = p.subtitle ? `<br><span style="color:#666;">${escapeHtml(p.subtitle)}</span>` : "";
              lyr.bindPopup(
                (href ? `<a href="${escapeHtml(href)}">${escapeHtml(p.title)}</a>` : escapeHtml(p.title)) + datePart + subPart
              );
            }
          };

          let trackLines = [];
          let routeLayer = null;
          let chevronLayer = null;
          let ferryLayer = null;
          let cycleLayer = null;
          let gapConnectorLayer = null;
          if (gj.geometry || (gj.type === "FeatureCollection" && gj.features && gj.features.length)) {
            routeLayer = L.geoJSON(gj, {
              style: featureStyle,
              onEachFeature: bindFeaturePopup,
            }).addTo(map);
            const trackItems = extractGeoJsonLines(gj);
            trackLines = trackItems.map(function (t) { return t.latLngs; });
            if (trackItems.length) {
              chevronLayer = new ChevronTrackLayer(trackItems, { step: 9, baseLayer: routeLayer }).addTo(map);
            }
            if (routeLayer.getBounds().isValid()) {
              allBounds.extend(routeLayer.getBounds());
            }
          }

          const ferryItems = extractGeoJsonFerries(gj);
          const cycleItems = extractGeoJsonCycles(gj);

          // Per-leg map highlight overlay (synced with elevation chart & interactive track legend)
          const legHighlightGroup = gj.type === "Feature" ? L.featureGroup().addTo(map) : null;
          const legCoordsByStyle = new Map();
          let activeMapHighlightStyle = null;
          let elevCtrl = null;
          let legendEl = null;

          function registerLegCoords(styleKey, colour, latLngs) {
            if (!styleKey || !latLngs || latLngs.length < 2) return;
            let entry = legCoordsByStyle.get(styleKey);
            if (!entry) {
              entry = { colour: colour || DEFAULT_TRACK_COLOR, lines: [] };
              legCoordsByStyle.set(styleKey, entry);
            }
            entry.lines.push(latLngs);
          }

          function highlightMapLeg(styleKey) {
            if (!legHighlightGroup) return;
            const next = styleKey || null;
            if (next === activeMapHighlightStyle) return;
            activeMapHighlightStyle = next;
            legHighlightGroup.clearLayers();
            if (!next) return;
            const entry = legCoordsByStyle.get(next);
            if (!entry || !entry.lines.length) return;
            entry.lines.forEach(function (latLngs) {
              L.polyline(latLngs, {
                color: "#ffffff",
                weight: 8,
                opacity: 0.72,
                interactive: false,
                lineCap: "round",
                lineJoin: "round",
              }).addTo(legHighlightGroup);
              L.polyline(latLngs, {
                color: entry.colour,
                weight: 4.5,
                opacity: 0.96,
                interactive: false,
                lineCap: "round",
                lineJoin: "round",
              }).addTo(legHighlightGroup);
            });
          }

          if (gj.type === "Feature" && gj.properties && trackLines.length) {
            const defElevStyle = Array.isArray(gj.properties.elevation_segment_styles)
              ? gj.properties.elevation_segment_styles.find(function (s) { return s && s.is_default; })
              : null;
            const defStyleKey = (defElevStyle && defElevStyle.style) || "walk";
            const defCol = (defElevStyle && (defElevStyle.colour || defElevStyle.color)) || gj.properties.colour || gj.properties.color || DEFAULT_TRACK_COLOR;
            trackLines.forEach(function (latLngs) {
              registerLegCoords(defStyleKey, defCol, latLngs);
            });
          }

          // Render per-post styled_tracks (e.g. approach, return, cycle, ferry, alt, reconstructed)
          if (gj.type === "Feature" && gj.properties && Array.isArray(gj.properties.styled_tracks)) {
            const styledChevronItems = [];
            const styledChevronBaseGroup = L.featureGroup();
            gj.properties.styled_tracks.forEach(function (st) {
              if (!st || !Array.isArray(st.coords) || !st.coords.length) return;
              const col = st.colour || st.color || gj.properties.colour || gj.properties.color || DEFAULT_TRACK_COLOR;
              const pat = st.pattern || "chevrons";
              const label = st.label || st.style || "Track";
              const ghost = Boolean(st.ghost);
              st.coords.forEach(function (part) {
                if (!Array.isArray(part) || part.length < 2) return;
                const latLngs = part.map(function (c) { return L.latLng(c[1], c[0]); });
                const b = L.latLngBounds(latLngs);
                if (b.isValid()) allBounds.extend(b);
                trackLines.push(latLngs);
                registerLegCoords(st.style || "custom", col, latLngs);
                if (pat === "cycle") {
                  const hit = L.polyline(latLngs, { color: col, weight: 14, opacity: 0 }).addTo(map);
                  hit.bindTooltip(escapeHtml(label), { sticky: true });
                } else if (pat === "ferry") {
                  ferryItems.push({ latLngs, color: col, ghost, bounds: b, meta: { name: label } });
                  const hit = L.polyline(latLngs, { color: col, weight: 14, opacity: 0 }).addTo(map);
                  hit.bindTooltip(`~ ${escapeHtml(label)}`, { sticky: true });
                } else if (pat === "chevrons") {
                  const basePl = L.polyline(latLngs, {
                    color: col,
                    weight: 3.0,
                    opacity: 0.88,
                  }).addTo(styledChevronBaseGroup);
                  basePl.bindTooltip(escapeHtml(label), { sticky: true });
                  styledChevronItems.push({ latLngs, color: col, ghost, bounds: b });
                } else {
                  const plOpts = {
                    color: col,
                    weight: st.weight || 3,
                    opacity: st.opacity != null ? st.opacity : 0.65,
                    className: `map-styled-track map-styled-track--${String(st.style || "custom").replace(/[^a-z0-9_-]/gi, "")}`,
                  };
                  if (pat === "dashed") plOpts.dashArray = st.dash_array || "6, 6";
                  const pl = L.polyline(latLngs, plOpts).addTo(map);
                  pl.bindTooltip(escapeHtml(label), { sticky: true });
                }
              });
            });
            if (styledChevronItems.length) {
              styledChevronBaseGroup.addTo(map);
              new ChevronTrackLayer(styledChevronItems, { step: 9, baseLayer: styledChevronBaseGroup }).addTo(map);
            }
          }

          if (ferryItems.length) {
            ferryLayer = new FerryTildeLayer(ferryItems, { step: 10 }).addTo(map);
            if (gj.type === "Feature") {
              // Individual post map: add invisible hit-target polylines for tooltips/popups and bounds
              ferryItems.forEach(function (fr) {
                const hit = L.polyline(fr.latLngs, { color: FERRY_COLOR, weight: 14, opacity: 0 }).addTo(map);
                hit.bindPopup(formatFerryPopup(fr.meta || {}));
                hit.bindTooltip(`~ ${escapeHtml((fr.meta && fr.meta.name) || "Ferry crossing")}`, { sticky: true });
                if (fr.bounds && fr.bounds.isValid()) allBounds.extend(fr.bounds);
              });
            }
          }

          if (cycleItems.length) {
            cycleLayer = new CycleBikeLayer(cycleItems, { step: 24 }).addTo(map);
          }

          function syncLegendActive(filterKey) {
            if (!legendEl) return;
            const defStyle = Array.isArray(gj.properties && gj.properties.elevation_segment_styles)
              ? gj.properties.elevation_segment_styles.find(function (s) { return s && s.is_default; })
              : null;
            const defKey = defStyle ? defStyle.style : "walk";
            legendEl.querySelectorAll(".map-legend-item[data-leg-style]").forEach(function (btn) {
              const stKey = btn.dataset.legStyle;
              const active = Boolean(
                filterKey &&
                filterKey !== "all" &&
                (filterKey === stKey || (filterKey === "default" && stKey === defKey))
              );
              btn.classList.toggle("is-active", active);
              btn.setAttribute("aria-pressed", active ? "true" : "false");
            });
          }

          // Render a compact interactive legend strip beneath the map when a post uses styled tracks
          if (gj.type === "Feature" && gj.properties && Array.isArray(gj.properties.track_legend) && gj.properties.track_legend.length) {
            legendEl = document.createElement("div");
            legendEl.className = "map-track-legend";
            legendEl.setAttribute("aria-label", "Map track styles");
            legendEl.innerHTML = gj.properties.track_legend.map(function (item) {
              const col = escapeHtml(item.colour || item.color || DEFAULT_TRACK_COLOR);
              const pat = item.pattern || "chevrons";
              const isGhost = Boolean(item.ghost);
              const stKey = escapeHtml(item.style || "walk");
              let swatch;
              if (pat === "cycle") {
                const opAttr = isGhost ? ' opacity="0.78"' : "";
                const dashSvg = isGhost ? `<line x1="19" y1="7" x2="25" y2="7" stroke="${col}" stroke-width="2" stroke-linecap="round"/>` : "";
                const vb = isGhost ? "0 0 26 14" : "0 0 20 14";
                swatch = `<svg class="map-legend-icon" viewBox="${vb}" aria-hidden="true"${opAttr}><circle cx="4.5" cy="9.5" r="3" fill="none" stroke="${col}" stroke-width="1.6"/><circle cx="15.5" cy="9.5" r="3" fill="none" stroke="${col}" stroke-width="1.6"/><path d="M4.5 9.5 L9.5 9.5 L13.2 4.5 L7.2 4.5 Z M15.5 9.5 L12.8 3.2 L14.8 3.2 M7.2 4.5 L6.8 3.2 M5.6 3.2 L8.2 3.2" fill="none" stroke="${col}" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>${dashSvg}</svg>`;
              } else if (pat === "ferry") {
                const opAttr = isGhost ? ' opacity="0.78"' : "";
                swatch = isGhost
                  ? `<svg class="map-legend-icon" viewBox="0 0 24 14" aria-hidden="true"${opAttr}><path d="M1.5 7 C3.5 3.5, 5.5 3.5, 7 7 C8.5 10.5, 10.5 10.5, 12.5 7" fill="none" stroke="${col}" stroke-width="1.9" stroke-linecap="round"/><line x1="15.5" y1="7" x2="22.5" y2="7" stroke="${col}" stroke-width="2" stroke-linecap="round"/></svg>`
                  : `<svg class="map-legend-icon" viewBox="0 0 20 14" aria-hidden="true"><path d="M2 7 C5 3, 8 3, 10 7 C12 11, 15 11, 18 7" fill="none" stroke="${col}" stroke-width="2" stroke-linecap="round"/></svg>`;
              } else if (pat === "dashed") {
                swatch = `<span class="map-legend-line map-legend-line--dashed" style="border-top-color:${col};"></span>`;
              } else if (isGhost) {
                swatch = `<svg class="map-legend-icon" viewBox="0 0 22 14" aria-hidden="true" opacity="0.78"><path d="M2 4 L6 7 L2 10 M9.5 7 L14.5 7 M17 4 L21 7 L17 10" fill="none" stroke="${col}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
              } else {
                swatch = `<span class="map-legend-line" style="background:${col};"></span>`;
              }
              return `<button type="button" class="map-legend-item" data-leg-style="${stKey}" aria-pressed="false" title="Highlight or filter ${escapeHtml(item.label || item.style)}">${swatch}<span>${escapeHtml(item.label || item.style)}</span></button>`;
            }).join("");
            legendEl.querySelectorAll(".map-legend-item[data-leg-style]").forEach(function (btn) {
              const stKey = btn.dataset.legStyle;
              const onEnter = function () {
                highlightMapLeg(stKey);
                if (elevCtrl) elevCtrl.setHighlight(stKey);
              };
              const onLeave = function () {
                highlightMapLeg(null);
                if (elevCtrl) elevCtrl.setHighlight(null);
              };
              btn.addEventListener("mouseenter", onEnter);
              btn.addEventListener("mouseleave", onLeave);
              btn.addEventListener("focus", onEnter);
              btn.addEventListener("blur", onLeave);
              btn.addEventListener("click", function () {
                if (elevCtrl) elevCtrl.setLegFilter(stKey);
              });
            });
            if (el.parentNode) {
              el.parentNode.insertBefore(legendEl, el.nextSibling);
            }
          }

          gapConnectorLayer = buildGapConnectorLayer(gj, ferryItems);
          if (gapConnectorLayer) {
            gapConnectorLayer.addTo(map);
          }

          // Multi-track hover highlight & multi-track popup controller (e.g. /map/ and trail/category maps)
          let setHoverFeatures = null;
          if (isMultiTrackMap) {
            const hoverHighlightGroup = L.featureGroup().addTo(map);
            const hoverPopup = L.popup({
              closeButton: true,
              autoPan: false,
              offset: [0, -6],
              className: "map-track-hover-popup",
              maxWidth: 300,
            });
            let hoverItems = [];
            let activeHits = [];
            let activeKeySig = "";
            let hoverRaf = null;
            let lastMoveEv = null;

            const buildHoverItems = function (fc) {
              const out = [];
              ((fc && fc.features) || []).forEach(function (f, idx) {
                if (!f || !f.geometry) return;
                const p = f.properties || {};
                const g = f.geometry;
                const segs = [];
                if (g.type === "LineString" && Array.isArray(g.coordinates) && g.coordinates.length >= 2) {
                  segs.push(g.coordinates.map(function (c) { return L.latLng(c[1], c[0]); }));
                } else if (g.type === "MultiLineString" && Array.isArray(g.coordinates)) {
                  g.coordinates.forEach(function (part) {
                    if (Array.isArray(part) && part.length >= 2) {
                      segs.push(part.map(function (c) { return L.latLng(c[1], c[0]); }));
                    }
                  });
                }
                if (!segs.length) return;
                const bounds = L.latLngBounds([]);
                segs.forEach(function (s) { bounds.extend(L.latLngBounds(s)); });
                const isFerry = p.kind === "ferry";
                const color = p.color || DEFAULT_TRACK_COLOR;
                const key = (isFerry ? "ferry:" : "walk:") + (p.url || p.title || String(idx));
                out.push({ key, props: p, isFerry, color, segs, bounds });
              });
              return out;
            };

            const pointToSegDistSq = function (px, py, ax, ay, bx, by) {
              const dx = bx - ax;
              const dy = by - ay;
              const lenSq = dx * dx + dy * dy;
              let t = lenSq > 0 ? ((px - ax) * dx + (py - ay) * dy) / lenSq : 0;
              if (t < 0) t = 0;
              else if (t > 1) t = 1;
              const nx = ax + t * dx;
              const ny = ay + t * dy;
              const ex = px - nx;
              const ey = py - ny;
              return ex * ex + ey * ey;
            };

            const findTracksAtPoint = function (latlng, containerPt) {
              const HIT_PX = 10;
              const HIT_SQ = HIT_PX * HIT_PX;
              const pNW = map.containerPointToLatLng([containerPt.x - HIT_PX - 4, containerPt.y - HIT_PX - 4]);
              const pSE = map.containerPointToLatLng([containerPt.x + HIT_PX + 4, containerPt.y + HIT_PX + 4]);
              const cursorBounds = L.latLngBounds(pNW, pSE);

              const found = [];
              const seenKeys = new Set();
              for (let i = 0; i < hoverItems.length; i++) {
                const it = hoverItems[i];
                if (!it.bounds.intersects(cursorBounds)) continue;
                let bestSq = Infinity;
                for (let s = 0; s < it.segs.length; s++) {
                  const seg = it.segs[s];
                  let prev = map.latLngToContainerPoint(seg[0]);
                  for (let k = 1; k < seg.length; k++) {
                    const cur = map.latLngToContainerPoint(seg[k]);
                    const dSq = pointToSegDistSq(containerPt.x, containerPt.y, prev.x, prev.y, cur.x, cur.y);
                    if (dSq < bestSq) bestSq = dSq;
                    prev = cur;
                    if (bestSq <= 4) break;
                  }
                  if (bestSq <= 4) break;
                }
                if (bestSq <= HIT_SQ && !seenKeys.has(it.key)) {
                  seenKeys.add(it.key);
                  found.push({ item: it, distSq: bestSq });
                }
              }
              found.sort(function (a, b) {
                if (Math.abs(a.distSq - b.distSq) > 9) return a.distSq - b.distSq;
                const da = String((a.item.props && a.item.props.date) || "");
                const db = String((b.item.props && b.item.props.date) || "");
                return db.localeCompare(da);
              });
              return found.map(function (f) { return f.item; });
            };

            const renderHighlight = function (items) {
              hoverHighlightGroup.clearLayers();
              items.forEach(function (it) {
                const dash = it.isFerry ? "1 8" : null;
                L.polyline(it.segs, {
                  color: "#ffffff",
                  weight: 9,
                  opacity: 0.92,
                  lineCap: "round",
                  lineJoin: "round",
                  dashArray: dash,
                  interactive: false,
                }).addTo(hoverHighlightGroup);
                L.polyline(it.segs, {
                  color: it.color,
                  weight: 5.5,
                  opacity: 1.0,
                  lineCap: "round",
                  lineJoin: "round",
                  dashArray: dash,
                  interactive: false,
                }).addTo(hoverHighlightGroup);
              });
              hoverHighlightGroup.bringToFront();
            };

            const formatHoverPopupHtml = function (hits) {
              const rows = hits.map(function (it) {
                const p = it.props || {};
                const title = p.title || p.name || (it.isFerry ? "Ferry crossing" : "Walk");
                const href = resolveRootUrl(root, p.url);
                const prefix = it.isFerry ? "~ " : "";
                const labelHtml = href
                  ? `<a href="${escapeHtml(href)}">${prefix}${escapeHtml(title)}</a>`
                  : `<span>${prefix}${escapeHtml(title)}</span>`;
                const subtitleHtml = p.subtitle
                  ? `<span class="map-hover-subtitle">${escapeHtml(p.subtitle)}</span>`
                  : "";
                const metaParts = [];
                if (p.stage) metaParts.push(`Stage ${escapeHtml(String(p.stage))}`);
                if (p.date) metaParts.push(escapeHtml(p.date));
                const metaHtml = metaParts.length
                  ? `<span class="map-hover-meta">${metaParts.join(" · ")}</span>`
                  : "";
                return (
                  `<li class="map-hover-item" data-hover-key="${escapeHtml(it.key)}">` +
                  `<span class="map-hover-swatch" style="background:${escapeHtml(it.color)};"></span>` +
                  `<span class="map-hover-text">${labelHtml}${subtitleHtml}${metaHtml}</span>` +
                  `</li>`
                );
              });
              const header =
                hits.length > 1
                  ? `<div class="map-hover-header">${hits.length} tracks at this point</div>`
                  : "";
              return `${header}<ul class="map-hover-list">${rows.join("")}</ul>`;
            };

            const clearHoverHighlight = function () {
              activeHits = [];
              activeKeySig = "";
              hoverHighlightGroup.clearLayers();
              el.style.cursor = "";
            };

            const clearAll = function () {
              pinnedHits = [];
              clearHoverHighlight();
              if (map.hasLayer(hoverPopup)) map.closePopup(hoverPopup);
            };

            const wirePopupHover = function () {
              const popEl = hoverPopup.getElement();
              if (!popEl || popEl.dataset.hoverWired) return;
              popEl.dataset.hoverWired = "1";
              popEl.addEventListener("mouseover", function (ev) {
                const li = ev.target.closest(".map-hover-item[data-hover-key]");
                if (!li || pinnedHits.length <= 1) return;
                const k = li.getAttribute("data-hover-key");
                const match = pinnedHits.find(function (it) { return it.key === k; });
                if (match) renderHighlight([match]);
              });
              popEl.addEventListener("mouseout", function (ev) {
                const li = ev.target.closest(".map-hover-item[data-hover-key]");
                if (!li || pinnedHits.length <= 1) return;
                if (!li.contains(ev.relatedTarget)) {
                  renderHighlight(pinnedHits);
                }
              });
            };

            let pinnedHits = [];

            const processHover = function (ev) {
              if (pinnedHits.length) return; // Keep clicked track(s) highlighted while popup is open
              const hits = findTracksAtPoint(ev.latlng, ev.containerPoint);
              if (hits.length) {
                const sig = hits.map(function (it) { return it.key; }).join("|");
                if (sig !== activeKeySig) {
                  activeHits = hits;
                  activeKeySig = sig;
                  renderHighlight(hits);
                }
                el.style.cursor = "pointer";
              } else if (activeHits.length || el.style.cursor) {
                clearHoverHighlight();
              }
            };

            map.on("mousemove", function (ev) {
              lastMoveEv = ev;
              if (hoverRaf) return;
              hoverRaf = window.requestAnimationFrame(function () {
                hoverRaf = null;
                if (lastMoveEv) processHover(lastMoveEv);
              });
            });
            map.on("click", function (ev) {
              const hits = findTracksAtPoint(ev.latlng, ev.containerPoint);
              if (hits.length) {
                pinnedHits = hits;
                activeHits = hits;
                activeKeySig = hits.map(function (it) { return it.key; }).join("|");
                renderHighlight(hits);
                hoverPopup.setContent(formatHoverPopupHtml(hits)).setLatLng(ev.latlng).openOn(map);
                wirePopupHover();
              } else {
                clearAll();
              }
            });
            map.on("mouseout", function () {
              if (!pinnedHits.length) clearHoverHighlight();
            });
            map.on("popupclose", function (ev) {
              if (ev.popup === hoverPopup) {
                pinnedHits = [];
                clearHoverHighlight();
              }
            });

            setHoverFeatures = function (fc) {
              clearAll();
              hoverItems = buildHoverItems(fc);
            };
            setHoverFeatures(gj);
          }

          // Optional year filter pills (e.g. on /map/)
          if ((el.dataset.yearFilterId || el.dataset.catFilterId) && gj.type === "FeatureCollection" && Array.isArray(gj.features) && gj.features.length) {
            const yearFilterEl = el.dataset.yearFilterId ? document.getElementById(el.dataset.yearFilterId) : null;
            const catFilterEl = el.dataset.catFilterId ? document.getElementById(el.dataset.catFilterId) : null;
            const filterSummaryEl = el.dataset.filterSummaryId ? document.getElementById(el.dataset.filterSummaryId) : null;
            const selectedYears = new Set(); // empty => All
            const selectedCats = new Set();  // empty => All

            function featureColorGroups(fp) {
              if (Array.isArray(fp.color_groups) && fp.color_groups.length) {
                return fp.color_groups.map(function (g) {
                  return {
                    label: g && g.label ? String(g.label) : "Other walks",
                    color: g && g.color ? String(g.color) : DEFAULT_TRACK_COLOR,
                    priority: g && typeof g.priority === "number" ? g.priority : 0,
                  };
                });
              }
              return [
                {
                  label: fp.color_label ? String(fp.color_label) : "Other walks",
                  color: fp.color ? String(fp.color) : DEFAULT_TRACK_COLOR,
                  priority: 0,
                },
              ];
            }

            const yearCounts = new Map();
            const catInfo = new Map(); // label -> { color, count }
            let walkFeatureCount = 0;
            gj.features.forEach(function (f) {
              const fp = (f && f.properties) || {};
              if (fp.kind === "ferry") return;
              walkFeatureCount += 1;
              const d = fp.date ? String(fp.date) : "";
              const y = /^\d{4}/.test(d) ? d.slice(0, 4) : "";
              if (y) yearCounts.set(y, (yearCounts.get(y) || 0) + 1);
              const seenLabels = new Set();
              featureColorGroups(fp).forEach(function (g) {
                if (seenLabels.has(g.label)) return;
                seenLabels.add(g.label);
                const prev = catInfo.get(g.label);
                if (prev) prev.count += 1;
                else catInfo.set(g.label, { color: g.color, count: 1 });
              });
            });

            const years = Array.from(yearCounts.keys()).sort((a, b) => b.localeCompare(a));
            const catEntries = Array.from(catInfo.entries()).sort((a, b) => {
              if (a[0] === "Other walks") return 1;
              if (b[0] === "Other walks") return -1;
              return b[1].count - a[1].count || a[0].localeCompare(b[0]);
            });

            function applyMapFilters(syncHash) {
              const allYears = selectedYears.size === 0;
              const allCats = selectedCats.size === 0;
              const filtered = [];
              gj.features.forEach(function (f) {
                const fp = (f && f.properties) || {};
                if (!allYears) {
                  const d = fp.date ? String(fp.date) : "";
                  if (!selectedYears.has(d.slice(0, 4))) return;
                }
                if (!allCats) {
                  const hasGroups = Array.isArray(fp.color_groups) && fp.color_groups.length > 0;
                  if (fp.kind === "ferry" && !fp.color_label && !hasGroups) return;
                  const groups = featureColorGroups(fp);
                  const matched = groups.filter(function (g) {
                    return selectedCats.has(g.label);
                  });
                  if (!matched.length) return;
                  // Favour Coastwalk whenever it is among the selected matching categories;
                  // otherwise use the highest-priority matched category (groups are pre-sorted).
                  const winner =
                    matched.find(function (g) {
                      return g.label.toLowerCase() === "coastwalk";
                    }) || matched[0];
                  if (!fp.style && winner && winner.color && winner.color !== fp.color) {
                    filtered.push(Object.assign({}, f, { properties: Object.assign({}, fp, { color: winner.color }) }));
                    return;
                  }
                }
                filtered.push(f);
              });
              const filteredFc = { type: "FeatureCollection", features: filtered };
              if (routeLayer) map.removeLayer(routeLayer);
              routeLayer = L.geoJSON(filteredFc, {
                style: featureStyle,
                onEachFeature: bindFeaturePopup,
              }).addTo(map);
              if (chevronLayer) {
                chevronLayer.setBaseLayer(routeLayer);
                chevronLayer.setTracks(extractGeoJsonLines(filteredFc));
              }
              const filteredFerries = extractGeoJsonFerries(filteredFc);
              if (ferryLayer) {
                ferryLayer.setTracks(filteredFerries);
              }
              if (cycleLayer) {
                cycleLayer.setTracks(extractGeoJsonCycles(filteredFc));
              }
              if (gapConnectorLayer) {
                map.removeLayer(gapConnectorLayer);
              }
              gapConnectorLayer = buildGapConnectorLayer(filteredFc, filteredFerries);
              if (gapConnectorLayer) {
                gapConnectorLayer.addTo(map);
              }
              if (setHoverFeatures) {
                setHoverFeatures(filteredFc);
              }
              if (routeLayer.getBounds().isValid()) {
                map.fitBounds(routeLayer.getBounds(), { padding: [24, 24], maxZoom: 15 });
              }
              if (yearFilterEl) {
                yearFilterEl.querySelectorAll(".map-filter-pill").forEach(function (btn) {
                  const y = btn.dataset.year;
                  const active = y === "all" ? allYears : selectedYears.has(y);
                  btn.classList.toggle("is-active", active);
                  btn.setAttribute("aria-pressed", active ? "true" : "false");
                });
              }
              if (catFilterEl) {
                catFilterEl.querySelectorAll(".map-filter-pill").forEach(function (btn) {
                  const c = btn.dataset.cat;
                  const active = c === "all" ? allCats : selectedCats.has(c);
                  btn.classList.toggle("is-active", active);
                  btn.setAttribute("aria-pressed", active ? "true" : "false");
                });
              }
              if (filterSummaryEl) {
                const parts = [];
                if (!allCats) parts.push(Array.from(selectedCats).join(", "));
                if (!allYears) {
                  const ys = Array.from(selectedYears).sort((a, b) => b.localeCompare(a));
                  parts.push(ys.length <= 3 ? ys.join(", ") : `${ys.length} years`);
                }
                filterSummaryEl.textContent = parts.length ? ` · ${parts.join(" · ")}` : "";
              }
              if (syncHash) {
                const hashPairs = [];
                if (!allCats) {
                  const catSlugs = Array.from(selectedCats).map(slugifyFilterToken).sort();
                  hashPairs.push(["cats", catSlugs.join(",")]);
                }
                if (!allYears) {
                  const ys = Array.from(selectedYears).sort((a, b) => a.localeCompare(b));
                  hashPairs.push(["years", ys.join(",")]);
                }
                writeFilterHash(hashPairs);
              }
            }

            if (catFilterEl && catEntries.length >= 2) {
              const cpills = [
                `<button type="button" class="map-filter-pill is-active" data-cat="all" aria-pressed="true">` +
                  `All trails <span class="pill-count">(${walkFeatureCount})</span></button>`,
              ];
              catEntries.forEach(function ([lbl, info]) {
                cpills.push(
                  `<button type="button" class="map-filter-pill" data-cat="${escapeHtml(lbl)}" aria-pressed="false">` +
                    `<span class="map-cat-swatch" style="background:${escapeHtml(info.color)};"></span>` +
                    `${escapeHtml(lbl)} <span class="pill-count">(${info.count})</span></button>`
                );
              });
              catFilterEl.innerHTML = cpills.join("");
              catFilterEl.addEventListener("click", function (ev) {
                const btn = ev.target.closest(".map-filter-pill");
                if (!btn) return;
                const c = btn.dataset.cat;
                if (c === "all") {
                  selectedCats.clear();
                } else {
                  if (selectedCats.has(c)) selectedCats.delete(c);
                  else selectedCats.add(c);
                  if (selectedCats.size === catEntries.length) selectedCats.clear();
                }
                applyMapFilters(true);
              });
            }

            if (yearFilterEl && years.length >= 1) {
              const decades = [];
              const seenDec = new Set();
              years.forEach(function (y) {
                const dec = Math.floor(parseInt(y, 10) / 10) * 10;
                if (!isNaN(dec) && !seenDec.has(dec)) {
                  seenDec.add(dec);
                  decades.push(dec);
                }
              });
              decades.sort((a, b) => b - a);

              const maxYear = parseInt(years[0], 10);
              const minYear = parseInt(years[years.length - 1], 10);
              const singleRow = decades.length === 1;
              const gridCells = [];
              decades.forEach(function (dec) {
                for (let offset = 9; offset >= 0; offset--) {
                  const yVal = dec + offset;
                  if (yVal > maxYear || yVal < minYear) {
                    if (!singleRow) {
                      gridCells.push(`<span class="map-year-spacer" aria-hidden="true"></span>`);
                    }
                    continue;
                  }
                  const yStr = String(yVal);
                  const cnt = yearCounts.get(yStr);
                  if (cnt) {
                    gridCells.push(
                      `<button type="button" class="map-filter-pill" data-year="${yStr}" aria-pressed="false" title="${yStr}: ${cnt} ${cnt === 1 ? "walk" : "walks"}">${yStr}</button>`
                    );
                  } else {
                    gridCells.push(
                      `<button type="button" class="map-filter-pill is-empty" disabled aria-disabled="true">${yStr}</button>`
                    );
                  }
                }
              });

              yearFilterEl.innerHTML =
                `<div class="map-year-all-row">` +
                  `<button type="button" class="map-filter-pill is-active" data-year="all" aria-pressed="true">` +
                    `All years <span class="pill-count">(${walkFeatureCount})</span></button>` +
                `</div>` +
                `<div class="map-year-grid${singleRow ? " map-year-grid--single" : ""}">${gridCells.join("")}</div>`;
              yearFilterEl.addEventListener("click", function (ev) {
                const btn = ev.target.closest(".map-filter-pill[data-year]");
                if (!btn || btn.disabled) return;
                const y = btn.dataset.year;
                if (y === "all") {
                  selectedYears.clear();
                } else {
                  if (selectedYears.has(y)) selectedYears.delete(y);
                  else selectedYears.add(y);
                  if (selectedYears.size === years.length) selectedYears.clear();
                }
                applyMapFilters(true);
              });
            }

            const validYearSet = new Set(years);
            const catLookup = new Map();
            catEntries.forEach(function ([lbl]) {
              catLookup.set(lbl.toLowerCase(), lbl);
              catLookup.set(slugifyFilterToken(lbl), lbl);
            });

            function syncMapFiltersFromHash(openIfActive) {
              const params = parseFilterHash();
              if (!params) return false;
              selectedYears.clear();
              selectedCats.clear();
              const rawYears = params.get("years") || params.get("year");
              if (rawYears && years.length) {
                const parsed = parseYearsFromHash(rawYears, validYearSet);
                if (parsed.size > 0 && parsed.size < years.length) {
                  parsed.forEach((y) => selectedYears.add(y));
                }
              }
              const rawCats = params.get("cats") || params.get("cat");
              if (rawCats && catEntries.length >= 2) {
                rawCats.split(",").forEach(function (tok) {
                  const t = tok.trim();
                  if (!t) return;
                  const matched = catLookup.get(t.toLowerCase()) || catLookup.get(slugifyFilterToken(t));
                  if (matched) selectedCats.add(matched);
                });
                if (selectedCats.size === catEntries.length) selectedCats.clear();
              }
              if (openIfActive && (selectedYears.size > 0 || selectedCats.size > 0)) {
                const disc = (yearFilterEl || catFilterEl).closest("details");
                if (disc) disc.open = true;
              }
              return true;
            }

            if (syncMapFiltersFromHash(true)) {
              applyMapFilters(false);
            }
            window.addEventListener("hashchange", function () {
              if (syncMapFiltersFromHash(true)) {
                applyMapFilters(false);
              } else if (!window.location.hash) {
                selectedYears.clear();
                selectedCats.clear();
                applyMapFilters(false);
              }
            });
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
              const isGhost = Boolean(pl.ghost);
              const label = isBoth ? "S/E" : isStart ? "S" : "E";
              const baseRoleText = isBoth ? "Start / End" : isStart ? "Start" : "End";
              const roleText = isGhost
                ? (pl.leg_label ? `${baseRoleText} (${pl.leg_label})` : `${baseRoleText} (approach)`)
                : baseRoleText;
              const cls =
                (isBoth ? "map-place-start map-place-both" : isStart ? "map-place-start" : "map-place-end") +
                (isGhost ? " map-place-ghost" : "");
              const sz = isGhost ? 20 : 24;
              const icon = L.divIcon({
                className: `map-place-marker ${cls}`,
                html: `<span>${label}</span>`,
                iconSize: [sz, sz],
                iconAnchor: [sz / 2, sz / 2],
              });
              const href = resolveRootUrl(root, pl.url);
              const nameHtml = href ? `<a href="${href}">${escapeHtml(pl.name)}</a>` : escapeHtml(pl.name);
              const popupHtml = pl.name ? `<strong>${escapeHtml(roleText)}:</strong> ${nameHtml}` : `<strong>${escapeHtml(roleText)}</strong>`;
              const titleText = pl.name ? `${roleText}: ${pl.name}` : roleText;
              L.marker([pl.lat, pl.lon], { icon, title: titleText, zIndexOffset: isGhost ? -50 : 50 })
                .bindPopup(popupHtml)
                .addTo(map);
              allBounds.extend([pl.lat, pl.lon]);
            });
          }

          // Plot blue segment changeover markers (tent for overnight, bicycle / boot for mode switch)
          if (Array.isArray(props.leg_transitions)) {
            const changeoverSvgs = {
              tent:
                '<svg viewBox="0 0 24 24" aria-hidden="true">' +
                '<path fill="currentColor" d="M3 19h18L12 5 3 19zm9-6.2L14.9 19H9.1L12 12.8z"/>' +
                "</svg>",
              cycle:
                '<svg viewBox="0 0 20 14" aria-hidden="true">' +
                '<g fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">' +
                '<circle cx="4.5" cy="9.5" r="3"/><circle cx="15.5" cy="9.5" r="3"/>' +
                '<path d="M4.5 9.5 L9.5 9.5 L13.2 4.5 L7.2 4.5 Z M15.5 9.5 L12.8 3.2 L14.8 3.2 M7.2 4.5 L6.8 3.2 M5.6 3.2 L8.2 3.2"/>' +
                "</g></svg>",
              boot:
                '<svg viewBox="0 0 24 24" aria-hidden="true">' +
                '<path fill="currentColor" d="M6 4h5v6.5l4.2 2.1c1.1.5 1.8 1.6 1.8 2.8V17H5v-2.2L6 4zm-1 14.5h12V20H5v-1.5z"/>' +
                "</svg>",
            };
            props.leg_transitions.forEach(function (tr) {
              if (!tr || tr.lat == null || tr.lon == null) return;
              const svg = changeoverSvgs[tr.kind];
              if (!svg) return;
              const lbl = String(tr.label || "Segment changeover");
              const icon = L.divIcon({
                className: `map-changeover-marker map-changeover-${tr.kind}`,
                html: svg,
                iconSize: [24, 24],
                iconAnchor: [12, 12],
              });
              L.marker([tr.lat, tr.lon], { icon, title: lbl, zIndexOffset: 25 })
                .bindPopup(`<strong>${escapeHtml(lbl)}</strong>`)
                .addTo(map);
              allBounds.extend([tr.lat, tr.lon]);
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

          // Plot near-miss hill summit markers (within near-miss distance of the track)
          if (Array.isArray(props.near_miss_hills)) {
            props.near_miss_hills.forEach(function (h) {
              if (h.lat == null || h.lon == null) return;
              const icon = L.divIcon({
                className: "map-hill-marker map-hill-marker-near-miss",
                html: hillSvg,
                iconSize: [24, 24],
                iconAnchor: [12, 12],
              });
              const href = resolveRootUrl(root, h.url);
              const isExternal = /^https?:/i.test(href);
              const linkAttr = isExternal ? ' target="_blank" rel="noopener"' : "";
              const nameHtml = href ? `<a href="${escapeHtml(href)}"${linkAttr}>${escapeHtml(h.name)}</a>` : escapeHtml(h.name);
              const heightParts = [];
              if (h.metres) heightParts.push(`${Math.round(h.metres).toLocaleString("en-GB")} m`);
              if (h.feet) heightParts.push(`(${Math.round(h.feet).toLocaleString("en-GB")} ft)`);
              const heightHtml = heightParts.length ? `<br>${heightParts.join(" ")}` : "";
              const missParts = [];
              if (h.dist_m != null) missParts.push(`${Math.round(h.dist_m)} m from track`);
              if (h.reason === "elevation" && h.track_ele_m != null) {
                missParts.push(`track ele ${Math.round(h.track_ele_m)} m`);
              }
              const missHtml = missParts.length
                ? `<br><span class="map-hill-near-miss-note">Near miss (${escapeHtml(missParts.join(", "))})</span>`
                : `<br><span class="map-hill-near-miss-note">Near miss</span>`;
              const titleText = h.metres ? `${h.name} (${Math.round(h.metres)} m, near miss)` : `${h.name} (near miss)`;
              L.marker([h.lat, h.lon], { icon, title: titleText, zIndexOffset: -50 })
                .bindPopup(`<strong>${nameHtml}</strong>${heightHtml}${missHtml}`)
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
            elevCtrl = renderElevation(
              chartEl,
              props.elevation,
              map,
              trackLines,
              props.elevation_segments,
              props.elevation_gaps,
              props.hills,
              root,
              props.elevation_gap_labels,
              props.elevation_segment_styles,
              {
                onHighlight: highlightMapLeg,
                onFilterChange: syncLegendActive,
              }
            );
          }
        })
        .catch(() => {})
        .finally(() => {
          loadingEl.remove();
        });
    });

    const photoMapCameraSvg =
      '<svg viewBox="0 0 24 24" aria-hidden="true">' +
      '<path d="M9 4 7.17 6H4a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-3.17L15 4H9zm3 13a4.5 4.5 0 1 1 0-9 4.5 4.5 0 0 1 0 9zm0-2.2a2.3 2.3 0 1 0 0-4.6 2.3 2.3 0 0 0 0 4.6z"/>' +
      "</svg>";

    document.querySelectorAll(".walk-map[data-photo-map]").forEach(function (el) {
      const { defaultLayer, layers } = initBaseLayers();
      const map = L.map(el, { layers: [defaultLayer] }).setView([54.5, -2.5], 6);
      L.control.layers(layers).addTo(map);
      addFullscreenControl(map, el);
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
                ? `<a href="${escapeHtml(postUrl)}">${escapeHtml(ph.post_title || ph.post_url)}</a>`
                : escapeHtml(ph.post_title || "");
              const dateStr = ph.date ? ` &middot; ${escapeHtml(ph.date)}` : "";
              const warnHtml = ph.warning ? `<div class="map-photo-warn">${escapeHtml(ph.warning)}</div>` : "";
              const popupHtml =
                `<div class="map-photo-popup">` +
                `<a href="${escapeHtml(imgUrl)}" target="_blank" rel="noopener"><img src="${escapeHtml(imgUrl)}" alt="${cap}" loading="lazy"></a>` +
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

    const hillPointSvg =
      '<svg viewBox="0 0 24 24" aria-hidden="true">' +
      '<path d="M12 4 3 19h18L12 4zm0 4.2 3.3 5.5-1.9-1.1-1.4 1.5-1.4-1.5-1.9 1.1L12 8.2z"/>' +
      "</svg>";

    document.querySelectorAll(".walk-map[data-points]").forEach(function (el) {
      const { defaultLayer, layers } = initBaseLayers();
      const map = L.map(el, { layers: [defaultLayer] }).setView([55.5, -4.0], 6);
      L.control.layers(layers).addTo(map);
      addFullscreenControl(map, el);
      const isHillMap = el.dataset.pointStyle === "hill";
      const statusFilterEl = el.dataset.statusFilterId ? document.getElementById(el.dataset.statusFilterId) : null;
      const yearFilterEl = el.dataset.yearFilterId ? document.getElementById(el.dataset.yearFilterId) : null;
      const yearDisclosureEl = el.dataset.yearDisclosureId ? document.getElementById(el.dataset.yearDisclosureId) : null;
      const yearSummaryEl = el.dataset.yearSummaryId ? document.getElementById(el.dataset.yearSummaryId) : null;
      try {
        const rawPts = JSON.parse(el.dataset.points || "[]");
        const pts = rawPts.filter((p) => p && p.lat != null && p.lon != null);
        const markerGroup = L.featureGroup().addTo(map);

        const entries = pts.map((p) => {
          let m;
          if (isHillMap) {
            const cls = p.bagged
              ? "map-hill-marker map-hill-marker-bagged"
              : "map-hill-marker map-hill-marker-unbagged";
            const icon = L.divIcon({
              className: cls,
              html: hillPointSvg,
              iconSize: [24, 24],
              iconAnchor: [12, 12],
            });
            const titleText = p.metres ? `${p.name} (${Math.round(p.metres)} m)` : p.name;
            m = L.marker([p.lat, p.lon], {
              icon,
              title: titleText,
              zIndexOffset: p.bagged ? 100 : 0,
            });
          } else {
            const color = p.bagged ? "#6db87a" : "#cc9933";
            m = L.circleMarker([p.lat, p.lon], { radius: 5, color, fillColor: color, fillOpacity: 0.85 });
          }
          const link = p.url ? `<a href="${p.url}">${escapeHtml(p.name)}</a>` : escapeHtml(p.name);
          m.bindPopup(`${link}${p.metres ? " (" + Number(p.metres).toLocaleString("en-GB") + " m)" : ""}`);
          const years = Array.isArray(p.years) ? p.years.map(String) : [];
          return { p, marker: m, bagged: Boolean(p.bagged), years };
        });

        let activeStatus = "all";
        const selectedYears = new Set();
        const validHillYears = new Set();

        function applyHillFilters(syncHash) {
          markerGroup.clearLayers();
          const hasYearFilter = selectedYears.size > 0;
          const visibleBounds = [];
          entries.forEach((item) => {
            let show = true;
            if (activeStatus === "bagged") show = item.bagged;
            else if (activeStatus === "unbagged") show = !item.bagged;
            if (show && hasYearFilter) {
              show = item.bagged && item.years.some((y) => selectedYears.has(y));
            }
            if (show) {
              markerGroup.addLayer(item.marker);
              visibleBounds.push([item.p.lat, item.p.lon]);
            }
          });
          if (visibleBounds.length) {
            map.fitBounds(visibleBounds, { padding: [24, 24], maxZoom: 12 });
          }
          if (statusFilterEl) {
            statusFilterEl.querySelectorAll(".map-filter-pill[data-status]").forEach(function (btn) {
              const active = btn.dataset.status === activeStatus;
              btn.classList.toggle("is-active", active);
              btn.setAttribute("aria-pressed", active ? "true" : "false");
            });
          }
          if (yearFilterEl) {
            const allYears = !hasYearFilter;
            yearFilterEl.querySelectorAll(".map-filter-pill[data-year]").forEach(function (btn) {
              const y = btn.dataset.year;
              const active = y === "all" ? allYears && activeStatus !== "unbagged" : selectedYears.has(y);
              btn.classList.toggle("is-active", active);
              btn.setAttribute("aria-pressed", active ? "true" : "false");
            });
          }
          if (yearSummaryEl) {
            if (hasYearFilter) {
              const ys = Array.from(selectedYears).sort((a, b) => b.localeCompare(a));
              yearSummaryEl.textContent = ` · ${ys.length <= 3 ? ys.join(", ") : `${ys.length} years`}`;
            } else {
              yearSummaryEl.textContent = "";
            }
          }
          if (syncHash) {
            const hashPairs = [];
            if (hasYearFilter) {
              const ys = Array.from(selectedYears).sort((a, b) => a.localeCompare(b));
              hashPairs.push(["years", ys.join(",")]);
            } else if (activeStatus !== "all") {
              hashPairs.push(["status", activeStatus]);
            }
            writeFilterHash(hashPairs);
          }
        }

        if (isHillMap && statusFilterEl && entries.length) {
          const totalCount = entries.length;
          const baggedCount = entries.filter((e) => e.bagged).length;
          const unbaggedCount = totalCount - baggedCount;
          statusFilterEl.innerHTML =
            `<button type="button" class="map-filter-pill is-active" data-status="all" aria-pressed="true">` +
              `All <span class="pill-count">(${totalCount.toLocaleString("en-GB")})</span></button>` +
            `<button type="button" class="map-filter-pill" data-status="bagged" aria-pressed="false">` +
              `<span class="map-cat-swatch" style="background:#2e7d32;"></span>` +
              `Bagged <span class="pill-count">(${baggedCount.toLocaleString("en-GB")})</span></button>` +
            `<button type="button" class="map-filter-pill" data-status="unbagged" aria-pressed="false">` +
              `<span class="map-cat-swatch" style="background:#b91c1c;"></span>` +
              `Unbagged <span class="pill-count">(${unbaggedCount.toLocaleString("en-GB")})</span></button>`;
          statusFilterEl.addEventListener("click", function (ev) {
            const btn = ev.target.closest(".map-filter-pill[data-status]");
            if (!btn) return;
            activeStatus = btn.dataset.status || "all";
            if (activeStatus !== "bagged") {
              selectedYears.clear();
            }
            applyHillFilters(true);
          });
        }

        if (isHillMap && yearFilterEl) {
          const yearCounts = new Map();
          let baggedWithYear = 0;
          entries.forEach((item) => {
            if (!item.bagged || !item.years.length) return;
            baggedWithYear += 1;
            item.years.forEach((y) => {
              yearCounts.set(y, (yearCounts.get(y) || 0) + 1);
            });
          });
          const years = Array.from(yearCounts.keys()).sort((a, b) => b.localeCompare(a));
          years.forEach((y) => validHillYears.add(y));
          if (years.length >= 1) {
            const decades = [];
            const seenDec = new Set();
            years.forEach(function (y) {
              const dec = Math.floor(parseInt(y, 10) / 10) * 10;
              if (!isNaN(dec) && !seenDec.has(dec)) {
                seenDec.add(dec);
                decades.push(dec);
              }
            });
            decades.sort((a, b) => b - a);

            const maxYear = parseInt(years[0], 10);
            const minYear = parseInt(years[years.length - 1], 10);
            const singleRow = decades.length === 1;
            const gridCells = [];
            decades.forEach(function (dec) {
              for (let offset = 9; offset >= 0; offset--) {
                const yVal = dec + offset;
                if (yVal > maxYear || yVal < minYear) {
                  if (!singleRow) {
                    gridCells.push(`<span class="map-year-spacer" aria-hidden="true"></span>`);
                  }
                  continue;
                }
                const yStr = String(yVal);
                const cnt = yearCounts.get(yStr);
                if (cnt) {
                  gridCells.push(
                    `<button type="button" class="map-filter-pill" data-year="${yStr}" aria-pressed="false" title="${yStr}: ${cnt} ${cnt === 1 ? "hill" : "hills"}">${yStr}</button>`
                  );
                } else {
                  gridCells.push(
                    `<button type="button" class="map-filter-pill is-empty" disabled aria-disabled="true">${yStr}</button>`
                  );
                }
              }
            });

            if (yearDisclosureEl) {
              yearDisclosureEl.hidden = false;
            }
            yearFilterEl.innerHTML =
              `<div class="map-year-all-row">` +
                `<button type="button" class="map-filter-pill is-active" data-year="all" aria-pressed="true">` +
                  `All years <span class="pill-count">(${baggedWithYear.toLocaleString("en-GB")})</span></button>` +
              `</div>` +
              `<div class="map-year-grid${singleRow ? " map-year-grid--single" : ""}">${gridCells.join("")}</div>`;
            yearFilterEl.addEventListener("click", function (ev) {
              const btn = ev.target.closest(".map-filter-pill[data-year]");
              if (!btn || btn.disabled) return;
              const y = btn.dataset.year;
              if (y === "all") {
                selectedYears.clear();
                if (activeStatus === "unbagged") activeStatus = "bagged";
              } else {
                if (selectedYears.has(y)) selectedYears.delete(y);
                else selectedYears.add(y);
                if (selectedYears.size === years.length) selectedYears.clear();
                activeStatus = "bagged";
              }
              applyHillFilters(true);
            });
          }
        }

        if (isHillMap && (statusFilterEl || yearFilterEl)) {
          function syncHillFiltersFromHash(openIfActive) {
            const params = parseFilterHash();
            if (!params) return false;
            activeStatus = "all";
            selectedYears.clear();
            const rawStatus = (params.get("status") || "").trim().toLowerCase();
            if (rawStatus === "bagged" || rawStatus === "unbagged" || rawStatus === "all") {
              activeStatus = rawStatus;
            }
            const rawYears = params.get("years") || params.get("year");
            if (rawYears && validHillYears.size > 0 && activeStatus !== "unbagged") {
              const parsed = parseYearsFromHash(rawYears, validHillYears);
              if (parsed.size > 0) {
                activeStatus = "bagged";
                if (parsed.size < validHillYears.size) {
                  parsed.forEach((y) => selectedYears.add(y));
                }
                if (openIfActive && yearDisclosureEl) {
                  yearDisclosureEl.open = true;
                }
              }
            }
            return true;
          }

          syncHillFiltersFromHash(true);
          window.addEventListener("hashchange", function () {
            if (syncHillFiltersFromHash(true)) {
              applyHillFilters(false);
            } else if (!window.location.hash) {
              activeStatus = "all";
              selectedYears.clear();
              applyHillFilters(false);
            }
          });
        }

        applyHillFilters(false);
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

      let mobileSelect = null;
      let mobileDirBtn = null;

      function syncMobileSort(colIdx, dir) {
        if (mobileSelect) mobileSelect.value = String(colIdx);
        if (mobileDirBtn) {
          mobileDirBtn.textContent = dir === "ascending" ? "▲" : "▼";
          mobileDirBtn.setAttribute("aria-label", dir === "ascending" ? "Sort descending" : "Sort ascending");
          mobileDirBtn.hidden = false;
        }
      }

      function sortBy(colIdx, th, forcedDir) {
        const cur = th.getAttribute("aria-sort");
        const defDir = th.dataset.sortDefault === "desc" ? "descending" : "ascending";
        const nextDir = forcedDir || (cur === "ascending" ? "descending" : cur === "descending" ? "ascending" : defDir);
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
        syncMobileSort(colIdx, nextDir);
      }

      headers.forEach(function (th, colIdx) {
        if (th.classList.contains("no-sort")) return;
        th.addEventListener("click", function () { sortBy(colIdx, th); });
        th.addEventListener("keydown", function (ev) {
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            sortBy(colIdx, th);
          }
        });
      });

      if (table.classList.contains("mobile-card-table")) {
        const bar = document.createElement("div");
        bar.className = "mobile-table-sort";
        const label = document.createElement("label");
        label.textContent = "Sort by ";
        mobileSelect = document.createElement("select");
        mobileSelect.className = "mobile-sort-select";
        const defOpt = document.createElement("option");
        defOpt.value = "";
        defOpt.textContent = "Default order";
        mobileSelect.appendChild(defOpt);
        headers.forEach(function (th, colIdx) {
          if (th.classList.contains("no-sort")) return;
          const opt = document.createElement("option");
          opt.value = String(colIdx);
          opt.textContent = (th.textContent || "").trim();
          mobileSelect.appendChild(opt);
        });
        label.appendChild(mobileSelect);
        mobileDirBtn = document.createElement("button");
        mobileDirBtn.type = "button";
        mobileDirBtn.className = "mobile-sort-dir";
        mobileDirBtn.hidden = true;
        bar.appendChild(label);
        bar.appendChild(mobileDirBtn);
        table.parentNode.insertBefore(bar, table);

        mobileSelect.addEventListener("change", function () {
          if (mobileSelect.value === "") {
            headers.forEach(function (h) { h.setAttribute("aria-sort", "none"); });
            const rows = Array.from(tbody.rows).sort(function (a, b) {
              return Number(a.dataset.origIdx) - Number(b.dataset.origIdx);
            });
            const frag = document.createDocumentFragment();
            rows.forEach(function (r) { frag.appendChild(r); });
            tbody.appendChild(frag);
            mobileDirBtn.hidden = true;
            return;
          }
          const colIdx = Number(mobileSelect.value);
          const th = headers[colIdx];
          if (!th) return;
          const defDir = th.dataset.sortDefault === "desc" ? "descending" : "ascending";
          sortBy(colIdx, th, defDir);
        });
        mobileDirBtn.addEventListener("click", function () {
          if (mobileSelect.value === "") return;
          const colIdx = Number(mobileSelect.value);
          const th = headers[colIdx];
          if (th) sortBy(colIdx, th);
        });
      }
    });

    // Ensure every data-table and in-post table scrolls horizontally inside its panel rather than overflowing
    document.querySelectorAll("table.data-table, .post-content table").forEach(function (table) {
      if (table.closest(".table-scroll")) return;
      const wrap = document.createElement("div");
      wrap.className = "table-scroll";
      table.parentNode.insertBefore(wrap, table);
      wrap.appendChild(table);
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
