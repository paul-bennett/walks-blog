/* Maintenance UI library: source-location popovers with line numbers and squiggly highlights. */
(function () {
  "use strict";

  let activePopover = null;
  let activeTrigger = null;

  function escapeHtml(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderHighlightedLine(text, hl) {
    const raw = String(text == null ? "" : text);
    if (!Array.isArray(hl) || hl.length !== 2) {
      return raw ? escapeHtml(raw) : " ";
    }
    const s = Math.max(0, Math.min(raw.length, Number(hl[0]) || 0));
    const e = Math.max(s, Math.min(raw.length, Number(hl[1]) || 0));
    if (e <= s) {
      return raw ? escapeHtml(raw) : " ";
    }
    return (
      escapeHtml(raw.slice(0, s)) +
      '<span class="maint-squiggle">' +
      escapeHtml(raw.slice(s, e)) +
      "</span>" +
      escapeHtml(raw.slice(e))
    );
  }

  function closePopover() {
    if (activePopover && activePopover.parentNode) {
      activePopover.parentNode.removeChild(activePopover);
    }
    if (activeTrigger) {
      activeTrigger.setAttribute("aria-expanded", "false");
      activeTrigger.classList.remove("is-open");
    }
    activePopover = null;
    activeTrigger = null;
  }

  function positionPopover(pop, trigger) {
    const rect = trigger.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const margin = 12;

    // Measure popover after inserting off-screen
    const pw = pop.offsetWidth;
    const ph = pop.offsetHeight;

    let top = rect.bottom + 8;
    if (top + ph > vh - margin && rect.top - 8 - ph >= margin) {
      top = rect.top - 8 - ph;
    } else if (top + ph > vh - margin) {
      top = Math.max(margin, vh - margin - ph);
    }

    let left = rect.right - pw;
    if (left < margin) left = margin;
    if (left + pw > vw - margin) left = Math.max(margin, vw - margin - pw);

    pop.style.top = `${Math.round(top)}px`;
    pop.style.left = `${Math.round(left)}px`;
  }

  function showSourcePopover(trigger, source) {
    if (!source || !source.file) return;
    if (activeTrigger === trigger && activePopover) {
      closePopover();
      return;
    }
    closePopover();

    const loc = source.line ? `${source.file}:${source.line}` : source.file;
    const lines = Array.isArray(source.lines) ? source.lines : [];
    const targetLine = Number(source.line) || 0;

    const rowsHtml = lines
      .map(function (ln) {
        const isErr = Number(ln.n) === targetLine;
        return (
          `<div class="maint-code-line${isErr ? " is-error-line" : ""}">` +
            `<span class="maint-code-ln" aria-hidden="true">${escapeHtml(ln.n)}</span>` +
            `<span class="maint-code-txt">${renderHighlightedLine(ln.t, ln.hl)}</span>` +
          `</div>`
        );
      })
      .join("");

    const hintHtml = source.hint
      ? `<div class="maint-popover-hint">${escapeHtml(source.hint)}</div>`
      : "";

    const pop = document.createElement("div");
    pop.className = "maint-popover";
    pop.setAttribute("role", "dialog");
    pop.setAttribute("aria-label", `Source excerpt for ${loc}`);
    pop.innerHTML =
      `<div class="maint-popover-head">` +
        `<code class="maint-popover-file" title="${escapeHtml(loc)}">${escapeHtml(loc)}</code>` +
        `<div class="maint-popover-actions">` +
          `<button type="button" class="maint-popover-copy" title="Copy file:line">Copy</button>` +
          `<button type="button" class="maint-popover-close" aria-label="Close">&times;</button>` +
        `</div>` +
      `</div>` +
      hintHtml +
      (rowsHtml ? `<div class="maint-code" role="region" aria-label="Source excerpt">${rowsHtml}</div>` : "");

    pop.style.visibility = "hidden";
    document.body.appendChild(pop);
    positionPopover(pop, trigger);
    pop.style.visibility = "";

    const copyBtn = pop.querySelector(".maint-popover-copy");
    if (copyBtn) {
      copyBtn.addEventListener("click", function () {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(loc).then(function () {
            copyBtn.textContent = "Copied";
            setTimeout(function () { copyBtn.textContent = "Copy"; }, 1400);
          }).catch(function () {});
        }
      });
    }
    const closeBtn = pop.querySelector(".maint-popover-close");
    if (closeBtn) {
      closeBtn.addEventListener("click", closePopover);
    }

    trigger.setAttribute("aria-expanded", "true");
    trigger.classList.add("is-open");
    activePopover = pop;
    activeTrigger = trigger;
  }

  document.addEventListener("click", function (ev) {
    const btn = ev.target.closest(".maint-src-btn[data-maint-source]");
    if (btn) {
      ev.stopPropagation();
      try {
        const data = JSON.parse(btn.dataset.maintSource);
        showSourcePopover(btn, data);
      } catch (_err) {}
      return;
    }
    if (activePopover && !activePopover.contains(ev.target)) {
      closePopover();
    }
  });

  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && activePopover) {
      const prev = activeTrigger;
      closePopover();
      if (prev) prev.focus();
    }
  });

  window.addEventListener("resize", function () {
    if (activePopover && activeTrigger) {
      positionPopover(activePopover, activeTrigger);
    }
  });
  window.addEventListener("scroll", function () {
    if (activePopover && activeTrigger) {
      positionPopover(activePopover, activeTrigger);
    }
  }, true);

  function copyText(text, btn, doneLabel) {
    if (!navigator.clipboard || !navigator.clipboard.writeText) return;
    const orig = btn.textContent;
    navigator.clipboard.writeText(text).then(function () {
      btn.textContent = doneLabel || "Copied";
      setTimeout(function () { btn.textContent = orig; }, 1400);
    }).catch(function () {});
  }

  function renderMultiHighlightedLine(text, diags) {
    const raw = String(text == null ? "" : text);
    if (!raw) return " ";
    const spans = [];
    (diags || []).forEach(function (d) {
      if (Array.isArray(d.hl) && d.hl.length === 2) {
        const s = Math.max(0, Math.min(raw.length, Number(d.hl[0]) || 0));
        const e = Math.max(s, Math.min(raw.length, Number(d.hl[1]) || 0));
        if (e > s) spans.push({ s, e, sev: d.severity || "error" });
      }
    });
    if (!spans.length) return escapeHtml(raw);
    const rank = { error: 0, warning: 1, info: 2 };
    spans.sort(function (a, b) {
      return a.s - b.s || (rank[a.sev] || 9) - (rank[b.sev] || 9);
    });
    // Non-overlapping render
    let out = "";
    let cur = 0;
    spans.forEach(function (sp) {
      if (sp.s < cur) return;
      out += escapeHtml(raw.slice(cur, sp.s));
      out += `<span class="maint-squiggle maint-squiggle--${escapeHtml(sp.sev)}">${escapeHtml(raw.slice(sp.s, sp.e))}</span>`;
      cur = sp.e;
    });
    out += escapeHtml(raw.slice(cur));
    return out;
  }

  function renderInlineCode(str) {
    return escapeHtml(str).replace(/`([^`]+)`/g, "<code>$1</code>");
  }

  function initSiteLint() {
    const dataEl = document.getElementById("lint-data");
    const table = document.getElementById("lint-table");
    if (!dataEl || !table) return;
    let lintPosts = [];
    try {
      lintPosts = JSON.parse(dataEl.textContent || "[]");
    } catch (_err) {
      return;
    }
    if (!Array.isArray(lintPosts) || !lintPosts.length) return;

    const tbody = table.tBodies[0];
    const sevEl = document.getElementById("lint-sev-filters");
    const ruleEl = document.getElementById("lint-rule-filters");
    const searchEl = document.getElementById("lint-search");
    const visibleCountEl = document.getElementById("lint-visible-posts");
    const emptyEl = document.getElementById("lint-empty-filter");

    const selectedSevs = new Set();
    const selectedRules = new Set();
    let query = "";

    const validSevs = new Set(
      sevEl
        ? Array.from(sevEl.querySelectorAll(".map-filter-pill[data-sev]"))
            .map(function (b) { return b.dataset.sev; })
            .filter(function (s) { return s && s !== "all"; })
        : []
    );
    const validRules = new Set(
      ruleEl
        ? Array.from(ruleEl.querySelectorAll(".map-filter-pill[data-rule]"))
            .map(function (b) { return b.dataset.rule; })
            .filter(function (r) { return r && r !== "all"; })
        : []
    );

    function parseLintHash() {
      const raw = String(window.location.hash || "").replace(/^#/, "").trim();
      if (!raw || raw.indexOf("=") === -1) return null;
      try {
        return new URLSearchParams(raw);
      } catch (_e) {
        return null;
      }
    }

    function writeLintHash() {
      const pairs = [];
      if (selectedSevs.size > 0) {
        pairs.push(["sev", Array.from(selectedSevs).sort().join(",")]);
      }
      if (selectedRules.size > 0) {
        pairs.push(["rule", Array.from(selectedRules).sort().join(",")]);
      }
      const qTrim = query.trim();
      if (qTrim) {
        pairs.push(["q", qTrim]);
      }
      const parts = pairs.map(function (kv) {
        return encodeURIComponent(kv[0]) + "=" + encodeURIComponent(kv[1]).replace(/%2C/gi, ",");
      });
      const base = window.location.pathname + window.location.search;
      const target = parts.length ? base + "#" + parts.join("&") : base;
      if (window.location.pathname + window.location.search + window.location.hash !== target) {
        try {
          window.history.replaceState(null, "", target);
        } catch (_e) {}
      }
    }

    function applyParamsToState(params) {
      selectedSevs.clear();
      selectedRules.clear();
      query = "";
      const rawSev = params.get("sev") || params.get("severity") || "";
      if (rawSev) {
        rawSev.split(",").forEach(function (s) {
          const v = s.trim().toLowerCase();
          if (v && (!validSevs.size || validSevs.has(v))) selectedSevs.add(v);
        });
      }
      const rawRule = params.get("rule") || params.get("rules") || "";
      if (rawRule) {
        rawRule.split(",").forEach(function (r) {
          const v = r.trim();
          if (v && (!validRules.size || validRules.has(v))) selectedRules.add(v);
        });
      }
      const rawQ = params.get("q");
      if (rawQ != null) {
        query = String(rawQ);
      }
      if (searchEl && searchEl.value !== query) {
        searchEl.value = query;
      }
    }

    // Support URL fragment (#sev=error&rule=broken-links&q=...) and legacy query params (?rule=...&sev=...)
    const initHashParams = parseLintHash();
    if (initHashParams) {
      applyParamsToState(initHashParams);
    } else if (window.location.search) {
      const qParams = new URLSearchParams(window.location.search);
      if (qParams.has("rule") || qParams.has("rules") || qParams.has("sev") || qParams.has("severity") || qParams.has("q")) {
        applyParamsToState(qParams);
      }
    }

    function getVisibleRowIndices() {
      const out = [];
      Array.from(tbody.rows).forEach(function (tr) {
        if (tr.style.display !== "none" && tr.dataset.lintIdx !== undefined) {
          out.push(Number(tr.dataset.lintIdx));
        }
      });
      return out;
    }

    function applyFilters(syncHash) {
      const allSevs = selectedSevs.size === 0;
      const allRules = selectedRules.size === 0;
      const q = query.trim().toLowerCase();
      let shown = 0;

      Array.from(tbody.rows).forEach(function (tr) {
        const rowSevs = (tr.dataset.sevs || "").split(",").filter(Boolean);
        const rowRules = (tr.dataset.rules || "").split(",").filter(Boolean);
        const hay = tr.dataset.search || "";
        let ok = true;
        if (!allSevs && !rowSevs.some(function (s) { return selectedSevs.has(s); })) ok = false;
        if (ok && !allRules && !rowRules.some(function (r) { return selectedRules.has(r); })) ok = false;
        if (ok && q && hay.indexOf(q) === -1) ok = false;
        tr.style.display = ok ? "" : "none";
        if (ok) shown += 1;
      });

      if (visibleCountEl) visibleCountEl.textContent = shown.toLocaleString("en-GB");
      if (emptyEl) emptyEl.style.display = shown === 0 ? "" : "none";

      if (sevEl) {
        sevEl.querySelectorAll(".map-filter-pill").forEach(function (btn) {
          const s = btn.dataset.sev;
          const on = s === "all" ? allSevs : selectedSevs.has(s);
          btn.classList.toggle("is-active", on);
          btn.setAttribute("aria-pressed", on ? "true" : "false");
        });
      }
      if (ruleEl) {
        ruleEl.querySelectorAll(".map-filter-pill").forEach(function (btn) {
          const r = btn.dataset.rule;
          const on = r === "all" ? allRules : selectedRules.has(r);
          btn.classList.toggle("is-active", on);
          btn.setAttribute("aria-pressed", on ? "true" : "false");
        });
      }
      if (syncHash) {
        writeLintHash();
      }
    }

    if (sevEl) {
      sevEl.addEventListener("click", function (ev) {
        const btn = ev.target.closest(".map-filter-pill[data-sev]");
        if (!btn) return;
        const s = btn.dataset.sev;
        if (s === "all") selectedSevs.clear();
        else if (selectedSevs.has(s)) selectedSevs.delete(s);
        else selectedSevs.add(s);
        applyFilters(true);
      });
    }
    if (ruleEl) {
      ruleEl.addEventListener("click", function (ev) {
        const btn = ev.target.closest(".map-filter-pill[data-rule]");
        if (!btn) return;
        const r = btn.dataset.rule;
        if (r === "all") selectedRules.clear();
        else if (selectedRules.has(r)) selectedRules.delete(r);
        else selectedRules.add(r);
        applyFilters(true);
      });
    }
    if (searchEl) {
      searchEl.addEventListener("input", function () {
        query = searchEl.value || "";
        applyFilters(true);
      });
    }

    window.addEventListener("hashchange", function () {
      const hp = parseLintHash();
      if (hp) {
        applyParamsToState(hp);
        applyFilters(false);
      } else if (!window.location.hash) {
        selectedSevs.clear();
        selectedRules.clear();
        query = "";
        if (searchEl) searchEl.value = "";
        applyFilters(false);
      }
    });

    // Compiler-style modal inspector
    let modalBackdrop = null;
    let currentIdx = -1;

    function closeModal() {
      if (modalBackdrop && modalBackdrop.parentNode) {
        modalBackdrop.parentNode.removeChild(modalBackdrop);
      }
      modalBackdrop = null;
      currentIdx = -1;
      document.documentElement.classList.remove("has-lint-modal");
    }

    function openLintInspector(postIdx) {
      const post = lintPosts[postIdx];
      if (!post) return;
      currentIdx = postIdx;
      const visible = getVisibleRowIndices();
      const pos = visible.indexOf(postIdx);
      const hasPrev = pos > 0;
      const hasNext = pos >= 0 && pos < visible.length - 1;

      if (!modalBackdrop) {
        modalBackdrop = document.createElement("div");
        modalBackdrop.className = "lint-modal-backdrop";
        modalBackdrop.addEventListener("click", function (ev) {
          if (ev.target === modalBackdrop) closeModal();
        });
        document.body.appendChild(modalBackdrop);
        document.documentElement.classList.add("has-lint-modal");
      }

      const countsParts = [];
      if (post.errors) countsParts.push(`<span class="lint-sev-text is-error">${post.errors} ${post.errors === 1 ? "error" : "errors"}</span>`);
      if (post.warnings) countsParts.push(`<span class="lint-sev-text is-warning">${post.warnings} ${post.warnings === 1 ? "warning" : "warnings"}</span>`);
      if (post.infos) countsParts.push(`<span class="lint-sev-text is-info">${post.infos} info</span>`);

      const codeHtml = (post.hunks || [])
        .map(function (row) {
          if (row.gap) {
            return (
              `<div class="lint-code-gap">` +
                `<span class="maint-code-ln" aria-hidden="true">···</span>` +
                `<span class="lint-code-gap-txt">${row.gap} clean ${row.gap === 1 ? "line" : "lines"} omitted</span>` +
              `</div>`
            );
          }
          const diags = row.diags || [];
          const topSev = diags.length ? diags[0].severity : "";
          const lineHtml =
            `<div class="maint-code-line${topSev ? ` is-diag-line is-sev-${escapeHtml(topSev)}` : ""}">` +
              `<span class="maint-code-ln" aria-hidden="true">${escapeHtml(row.n)}</span>` +
              `<span class="maint-code-txt">${renderMultiHighlightedLine(row.t, diags)}</span>` +
            `</div>`;
          const diagsHtml = diags
            .map(function (d) {
              const fixCopyBtn = d.fix_snippet
                ? `<button type="button" class="lint-inline-copy" data-copy="${escapeHtml(d.fix_snippet)}" title="Copy ${escapeHtml(d.fix_snippet)}">Copy snippet</button>`
                : "";
              const fixRow = d.fix
                ? `<div class="lint-diag-fix"><span class="lint-diag-fix-lbl">fix:</span> ${renderInlineCode(d.fix)} ${fixCopyBtn}</div>`
                : "";
              return (
                `<div class="lint-diag-callout is-sev-${escapeHtml(d.severity)}">` +
                  `<div class="lint-diag-main">` +
                    `<span class="lint-diag-tag is-${escapeHtml(d.severity)}">${escapeHtml(d.severity)}[${escapeHtml(d.rule)}]</span> ` +
                    `<span class="lint-diag-msg">${renderInlineCode(d.message)}</span>` +
                  `</div>` +
                  fixRow +
                `</div>`
              );
            })
            .join("");
          return lineHtml + diagsHtml;
        })
        .join("");

      modalBackdrop.innerHTML =
        `<div class="lint-modal" role="dialog" aria-modal="true" aria-label="Lint diagnostics for ${escapeHtml(post.title)}">` +
          `<div class="lint-modal-head">` +
            `<div class="lint-modal-title-wrap">` +
              `<div class="lint-modal-title-row">` +
                `<a class="lint-modal-post-link" href="${escapeHtml(post.url)}">${escapeHtml(post.title)}</a>` +
                `<span class="lint-modal-date">${escapeHtml(post.date)}</span>` +
                `<span class="lint-modal-counts">${countsParts.join(" · ")}</span>` +
              `</div>` +
              `<code class="maint-popover-file" title="${escapeHtml(post.file)}">${escapeHtml(post.file)}</code>` +
            `</div>` +
            `<div class="lint-modal-controls">` +
              `<span class="lint-modal-pos" title="Position in filtered list">${pos >= 0 ? `${pos + 1} / ${visible.length}` : ""}</span>` +
              `<button type="button" class="maint-popover-copy" data-lint-step="-1" ${hasPrev ? "" : "disabled"} title="Previous post (← or k)">&larr; Prev</button>` +
              `<button type="button" class="maint-popover-copy" data-lint-step="1" ${hasNext ? "" : "disabled"} title="Next post (→ or j)">Next &rarr;</button>` +
              `<button type="button" class="maint-popover-close" data-lint-close aria-label="Close">&times;</button>` +
            `</div>` +
          `</div>` +
          `<div class="lint-modal-toolbar">` +
            `<button type="button" class="maint-popover-copy" data-copy="${escapeHtml(post.file)}">Copy path</button>` +
            `<button type="button" class="maint-popover-copy" data-copy="${escapeHtml(post.ignore_snippet)}" title="${escapeHtml(post.ignore_snippet)}">Copy ignore snippet</button>` +
            `<span class="lint-modal-kbd-hint">Keys: <code>←</code>/<code>→</code> or <code>j</code>/<code>k</code> to step · <code>Esc</code> to close</span>` +
          `</div>` +
          `<div class="lint-modal-body">` +
            `<div class="maint-code lint-code" role="region" aria-label="Annotated source excerpt">${codeHtml}</div>` +
          `</div>` +
        `</div>`;

      modalBackdrop.querySelectorAll("[data-copy]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          copyText(btn.dataset.copy, btn, "Copied");
        });
      });
      const closeBtn = modalBackdrop.querySelector("[data-lint-close]");
      if (closeBtn) closeBtn.addEventListener("click", closeModal);
      modalBackdrop.querySelectorAll("[data-lint-step]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          const delta = Number(btn.dataset.lintStep) || 0;
          const nextPos = pos + delta;
          if (nextPos >= 0 && nextPos < visible.length) {
            openLintInspector(visible[nextPos]);
          }
        });
      });
    }

    table.addEventListener("click", function (ev) {
      const btn = ev.target.closest("[data-lint-open]");
      if (btn) {
        openLintInspector(Number(btn.dataset.lintOpen));
        return;
      }
      // Clicking a rule chip filters to that rule
      const chip = ev.target.closest("[data-rule-chip]");
      if (chip) {
        const r = chip.dataset.ruleChip;
        if (selectedRules.size === 1 && selectedRules.has(r)) selectedRules.clear();
        else {
          selectedRules.clear();
          selectedRules.add(r);
        }
        applyFilters(true);
      }
    });

    document.addEventListener("keydown", function (ev) {
      if (!modalBackdrop) return;
      if (ev.key === "Escape") {
        closeModal();
      } else if (ev.key === "ArrowRight" || ev.key === "j") {
        const visible = getVisibleRowIndices();
        const pos = visible.indexOf(currentIdx);
        if (pos >= 0 && pos < visible.length - 1) openLintInspector(visible[pos + 1]);
      } else if (ev.key === "ArrowLeft" || ev.key === "k") {
        const visible = getVisibleRowIndices();
        const pos = visible.indexOf(currentIdx);
        if (pos > 0) openLintInspector(visible[pos - 1]);
      }
    });

    applyFilters(false);
    window.WalksMaintenance.openLintInspector = openLintInspector;

    const initPost = (initHashParams && initHashParams.get("post")) || new URLSearchParams(window.location.search).get("post");
    if (initPost) {
      const targetIdx = lintPosts.findIndex(function (p) {
        return p.file === initPost || p.url === initPost;
      });
      if (targetIdx >= 0) {
        const targetRow = tbody.querySelector('tr[data-lint-idx="' + targetIdx + '"]');
        if (targetRow) {
          targetRow.classList.add("lint-row-highlight");
          targetRow.scrollIntoView({ block: "center" });
        }
        openLintInspector(targetIdx);
      }
    }
  }

  document.addEventListener("DOMContentLoaded", initSiteLint);

  window.WalksMaintenance = {
    showSourcePopover: showSourcePopover,
    closePopover: closePopover,
  };
})();
