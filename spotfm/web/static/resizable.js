// Drag-resizable columns for tables with class "resizable".
// Each header cell (except the last) gets a drag handle on its right edge.
// Widths persist per page in localStorage.
(function () {
  var MIN_WIDTH = 40;

  function storageKey(table, colIdx) {
    return "resizable:" + location.pathname + ":" + (table.id || "table") + ":" + colIdx;
  }

  function restoreWidths(table) {
    var ths = table.querySelectorAll("thead th");
    ths.forEach(function (th, i) {
      var w = localStorage.getItem(storageKey(table, i));
      if (w) th.style.width = w;
    });
  }

  function makeHandle(th, table, colIdx) {
    var handle = document.createElement("span");
    handle.className = "col-resize-handle";
    handle.title = "Drag to resize column";
    handle.addEventListener("mousedown", function (e) {
      e.preventDefault();
      e.stopPropagation();
      var startX = e.clientX;
      var startWidth = th.getBoundingClientRect().width;

      function onMove(ev) {
        var w = Math.max(MIN_WIDTH, startWidth + ev.clientX - startX);
        th.style.width = w + "px";
      }

      function onUp() {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
        localStorage.setItem(storageKey(table, colIdx), th.style.width);
      }

      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
    });
    th.appendChild(handle);
  }

  function init() {
    document.querySelectorAll("table.resizable").forEach(function (table) {
      var ths = table.querySelectorAll("thead th");
      ths.forEach(function (th, i) {
        th.style.position = "relative";
        if (i < ths.length - 1) makeHandle(th, table, i);
      });
      restoreWidths(table);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
