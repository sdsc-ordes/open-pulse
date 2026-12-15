(function () {
  // Renders the hosted nodes from data/nodes.json (generated from nodes/*.yaml
  // by scripts/build-nodes.mjs) into the "Use a hosted node" card.
  function escapeHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c];
    });
  }

  function hostFromUrl(url) {
    try { return new URL(url).host; } catch (_) { return url; }
  }

  async function loadNodes() {
    try {
      const resp = await fetch("./data/nodes.json", { cache: "no-cache" });
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      return await resp.json();
    } catch (e) {
      console.error("Could not load nodes.json", e);
      return [];
    }
  }

  function renderNode(node) {
    const status = String(node.status || "live").toLowerCase();
    const name = node.name || "";
    const mark = node.logo
      ? '<img class="node__logo" src="' + escapeHtml(node.logo) + '" alt="' + escapeHtml(name) + '">'
      : '<span class="node__name">' + escapeHtml(name) + '</span>';
    const meta = [node.institution, node.location].filter(Boolean).map(escapeHtml).join(" · ");

    return [
      '<li class="node node--' + escapeHtml(status) + '">',
        '<div class="node__head">',
          mark,
          '<span class="node__status">' + escapeHtml(status.replace(/-/g, " ")) + '</span>',
        '</div>',
        meta ? '<p class="node__meta">' + meta + '</p>' : '',
        node.description ? '<p class="node__desc">' + escapeHtml(node.description) + '</p>' : '',
        node.url
          ? '<a class="btn btn--primary node__cta" href="' + escapeHtml(node.url) + '" target="_blank" rel="noopener noreferrer">' +
              'Open ' + escapeHtml(hostFromUrl(node.url)) +
              '<svg class="icon" aria-hidden="true"><use href="#i-arrow-up-right"/></svg>' +
            '</a>'
          : '',
      '</li>'
    ].join("");
  }

  document.addEventListener("DOMContentLoaded", async function () {
    const list = document.getElementById("nodes-list");
    if (!list) return;
    const nodes = await loadNodes();
    list.innerHTML = nodes.length
      ? nodes.map(renderNode).join("")
      : '<li class="node-list__placeholder">No hosted nodes yet. Be the first.</li>';
  });
})();
