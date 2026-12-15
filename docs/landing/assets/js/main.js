(function () {
  // Per-leaf content for the Self-deploy panel. Keep these short — for
  // the long story, link to /docs/getting-started.
  const SELF_DEPLOY = {
    docker: {
      icon: "i-container",
      title: "Docker (recommended)",
      summary:
        "Download the latest release bundle: compose files, configuration template and helper scripts. Fastest path if Docker is already running on the host.",
      prereq: "Docker + Docker Compose",
      // Always the latest release. The ghcr.io image itself needs a registry
      // login, so the install guide covers how to get it.
      command:
        "curl -fsSLO https://github.com/sdsc-ordes/open-pulse/releases/latest/download/open-pulse-stack.tar.gz\ntar -xzf open-pulse-stack.tar.gz && cd open-pulse",
      followUp: "Then get the image, configure and start the stack:",
      link: { label: "install guide", href: "https://github.com/sdsc-ordes/open-pulse/blob/main/INSTALL.md" },
    },
    pip: {
      icon: "i-package",
      title: "pip — install the Python package",
      summary:
        "Install the Open Pulse CLI on your host. Best for embedding it in existing Python tooling or for development against an external stack.",
      prereq: "Python ≥ 3.11",
      command: "pip install 'open-pulse-science[hub]'",
      followUp: "Then `open-pulse --help` to see the available command groups.",
    },
    source: {
      icon: "i-code",
      title: "Build from source",
      summary:
        "Clone the repo and build the image locally. Pick this for development, custom forks, or pre-release changes from the develop branch.",
      prereq: "git + Docker",
      command:
        "git clone https://github.com/sdsc-ordes/open-pulse && \\\n  cd open-pulse && \\\n  docker build -f tools/images/Dockerfile-open-pulse -t open-pulse:local .",
      followUp: "Then `echo OPEN_PULSE_IMAGE=open-pulse:local >> infra/.env` and bring the stack up.",
    },
  };

  function escapeHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c];
    });
  }

  // Render markdown-ish inline backticks → <code>
  function withInlineCode(s) {
    return escapeHtml(s).replace(/`([^`]+)`/g, function (_, c) {
      return '<code>' + c + '</code>';
    });
  }

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "absolute";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, text.length);
    let copied = false;
    try { copied = document.execCommand("copy"); } catch (_) { copied = false; }
    document.body.removeChild(ta);
    return copied;
  }

  function flashCopyState(button, ok) {
    button.classList.remove("is-copied", "is-failed");
    void button.offsetWidth;
    button.classList.add(ok ? "is-copied" : "is-failed");
    button.textContent = ok ? "Copied" : "Failed";
    setTimeout(function () {
      button.classList.remove("is-copied", "is-failed");
      button.textContent = "Copy";
    }, 1250);
  }

  function panelHtml(key) {
    const info = SELF_DEPLOY[key];
    const link = info.link
      ? ' <a href="' + escapeHtml(info.link.href) + '" target="_blank" rel="noopener noreferrer">' + escapeHtml(info.link.label) + '</a>'
      : '';
    return [
      '<div class="leaf-detail" role="tabpanel" id="method-panel-' + key + '" aria-labelledby="method-tab-' + key + '" data-leaf="' + key + '">',
        '<p class="leaf-detail__summary">' + withInlineCode(info.summary) + '</p>',
        '<p class="leaf-detail__prereq">Requires ' + withInlineCode(info.prereq) + '</p>',
        '<div class="leaf-detail__cmd">',
          '<pre><code>' + escapeHtml(info.command) + '</code></pre>',
          '<button type="button" class="copy-btn" aria-label="Copy install command">Copy</button>',
        '</div>',
        '<p class="leaf-detail__followup">' + withInlineCode(info.followUp) + link + '</p>',
      '</div>'
    ].join("");
  }

  // All panels are rendered at once and share one grid cell (landing.css), so
  // the card is always as tall as the longest one and never jumps on switch.
  function renderPanels() {
    const body = document.getElementById("self-deploy-body");
    if (!body) return;
    body.innerHTML = Object.keys(SELF_DEPLOY).map(panelHtml).join("");
    body.querySelectorAll(".leaf-detail").forEach(function (panel) {
      const button = panel.querySelector(".copy-btn");
      button.addEventListener("click", async function () {
        let ok = false;
        try { ok = await copyText(panel.querySelector("pre code").textContent); } catch (_) { ok = false; }
        flashCopyState(button, ok);
      });
    });
  }

  function selectMethod(key) {
    document.querySelectorAll("#self-deploy .method-tab").forEach(function (tab) {
      const active = tab.dataset.leaf === key;
      tab.classList.toggle("is-active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll("#self-deploy-body .leaf-detail").forEach(function (panel) {
      panel.classList.toggle("is-active", panel.dataset.leaf === key);
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    renderPanels();
    document.querySelectorAll("#self-deploy .method-tab").forEach(function (tab) {
      tab.id = "method-tab-" + tab.dataset.leaf;
      tab.setAttribute("aria-controls", "method-panel-" + tab.dataset.leaf);
      tab.addEventListener("click", function () { selectMethod(tab.dataset.leaf); });
    });
    selectMethod("docker");
  });
})();
