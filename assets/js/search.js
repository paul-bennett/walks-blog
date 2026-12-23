/* Custom lightweight search UI powered by Pagefind's native JS API (pagefind.js) */
(function () {
  const PAGE_SIZE = 15;
  const MAX_PILLS_COLLAPSED = 10;
  const GROUP_ORDER = ["Type", "Category", "Year"];
  const TYPE_ORDER = { Post: 0, Hill: 1, Place: 2 };

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function resolveUrl(root, url) {
    if (!url) return "#";
    const s = String(url).trim();
    if (root && root !== "/" && s.startsWith("/")) return root + s.slice(1);
    return s;
  }

  function initSearch() {
    const container = document.getElementById("search");
    if (!container) return;
    const bundlePath = container.dataset.bundlePath || "/pagefind/";
    const root = container.dataset.root || "";
    const unavailableEl = document.getElementById("search-unavailable");

    container.innerHTML =
      `<div class="search-input-wrap">` +
        `<svg class="search-input-icon" viewBox="0 0 24 24" aria-hidden="true">` +
          `<path d="M10.5 3a7.5 7.5 0 1 0 4.65 13.38l4.23 4.24a1 1 0 0 0 1.42-1.42l-4.24-4.23A7.5 7.5 0 0 0 10.5 3zm0 2a5.5 5.5 0 1 1 0 11 5.5 5.5 0 0 1 0-11z"/>` +
        `</svg>` +
        `<input type="search" class="search-input" id="search-query" placeholder="Search posts, hills, and places…" autocomplete="off" spellcheck="false" aria-label="Search">` +
        `<button type="button" class="search-clear-btn" id="search-clear" aria-label="Clear search" hidden>&times;</button>` +
      `</div>` +
      `<div class="search-status-bar" id="search-status" aria-live="polite"></div>` +
      `<div class="search-filters" id="search-filters" hidden></div>` +
      `<ol class="search-results" id="search-results"></ol>` +
      `<div class="search-more-wrap" id="search-more-wrap" hidden>` +
        `<button type="button" class="search-more-btn" id="search-more">Load more results</button>` +
      `</div>`;

    const inputEl = document.getElementById("search-query");
    const clearBtn = document.getElementById("search-clear");
    const filtersEl = document.getElementById("search-filters");
    const statusEl = document.getElementById("search-status");
    const resultsEl = document.getElementById("search-results");
    const moreWrapEl = document.getElementById("search-more-wrap");
    const moreBtn = document.getElementById("search-more");

    let pagefind = null;
    let activeFilters = {}; // { Group: Set<string> }
    let expandedGroups = new Set();
    let filtersOpen = false;
    let hasAvailableFilters = false;
    let currentResults = [];
    let renderedCount = 0;
    let searchSeq = 0;
    let debounceTimer = null;

    function activeFilterCount() {
      return Object.values(activeFilters).reduce((sum, s) => sum + (s ? s.size : 0), 0);
    }

    function hasActiveFilters() {
      return activeFilterCount() > 0;
    }

    function buildFilterPayload() {
      const out = {};
      Object.entries(activeFilters).forEach(([k, set]) => {
        if (set && set.size > 0) out[k] = Array.from(set);
      });
      return out;
    }

    function syncUrl(q) {
      try {
        const params = new URLSearchParams();
        if (q) params.set("q", q);
        Object.entries(activeFilters).forEach(([k, set]) => {
          if (set && set.size > 0) params.set(k.toLowerCase(), Array.from(set).join(","));
        });
        const qs = params.toString();
        const nextUrl = window.location.pathname + (qs ? "?" + qs : "");
        window.history.replaceState(null, "", nextUrl);
      } catch (_) {}
    }

    function renderFilters(countsObj) {
      if (!countsObj) {
        hasAvailableFilters = false;
        filtersEl.innerHTML = "";
        filtersEl.hidden = true;
        return;
      }
      const groups = GROUP_ORDER.filter((g) => countsObj[g]).concat(
        Object.keys(countsObj).filter((g) => !GROUP_ORDER.includes(g))
      );

      const sections = [];
      groups.forEach((group) => {
        const raw = countsObj[group] || {};
        const selected = activeFilters[group] || new Set();
        const entries = Object.entries(raw)
          .filter(([val, cnt]) => cnt > 0 || selected.has(val))
          .sort((a, b) => {
            if (group === "Type") {
              const oa = TYPE_ORDER[a[0]] != null ? TYPE_ORDER[a[0]] : 99;
              const ob = TYPE_ORDER[b[0]] != null ? TYPE_ORDER[b[0]] : 99;
              if (oa !== ob) return oa - ob;
            } else if (group === "Year") {
              return b[0].localeCompare(a[0]);
            } else {
              if (b[1] !== a[1]) return b[1] - a[1];
            }
            return a[0].localeCompare(b[0]);
          });

        if (!entries.length) return;
        const isExpanded = expandedGroups.has(group);
        const visible = isExpanded || entries.length <= MAX_PILLS_COLLAPSED
          ? entries
          : entries.slice(0, MAX_PILLS_COLLAPSED);
        if (!isExpanded && entries.length > MAX_PILLS_COLLAPSED) {
          const visSet = new Set(visible.map((e) => e[0]));
          entries.slice(MAX_PILLS_COLLAPSED).forEach((e) => {
            if (selected.has(e[0]) && !visSet.has(e[0])) visible.push(e);
          });
        }
        const hiddenCount = entries.length - visible.length;

        const pills = visible.map(([val, cnt]) => {
          const on = selected.has(val);
          return (
            `<button type="button" class="map-filter-pill${on ? " is-active" : ""}" ` +
            `data-filter-group="${escapeHtml(group)}" data-filter-value="${escapeHtml(val)}" ` +
            `aria-pressed="${on ? "true" : "false"}">` +
            `${escapeHtml(val)} <span class="pill-count">(${cnt.toLocaleString("en-GB")})</span></button>`
          );
        });
        if (hiddenCount > 0) {
          pills.push(
            `<button type="button" class="search-filter-toggle" data-expand-group="${escapeHtml(group)}">` +
            `+${hiddenCount} more</button>`
          );
        } else if (isExpanded && entries.length > MAX_PILLS_COLLAPSED) {
          pills.push(
            `<button type="button" class="search-filter-toggle" data-collapse-group="${escapeHtml(group)}">` +
            `Show fewer</button>`
          );
        }

        sections.push(
          `<div class="search-filter-row" role="group" aria-label="Filter by ${escapeHtml(group)}">` +
            `<span class="search-filter-label">${escapeHtml(group)}</span>` +
            `<div class="search-filter-pills">${pills.join("")}</div>` +
          `</div>`
        );
      });

      hasAvailableFilters = sections.length > 0;
      if (!hasAvailableFilters) {
        filtersEl.innerHTML = "";
        filtersEl.hidden = true;
      } else {
        filtersEl.innerHTML = sections.join("");
        filtersEl.hidden = !filtersOpen;
      }
    }

    function renderResultItem(data) {
      const href = resolveUrl(root, data.url);
      const title = (data.meta && data.meta.title) || data.url || "Untitled";
      const dateStr = (data.meta && data.meta.date) || "";
      const subtitle = (data.meta && data.meta.subtitle) || "";
      const typeArr = (data.filters && data.filters.Type) || [];
      const typeLabel = typeArr[0] || "";
      const cats = (data.filters && data.filters.Category) || [];

      const metaParts = [];
      if (typeLabel) metaParts.push(`<span class="search-result-type">${escapeHtml(typeLabel)}</span>`);
      if (dateStr) metaParts.push(`<span class="search-result-date">${escapeHtml(dateStr)}</span>`);
      if (subtitle) metaParts.push(`<span class="search-result-subtitle">${escapeHtml(subtitle)}</span>`);

      const catPills = cats.length
        ? `<div class="search-result-cats">${cats.map((c) => `<span class="badge">${escapeHtml(c)}</span>`).join("")}</div>`
        : "";

      const li = document.createElement("li");
      li.className = "search-result";
      li.innerHTML =
        `<div class="search-result-header">` +
          `<a class="search-result-title" href="${escapeHtml(href)}">${escapeHtml(title)}</a>` +
        `</div>` +
        (metaParts.length ? `<div class="search-result-meta">${metaParts.join('<span class="search-meta-sep" aria-hidden="true">&middot;</span>')}</div>` : "") +
        (data.excerpt ? `<p class="search-result-excerpt">${data.excerpt}</p>` : "") +
        catPills;
      return li;
    }

    async function appendNextBatch(seq) {
      const slice = currentResults.slice(renderedCount, renderedCount + PAGE_SIZE);
      if (!slice.length) {
        moreWrapEl.hidden = true;
        return;
      }
      const loaded = await Promise.all(slice.map((r) => r.data()));
      if (seq !== searchSeq) return;
      const frag = document.createDocumentFragment();
      loaded.forEach((d) => frag.appendChild(renderResultItem(d)));
      resultsEl.appendChild(frag);
      renderedCount += slice.length;
      const remaining = currentResults.length - renderedCount;
      if (remaining > 0) {
        moreBtn.textContent = `Load more results (${remaining.toLocaleString("en-GB")} remaining)`;
        moreWrapEl.hidden = false;
      } else {
        moreWrapEl.hidden = true;
      }
    }

    function renderStatusBar(q, n) {
      const countText = `${n.toLocaleString("en-GB")} ${n === 1 ? "result" : "results"}` + (q ? ` for “${escapeHtml(q)}”` : "");
      const activeN = activeFilterCount();
      const actions = [];
      if (activeN > 0) {
        actions.push(`<button type="button" class="search-reset-filters" id="search-reset-filters">Clear filters</button>`);
      }
      if (hasAvailableFilters) {
        const badge = activeN > 0 ? ` (${activeN})` : "";
        actions.push(
          `<button type="button" class="filter-disclosure-btn${filtersOpen ? " is-open" : ""}" id="search-filters-toggle" aria-expanded="${filtersOpen ? "true" : "false"}" aria-controls="search-filters">` +
            `Filters${badge}</button>`
        );
      }
      statusEl.innerHTML =
        `<span>${countText}</span>` +
        (actions.length ? `<span class="search-status-actions">${actions.join("")}</span>` : "");
    }

    async function runSearch() {
      if (!pagefind) return;
      const q = inputEl.value.trim();
      clearBtn.hidden = !q;
      syncUrl(q);
      const seq = ++searchSeq;

      if (!q && !hasActiveFilters()) {
        currentResults = [];
        renderedCount = 0;
        hasAvailableFilters = false;
        resultsEl.innerHTML = "";
        filtersEl.innerHTML = "";
        filtersEl.hidden = true;
        statusEl.innerHTML = "";
        moreWrapEl.hidden = true;
        return;
      }

      const payload = buildFilterPayload();
      const res = await pagefind.search(q || null, Object.keys(payload).length ? { filters: payload } : {});
      if (seq !== searchSeq) return;

      currentResults = res.results || [];
      renderedCount = 0;
      resultsEl.innerHTML = "";

      renderFilters(res.filters || res.totalFilters);
      renderStatusBar(q, currentResults.length);

      if (currentResults.length === 0) {
        moreWrapEl.hidden = true;
        return;
      }
      await appendNextBatch(seq);
    }

    inputEl.addEventListener("input", function () {
      clearBtn.hidden = !inputEl.value.trim();
      clearTimeout(debounceTimer);
      debounceTimer = setTimeout(runSearch, 140);
    });

    clearBtn.addEventListener("click", function () {
      inputEl.value = "";
      clearBtn.hidden = true;
      activeFilters = {};
      runSearch();
      inputEl.focus();
    });

    filtersEl.addEventListener("click", function (ev) {
      const expandBtn = ev.target.closest("[data-expand-group]");
      if (expandBtn) {
        expandedGroups.add(expandBtn.dataset.expandGroup);
        runSearch();
        return;
      }
      const collapseBtn = ev.target.closest("[data-collapse-group]");
      if (collapseBtn) {
        expandedGroups.delete(collapseBtn.dataset.collapseGroup);
        runSearch();
        return;
      }
      const pill = ev.target.closest(".map-filter-pill[data-filter-group]");
      if (!pill) return;
      const grp = pill.dataset.filterGroup;
      const val = pill.dataset.filterValue;
      if (!activeFilters[grp]) activeFilters[grp] = new Set();
      if (activeFilters[grp].has(val)) activeFilters[grp].delete(val);
      else activeFilters[grp].add(val);
      if (activeFilters[grp].size === 0) delete activeFilters[grp];
      runSearch();
    });

    statusEl.addEventListener("click", function (ev) {
      if (ev.target.closest("#search-reset-filters")) {
        activeFilters = {};
        runSearch();
        return;
      }
      const toggleBtn = ev.target.closest("#search-filters-toggle");
      if (toggleBtn) {
        filtersOpen = !filtersOpen;
        filtersEl.hidden = !filtersOpen;
        toggleBtn.classList.toggle("is-open", filtersOpen);
        toggleBtn.setAttribute("aria-expanded", filtersOpen ? "true" : "false");
      }
    });

    moreBtn.addEventListener("click", function () {
      appendNextBatch(searchSeq);
    });

    // Dynamically import Pagefind's native JS API
    const moduleUrl = bundlePath.replace(/\/?$/, "/") + "pagefind.js";
    import(moduleUrl)
      .then(async (pf) => {
        pagefind = pf;
        await pagefind.options({ bundlePath: bundlePath.replace(/\/?$/, "/") });
        if (typeof pagefind.init === "function") await pagefind.init();
        // Preload filter indexes so pagefind.search() returns populated Type / Category / Year counts
        if (typeof pagefind.filters === "function") {
          await pagefind.filters();
        }

        // Hydrate query and filters from URL params
        const params = new URLSearchParams(window.location.search);
        const q = params.get("q") || "";
        GROUP_ORDER.forEach((g) => {
          const raw = params.get(g.toLowerCase());
          if (raw) {
            const vals = raw.split(",").map((v) => v.trim()).filter(Boolean);
            if (vals.length) activeFilters[g] = new Set(vals);
          }
        });
        if (q) {
          inputEl.value = q;
          clearBtn.hidden = false;
        }
        if (q || hasActiveFilters()) {
          runSearch();
        }
      })
      .catch(() => {
        container.hidden = true;
        if (unavailableEl) unavailableEl.style.display = "block";
      });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initSearch);
  } else {
    initSearch();
  }
})();
