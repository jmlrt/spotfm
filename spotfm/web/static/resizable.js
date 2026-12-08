// Drag-resizable columns, applied automatically to every table on the page
// (including tables on future pages — no opt-in needed).
//
// Behavior:
// - Each header cell except the last gets a resize handle (focusable button,
//   role="separator") on its right edge: pointer drag or ArrowLeft/ArrowRight.
// - Tables keep content-based auto layout until the first resize; the resize
//   then snapshots all column widths and switches to table-layout: fixed, so
//   only the resized column changes. The table's own pixel width is captured
//   and adjusted by the same delta, so shrinking a column shrinks the table
//   instead of redistributing the freed space (Pico sets table width: 100%).
// - Widths are session-only (no persistence): a page reload restores defaults.
// - Minimum column width is MIN_WIDTH; the table is wrapped in a horizontally
//   scrollable container. Clicks on the handle never trigger sorting.
(function () {
  var MIN_WIDTH = 40;
  var KEY_STEP = 10;

  function snapshotWidths(table) {
    var ths = table.querySelectorAll("thead th");
    ths.forEach(function (th) {
      th.style.width = th.getBoundingClientRect().width + "px";
    });
    table.style.tableLayout = "fixed";
    table.style.width = table.getBoundingClientRect().width + "px";
  }

  function ensureFixed(table) {
    if (table.style.tableLayout !== "fixed") snapshotWidths(table);
  }

  function applyWidth(table, th, w) {
    var prev = th.getBoundingClientRect().width;
    th.style.width = w + "px";
    table.style.width = parseFloat(table.style.width) + (w - prev) + "px";
  }

  function makeHandle(th, table) {
    var handle = document.createElement("button");
    handle.type = "button";
    handle.className = "col-resize-handle";
    handle.setAttribute("role", "separator");
    handle.setAttribute("aria-orientation", "vertical");
    handle.setAttribute("aria-label", "Resize column " + th.textContent.trim());
    th.appendChild(handle);

    // A click after a drag would bubble to th[data-col] and trigger sorting
    // (table_sort.js); swallow handle clicks in the capture phase.
    handle.addEventListener(
      "click",
      function (e) {
        e.stopPropagation();
        e.preventDefault();
      },
      true
    );

    handle.addEventListener("pointerdown", function (e) {
      e.preventDefault();
      handle.setPointerCapture(e.pointerId);
      ensureFixed(table);
      var startX = e.clientX;
      var startWidth = th.getBoundingClientRect().width;

      function onMove(ev) {
        applyWidth(table, th, Math.max(MIN_WIDTH, startWidth + (ev.clientX - startX)));
      }
      function onUp() {
        handle.removeEventListener("pointermove", onMove);
        handle.removeEventListener("pointerup", onUp);
        handle.removeEventListener("pointercancel", onUp);
        document.body.classList.remove("dragging");
      }
      handle.addEventListener("pointermove", onMove);
      handle.addEventListener("pointerup", onUp);
      handle.addEventListener("pointercancel", onUp);
      document.body.classList.add("dragging");
    });

    handle.addEventListener("keydown", function (e) {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      ensureFixed(table);
      var delta = e.key === "ArrowRight" ? KEY_STEP : -KEY_STEP;
      applyWidth(table, th, Math.max(MIN_WIDTH, th.getBoundingClientRect().width + delta));
    });
  }

  function init() {
    document.querySelectorAll("table").forEach(function (table) {
      table.classList.add("resizable");
      var wrapper = document.createElement("div");
      wrapper.className = "table-scroll";
      table.parentNode.insertBefore(wrapper, table);
      wrapper.appendChild(table);
      var ths = table.querySelectorAll("thead th");
      ths.forEach(function (th, i) {
        if (i < ths.length - 1) makeHandle(th, table);
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
