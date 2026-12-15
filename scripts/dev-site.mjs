#!/usr/bin/env node
// Local preview of the whole website on one port, like the deployed site:
//   http://localhost:8080/        ← docs/landing/ (static, refresh to see edits)
//   http://localhost:8080/docs/   ← Docusaurus dev server (hot reload)
//
// Usage (from the repo root):  node scripts/dev-site.mjs
// Zero dependencies: starts `docusaurus start` in docs/site and proxies every
// request that is not a landing file (incl. the hot-reload websocket) to it.
import { spawn } from "node:child_process";
import { createReadStream, statSync } from "node:fs";
import http from "node:http";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const landing = path.join(root, "docs", "landing");
const PORT = Number(process.env.PORT || 8080);
const DOCS_PORT = Number(process.env.DOCS_PORT || 3000);

const types = {
  ".html": "text/html; charset=utf-8", ".css": "text/css", ".js": "text/javascript",
  ".mjs": "text/javascript", ".json": "application/json", ".svg": "image/svg+xml",
  ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
  ".gif": "image/gif", ".ico": "image/x-icon", ".woff": "font/woff", ".woff2": "font/woff2",
  ".txt": "text/plain", ".xml": "application/xml",
};

const bin = path.join(root, "docs", "site", "node_modules", ".bin", "docusaurus");
const docs = spawn(bin, ["start", "--port", String(DOCS_PORT), "--no-open"], {
  cwd: path.join(root, "docs", "site"),
  stdio: "inherit",
});
docs.on("exit", (code) => process.exit(code ?? 0));
for (const sig of ["SIGINT", "SIGTERM"]) process.on(sig, () => docs.kill(sig));

function landingFile(urlPath) {
  let p = path.join(landing, decodeURIComponent(urlPath.split("?")[0]));
  if (!p.startsWith(landing)) return null;
  try {
    if (statSync(p).isDirectory()) p = path.join(p, "index.html");
    return statSync(p).isFile() ? p : null;
  } catch {
    return null;
  }
}

const server = http.createServer((req, res) => {
  // /docs/* always goes to Docusaurus, even if a same-named landing file appears.
  const file = !req.url.startsWith("/docs") && landingFile(req.url);
  if (file) {
    res.writeHead(200, { "content-type": types[path.extname(file)] || "application/octet-stream" });
    createReadStream(file).pipe(res);
    return;
  }
  const upstream = http.request(
    { port: DOCS_PORT, path: req.url, method: req.method, headers: req.headers },
    (up) => { res.writeHead(up.statusCode, up.headers); up.pipe(res); },
  );
  upstream.on("error", () => {
    res.writeHead(502, { "content-type": "text/plain" });
    res.end("Docusaurus is still starting… refresh in a few seconds.");
  });
  req.pipe(upstream);
});

// Hot-reload websocket → Docusaurus.
server.on("upgrade", (req, socket, head) => {
  const up = net.connect(DOCS_PORT, "localhost", () => {
    up.write(`${req.method} ${req.url} HTTP/1.1\r\n`);
    for (let i = 0; i < req.rawHeaders.length; i += 2) up.write(`${req.rawHeaders[i]}: ${req.rawHeaders[i + 1]}\r\n`);
    up.write("\r\n");
    up.write(head);
    up.pipe(socket).pipe(up);
  });
  up.on("error", () => socket.destroy());
  socket.on("error", () => up.destroy());
});

server.listen(PORT, () => {
  console.log(`\n  Open Pulse site → http://localhost:${PORT}/  (docs at /docs/)\n`);
});
