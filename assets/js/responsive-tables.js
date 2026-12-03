(function () {
  "use strict";

  function headerLabel(cell) {
    var sortLabel = cell.querySelector(".ep-sort__label");
    var clone = cell.cloneNode(true);
    Array.prototype.forEach.call(clone.querySelectorAll(
      "[popover], button[aria-label^='Filter by'], .ep-sort__arrows, svg"
    ), function (node) { node.remove(); });
    var text = sortLabel ? sortLabel.textContent : clone.textContent;
    return String(text || "").replace(/\s+/g, " ").trim() ||
      cell.getAttribute("aria-label") || "Details";
  }

  function applyLabels(table) {
    if (!table.closest(".ep-main") || table.classList.contains("ep-ma__table--single") ||
        !table.tHead || !table.tBodies.length) return;
    var headerRow = table.tHead.rows[0];
    if (!headerRow) return;
    var labels = [];
    Array.prototype.forEach.call(headerRow.cells, function (cell) {
      var label = headerLabel(cell);
      for (var i = 0; i < cell.colSpan; i += 1) labels.push(label);
    });
    Array.prototype.forEach.call(table.tBodies, function (body) {
      Array.prototype.forEach.call(body.rows, function (row) {
        var column = 0;
        Array.prototype.forEach.call(row.cells, function (cell) {
          if (!cell.hasAttribute("data-label")) cell.setAttribute("data-label", labels[column] || "Details");
          for (var i = 0; i < cell.colSpan; i += 1) column += 1;
        });
      });
    });
    table.classList.add("ep-responsive-cards");
    if (table.parentElement) table.parentElement.classList.add("ep-responsive-table-wrap");
  }

  function scan(node) {
    if (!node || node.nodeType !== 1) return;
    if (node.matches("table")) applyLabels(node);
    Array.prototype.forEach.call(node.querySelectorAll("table"), applyLabels);
    var table = node.closest("table");
    if (table) applyLabels(table);
  }

  function start() {
    scan(document.body);
    new MutationObserver(function (mutations) {
      mutations.forEach(function (mutation) {
        Array.prototype.forEach.call(mutation.addedNodes, scan);
      });
    }).observe(document.body, { childList: true, subtree: true });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start, { once: true });
  } else {
    start();
  }
}());
