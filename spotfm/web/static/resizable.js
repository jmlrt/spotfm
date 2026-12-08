// Drag-resizable columns, applied automatically to every table on the page
// (including tables on future pages — no opt-in needed).
//
// Behavior:
// - Each header cell except the last gets a drag handle on its right edge.
// - Tables keep content-based auto layout until the first drag; the drag then
//   snapshots all column widths and switches to table-layout: fixed, so only
//   the dragged column changes width.
// - Widths are session-only (no persistence): a page reload restores defaults.
// - Minimum column width is MIN_WIDTH; the table is wrapped in a horizontally
//   scrollable container.
(function () {
  var MIN_WIDTH = 40;

  function snapshotWidths(table) {
    var ths = table.querySelectorAll("thead th");
    ths.forEach(function (th) {
      th.style.width = th.getBoundingClientRect().width + "px";
    });
    table.style.tableLayout = "fixed";
  }

  function makeHandle(th, table) {
    var handle = document.createElement("div");
    handle.className = "col-resize-handle";
    th.appendChild(handle);

    handle.addEventListener("pointerdown", function (e) {
      e.preventDefault();
      handle.setPointerCapture(e.pointerId);
      if (table.style.tableLayout !== "fixed") snapshotWidths(table);
      var startX = e.clientX;
      var startWidth = th.getBoundingClientRect().width;

      function onMove(ev) {
        var w = Math.max(MIN_WIDTH, startWidth + (ev.clientX - startX));
        th.style.width = w + "px";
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
