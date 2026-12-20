/* Scoped full-window image lightbox for walks-blog.
 * Clicking any photo inside a post opens a full-resolution lightbox that cycles
 * only through images belonging to that same post (stopping at post boundaries). */
(function () {
  "use strict";

  const IMAGE_HREF_RE = /\.(jpe?g|png|webp|gif|avif)(\?[^#]*)?(#.*)?$/i;

  function collectPostImages(article) {
    const body = article.querySelector(".post-body") || article;
    const imgs = Array.from(body.querySelectorAll("img")).filter(function (img) {
      if (img.closest(".walk-map, .elevation-chart, .leaflet-container, .no-lightbox")) return false;
      if (img.hasAttribute("data-no-lightbox")) return false;
      return true;
    });
    return imgs.map(function (img) {
      const link = img.closest("a[href]");
      const linkHref = link ? link.getAttribute("href") || "" : "";
      const isImageLink = link && IMAGE_HREF_RE.test(linkHref);
      const fullSrc = isImageLink ? link.href : (img.dataset.full || img.currentSrc || img.src);
      const fig = img.closest("figure");
      const figcap = fig ? fig.querySelector("figcaption") : null;
      const caption = (figcap ? figcap.textContent : (img.alt || img.title || "")).trim();
      return { img, link: isImageLink ? link : null, fullSrc, caption };
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    const articles = document.querySelectorAll("article.post-single, article.post-card");
    if (!articles.length) return;

    let overlay = null;
    let imgEl = null;
    let capEl = null;
    let countEl = null;
    let origLink = null;
    let prevBtn = null;
    let nextBtn = null;
    let closeBtn = null;

    let activeItems = [];
    let activeIdx = 0;
    let lastFocus = null;
    let touchStartX = null;

    function ensureOverlay() {
      if (overlay) return;
      overlay = document.createElement("div");
      overlay.className = "post-lightbox";
      overlay.setAttribute("role", "dialog");
      overlay.setAttribute("aria-modal", "true");
      overlay.setAttribute("aria-label", "Image viewer");
      overlay.hidden = true;
      overlay.innerHTML =
        '<div class="post-lightbox-topbar">' +
          '<span class="post-lightbox-counter"></span>' +
          '<div class="post-lightbox-actions">' +
            '<a class="post-lightbox-orig" target="_blank" rel="noopener" title="Open full image in new tab">Full size &#8599;</a>' +
            '<button type="button" class="post-lightbox-close" aria-label="Close image viewer (Esc)" title="Close (Esc)">&times;</button>' +
          '</div>' +
        '</div>' +
        '<div class="post-lightbox-stage">' +
          '<button type="button" class="post-lightbox-nav post-lightbox-prev" aria-label="Previous image in post" title="Previous (&larr;)">&#8249;</button>' +
          '<figure class="post-lightbox-figure">' +
            '<img class="post-lightbox-img" alt="">' +
            '<figcaption class="post-lightbox-caption"></figcaption>' +
          '</figure>' +
          '<button type="button" class="post-lightbox-nav post-lightbox-next" aria-label="Next image in post" title="Next (&rarr;)">&#8250;</button>' +
        '</div>';
      document.body.appendChild(overlay);

      imgEl = overlay.querySelector(".post-lightbox-img");
      capEl = overlay.querySelector(".post-lightbox-caption");
      countEl = overlay.querySelector(".post-lightbox-counter");
      origLink = overlay.querySelector(".post-lightbox-orig");
      prevBtn = overlay.querySelector(".post-lightbox-prev");
      nextBtn = overlay.querySelector(".post-lightbox-next");
      closeBtn = overlay.querySelector(".post-lightbox-close");

      closeBtn.addEventListener("click", close);
      prevBtn.addEventListener("click", function () { step(-1); });
      nextBtn.addEventListener("click", function () { step(1); });

      overlay.addEventListener("click", function (ev) {
        if (ev.target === overlay || ev.target.classList.contains("post-lightbox-stage")) {
          close();
        }
      });

      overlay.addEventListener("touchstart", function (ev) {
        if (ev.touches.length === 1) touchStartX = ev.touches[0].clientX;
      }, { passive: true });
      overlay.addEventListener("touchend", function (ev) {
        if (touchStartX == null || ev.changedTouches.length !== 1) return;
        const dx = ev.changedTouches[0].clientX - touchStartX;
        touchStartX = null;
        if (Math.abs(dx) > 45) step(dx < 0 ? 1 : -1);
      }, { passive: true });
    }

    function render() {
      const item = activeItems[activeIdx];
      if (!item) return;
      imgEl.src = item.fullSrc;
      imgEl.alt = item.caption || "";
      capEl.textContent = item.caption;
      capEl.hidden = !item.caption;
      origLink.href = item.fullSrc;

      const multi = activeItems.length > 1;
      countEl.textContent = multi ? `${activeIdx + 1} / ${activeItems.length}` : "";
      prevBtn.hidden = !multi;
      nextBtn.hidden = !multi;
      // Stop cleanly at post boundaries (do not wrap or bleed into other posts)
      prevBtn.disabled = activeIdx <= 0;
      nextBtn.disabled = activeIdx >= activeItems.length - 1;
    }

    function step(delta) {
      const next = activeIdx + delta;
      if (next < 0 || next >= activeItems.length) return;
      activeIdx = next;
      render();
    }

    function onKeyDown(ev) {
      if (ev.key === "Escape") {
        ev.preventDefault();
        close();
      } else if (ev.key === "ArrowLeft") {
        ev.preventDefault();
        step(-1);
      } else if (ev.key === "ArrowRight") {
        ev.preventDefault();
        step(1);
      }
    }

    function open(items, idx, trigger) {
      ensureOverlay();
      activeItems = items;
      activeIdx = idx;
      lastFocus = trigger || document.activeElement;
      render();
      overlay.hidden = false;
      document.documentElement.classList.add("has-fullscreen-map");
      document.addEventListener("keydown", onKeyDown);
      requestAnimationFrame(function () {
        if (closeBtn && overlay && !overlay.hidden) closeBtn.focus();
      });
    }

    function close() {
      if (!overlay || overlay.hidden) return;
      overlay.hidden = true;
      imgEl.removeAttribute("src");
      document.documentElement.classList.remove("has-fullscreen-map");
      document.removeEventListener("keydown", onKeyDown);
      if (lastFocus && typeof lastFocus.focus === "function") {
        lastFocus.focus();
      }
      lastFocus = null;
    }

    articles.forEach(function (article) {
      const items = collectPostImages(article);
      if (!items.length) return;
      items.forEach(function (item, idx) {
        item.img.classList.add("post-img-zoomable");
        const target = item.link || item.img;
        if (!item.link) {
          item.img.setAttribute("tabindex", "0");
          item.img.setAttribute("role", "button");
          item.img.setAttribute("aria-label", item.caption ? `View image: ${item.caption}` : "View full-size image");
          item.img.addEventListener("keydown", function (ev) {
            if (ev.key === "Enter" || ev.key === " ") {
              ev.preventDefault();
              open(items, idx, item.img);
            }
          });
        }
        target.addEventListener("click", function (ev) {
          if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
          ev.preventDefault();
          open(items, idx, target);
        });
      });
    });
  });

  // Keyboard navigation (← / →) for single-post prev/next header links
  document.addEventListener("DOMContentLoaded", function () {
    const prevLink = document.querySelector('a[data-post-nav="prev"]');
    const nextLink = document.querySelector('a[data-post-nav="next"]');
    if (!prevLink && !nextLink) return;

    document.addEventListener("keydown", function (ev) {
      if (ev.defaultPrevented || ev.metaKey || ev.ctrlKey || ev.altKey || ev.shiftKey) return;
      if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") return;
      const t = ev.target;
      if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/i.test(t.tagName))) return;
      const rootEl = document.documentElement;
      if (rootEl.classList.contains("has-fullscreen-map") || rootEl.classList.contains("has-lint-modal")) return;
      if (document.querySelector(".post-lightbox:not([hidden])")) return;

      const link = ev.key === "ArrowLeft" ? prevLink : nextLink;
      if (link && link.href) {
        ev.preventDefault();
        window.location.href = link.href;
      }
    });
  });

  // Stack .walk-nav into [prev | next] / [centred trail badge] whenever 1-line layout would overflow
  document.addEventListener("DOMContentLoaded", function () {
    const navs = document.querySelectorAll(".walk-nav");
    if (!navs.length) return;

    function measureSingleLine(nav) {
      const prev = nav.querySelector(".walk-nav-prev");
      const badge = nav.querySelector(".walk-stage-badge");
      const next = nav.querySelector(".walk-nav-next");
      if (!prev || !badge || !next) return 0;
      const wasStacked = nav.classList.contains("is-stacked");
      nav.classList.remove("is-stacked");
      const origCols = nav.style.gridTemplateColumns;
      const origAreas = nav.style.gridTemplateAreas;
      const origPrevWS = prev.style.whiteSpace;
      const origBadgeWS = badge.style.whiteSpace;
      const origBadgeDisp = badge.style.display;
      const origNextWS = next.style.whiteSpace;
      nav.style.gridTemplateColumns = "max-content max-content max-content";
      nav.style.gridTemplateAreas = '"prev badge next"';
      prev.style.whiteSpace = "nowrap";
      badge.style.display = "block";
      badge.style.whiteSpace = "nowrap";
      next.style.whiteSpace = "nowrap";
      const needed = Math.ceil(
        prev.getBoundingClientRect().width +
        badge.getBoundingClientRect().width +
        next.getBoundingClientRect().width +
        28
      );
      nav.style.gridTemplateColumns = origCols;
      nav.style.gridTemplateAreas = origAreas;
      prev.style.whiteSpace = origPrevWS;
      badge.style.whiteSpace = origBadgeWS;
      badge.style.display = origBadgeDisp;
      next.style.whiteSpace = origNextWS;
      if (wasStacked) nav.classList.add("is-stacked");
      return needed;
    }

    navs.forEach(function (nav) {
      let needed = measureSingleLine(nav);
      function update() {
        const avail = nav.clientWidth;
        if (!avail) return;
        if (!needed) needed = measureSingleLine(nav);
        nav.classList.toggle("is-stacked", needed > avail);
      }
      update();
      if (typeof ResizeObserver !== "undefined") {
        new ResizeObserver(update).observe(nav);
      } else {
        window.addEventListener("resize", update);
      }
    });
  });
})();
