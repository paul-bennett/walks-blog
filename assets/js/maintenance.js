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

  window.WalksMaintenance = {
    showSourcePopover: showSourcePopover,
    closePopover: closePopover,
  };
})();
