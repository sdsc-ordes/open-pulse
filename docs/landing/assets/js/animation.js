(function () {
  // Constellation hero: a drifting graph of nodes, stars and "astronauts"
  // drawn on <canvas id="constellation-canvas">, sized to its parent (.hero).
  //
  // Pointer interaction (fine pointers):
  //   · the cursor acts as a node: it links to anything within CURSOR_RADIUS
  //     and gently pulls nearby nodes toward it;
  //   · the node under the cursor lights up, reaches further (HOVER_REACH ×
  //     the usual link distance) and fires pulses along its new edges;
  //   · click / tap sets off a burst of pulses from the nearest node.
  const canvas = document.getElementById("constellation-canvas");
  if (!canvas) {
    return;
  }

  const ctx = canvas.getContext("2d");
  if (!ctx) {
    return;
  }

  const host = canvas.parentElement;
  const copy = host.querySelector(".hero__copy");
  const SIDE_QUERY = window.matchMedia("(min-width: 1025px)");
  const COPY_GAP = 48; // px kept clear between the hero text and the graph

  const MOBILE_QUERY = "(max-width: 1199px), (max-height: 760px), (pointer: coarse)";
  const MOBILE_MIN_FRAME_DELTA = 33;
  const RESIZE_DEBOUNCE_MS = 150;
  const COARSE_POINTER_QUERY = "(pointer: coarse)";
  const mobileQuery = window.matchMedia(MOBILE_QUERY);
  const coarsePointerQuery = window.matchMedia(COARSE_POINTER_QUERY);
  const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
  const faces = ["◔ᴗ◔", "•ᴥ•", "^‿^"];

  const CURSOR_RADIUS = 210;   // cursor → node links
  const PULL_RADIUS = 240;     // nodes inside drift toward the cursor
  const PULL_STRENGTH = 0.35;  // px per frame at the cursor, fading to 0 at PULL_RADIUS
  const HOVER_PICK = 34;       // how close the cursor must be to "hold" a node
  const HOVER_REACH = 1.9;     // link-distance multiplier for the hovered node
  const HOVER_PULSE_MS = 220;  // pulse cadence from the hovered node

  // SDSC blue scale only (no green accent; semantic colours are for status).
  // Idle graph in Blue 8–10; the hovered node and its pulses go white with a
  // Blue 7 glow so the interaction reads clearly on the Primary blue hero.
  const P = {
    star: "211, 216, 240",   // Blue 10
    line: "148, 163, 220",   // Blue 8
    lineHot: "255, 255, 255",
    node: "232, 232, 245",   // Blue 11
    aura: "114, 131, 195",   // Blue 7
    pulse: "181, 192, 233",  // Blue 9
    pulseHot: "255, 255, 255",
    text: "243, 242, 247"    // Blue 12
  };

  let isMobile = mobileQuery.matches;
  let isCoarsePointer = coarsePointerQuery.matches;
  let reducedMotion = motionQuery.matches;
  let inView = true;

  let width = 0;
  let height = 0;
  let graphLeft = 0; // the graph stays right of this x (0 on small screens)
  let rafId = 0;
  let lastPulseAt = 0;
  let lastHoverPulseAt = 0;
  let lastFrameAt = 0;
  let resizeTimeoutId = 0;

  const stars = [];
  const graphNodes = [];
  const astronauts = [];
  const pulses = [];
  let pairCache = [];

  const pointer = { x: 0, y: 0, active: false };
  let hovered = null;

  function getProfile() {
    if (!isMobile) {
      return {
        starMin: 140,
        starMax: 300,
        starDivisor: 6500,
        nodeMin: 18,
        nodeMax: 46,
        nodeDivisor: 42000,
        astronautMin: 4,
        astronautMax: 9,
        astronautDivisor: 190000,
        pulseIntervalMs: 520,
        pulseChance: 0.16,
        pulseSpeedMin: 0.018,
        pulseSpeedMax: 0.034
      };
    }

    return {
      starMin: 70,
      starMax: 150,
      starDivisor: 9000,
      nodeMin: 14,
      nodeMax: 24,
      nodeDivisor: 60000,
      astronautMin: 2,
      astronautMax: 4,
      astronautDivisor: 260000,
      pulseIntervalMs: 900,
      pulseChance: 0.1,
      pulseSpeedMin: 0.016,
      pulseSpeedMax: 0.028
    };
  }

  function rand(min, max) {
    return Math.random() * (max - min) + min;
  }

  function linkThreshold() {
    return Math.min(260, Math.max(150, width * 0.18));
  }

  function resizeCanvas() {
    const rect = canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    width = Math.max(1, rect.width);
    height = Math.max(1, rect.height);
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    // On wide screens the text has the left side to itself; on small ones the
    // graph runs behind it, faded in landing.css.
    graphLeft = copy && SIDE_QUERY.matches
      ? Math.min(width * 0.7, copy.getBoundingClientRect().right - rect.left + COPY_GAP)
      : 0;
  }

  function createStar() {
    const radius = rand(0.5, 1.9);
    return {
      x: rand(0, width),
      y: rand(0, height),
      r: radius,
      baseR: radius,
      alpha: rand(0.3, 0.85),
      drift: rand(0.002, 0.011),
      direction: Math.random() > 0.5 ? 1 : -1,
      spark: 0
    };
  }

  function createNode() {
    return {
      x: rand(graphLeft, width),
      y: rand(0, height),
      vx: rand(-0.16, 0.16),
      vy: rand(-0.16, 0.16),
      radius: rand(2.2, 4.4),
      glow: 0
    };
  }

  function createAstronaut(face) {
    return {
      face: face,
      x: rand(graphLeft + (width - graphLeft) * 0.1, width - (width - graphLeft) * 0.1),
      y: rand(height * 0.1, height * 0.9),
      vx: rand(-0.06, 0.06),
      vy: rand(-0.06, 0.06),
      radius: rand(17, 23),
      phase: rand(0, Math.PI * 2),
      beam: null,
      cooldown: Math.floor(rand(35, 120)),
      glow: 0,
      isAstronaut: true
    };
  }

  function initializeScene() {
    const profile = getProfile();
    const area = width * height;
    const graphArea = (width - graphLeft) * height;
    const clamp = function (min, max, v) { return Math.max(min, Math.min(max, Math.round(v))); };

    stars.length = 0;
    graphNodes.length = 0;
    astronauts.length = 0;
    pulses.length = 0;
    pairCache = [];
    hovered = null;

    const starCount = clamp(profile.starMin, profile.starMax, area / profile.starDivisor);
    const nodeCount = clamp(profile.nodeMin, profile.nodeMax, graphArea / profile.nodeDivisor);
    const astronautCount = clamp(profile.astronautMin, profile.astronautMax, graphArea / profile.astronautDivisor);

    for (let i = 0; i < starCount; i += 1) stars.push(createStar());
    for (let i = 0; i < nodeCount; i += 1) graphNodes.push(createNode());
    for (let i = 0; i < astronautCount; i += 1) astronauts.push(createAstronaut(faces[i % faces.length]));
  }

  function allNodes() {
    return graphNodes.concat(astronauts);
  }

  function clampBounce(node, margin) {
    const left = graphLeft + margin;
    if (node.x <= left || node.x >= width - margin) {
      node.vx *= -1;
      node.x = Math.min(width - margin, Math.max(left, node.x));
    }
    if (node.y <= margin || node.y >= height - margin) {
      node.vy *= -1;
      node.y = Math.min(height - margin, Math.max(margin, node.y));
    }
  }

  function pickTargetStar(astronaut) {
    if (stars.length === 0) return null;
    let target = null;
    let best = Infinity;
    const attempts = Math.min(18, stars.length);
    for (let i = 0; i < attempts; i += 1) {
      const candidate = stars[Math.floor(Math.random() * stars.length)];
      const d = Math.hypot(astronaut.x - candidate.x, astronaut.y - candidate.y);
      if (d < best) {
        best = d;
        target = candidate;
      }
    }
    return target;
  }

  function nearestNode(x, y, maxDist) {
    let best = null;
    let bestD = maxDist;
    allNodes().forEach(function (n) {
      const d = Math.hypot(n.x - x, n.y - y) - (n.isAstronaut ? n.radius * 0.6 : 0);
      if (d < bestD) {
        bestD = d;
        best = n;
      }
    });
    return best;
  }

  function neighboursOf(node, reach) {
    return allNodes().filter(function (n) {
      return n !== node && Math.hypot(n.x - node.x, n.y - node.y) < reach;
    });
  }

  function firePulse(from, to, speed) {
    pulses.push({ from: from, to: to, progress: 0, speed: speed || rand(0.03, 0.05), hot: true });
  }

  function burstFrom(node) {
    if (!node) return;
    node.glow = 1;
    neighboursOf(node, linkThreshold() * HOVER_REACH).forEach(function (n) {
      firePulse(node, n, rand(0.025, 0.045));
    });
    stars.forEach(function (s) {
      if (Math.hypot(s.x - node.x, s.y - node.y) < 160) {
        s.spark = Math.min(1, s.spark + rand(0.5, 1));
      }
    });
  }

  function updateScene() {
    const profile = getProfile();
    const now = performance.now();

    stars.forEach(function (star) {
      star.alpha += star.drift * star.direction;
      if (star.alpha > 0.9 || star.alpha < 0.22) star.direction *= -1;
      star.spark *= 0.92;
      if (star.spark < 0.01) star.spark = 0;
      star.r += (star.baseR - star.r) * 0.055;
    });

    graphNodes.forEach(function (node) {
      node.x += node.vx;
      node.y += node.vy;
      clampBounce(node, 4);
    });

    astronauts.forEach(function (astronaut) {
      astronaut.phase += 0.01;
      astronaut.x += astronaut.vx + Math.sin(astronaut.phase) * 0.03;
      astronaut.y += astronaut.vy + Math.cos(astronaut.phase) * 0.025;
      clampBounce(astronaut, astronaut.radius + 3);

      astronaut.cooldown -= 1;
      if (!astronaut.beam && astronaut.cooldown <= 0) {
        const target = pickTargetStar(astronaut);
        if (target) {
          astronaut.beam = { target: target, progress: 0, speed: rand(0.024, 0.042) };
          astronaut.cooldown = Math.floor(rand(75, 155));
        }
      }
      if (astronaut.beam) {
        astronaut.beam.progress += astronaut.beam.speed;
        if (astronaut.beam.progress >= 1) {
          astronaut.beam.target.spark = Math.min(1, astronaut.beam.target.spark + rand(0.72, 1));
          astronaut.beam.target.alpha = Math.min(0.95, astronaut.beam.target.alpha + 0.18);
          astronaut.beam.target.r = Math.min(2.6, astronaut.beam.target.r + rand(0.08, 0.25));
          astronaut.beam = null;
        }
      }
    });

    // Pointer: gentle pull, hover pick, hover pulses.
    if (pointer.active) {
      allNodes().forEach(function (n) {
        const dx = pointer.x - n.x;
        const dy = pointer.y - n.y;
        const d = Math.hypot(dx, dy);
        if (d > 24 && d < PULL_RADIUS) {
          const f = PULL_STRENGTH * (1 - d / PULL_RADIUS);
          n.x += (dx / d) * f;
          n.y += (dy / d) * f;
        }
      });

      const next = nearestNode(pointer.x, pointer.y, HOVER_PICK);
      if (next !== hovered) {
        hovered = next;
        lastHoverPulseAt = 0;
      }
      if (hovered && now - lastHoverPulseAt > HOVER_PULSE_MS) {
        const ns = neighboursOf(hovered, linkThreshold() * HOVER_REACH);
        if (ns.length) firePulse(hovered, ns[Math.floor(Math.random() * ns.length)]);
        lastHoverPulseAt = now;
      }
    } else {
      hovered = null;
    }

    allNodes().forEach(function (n) {
      const target = n === hovered ? 1 : 0;
      n.glow += (target - n.glow) * 0.12;
    });

    if (pairCache.length > 0 && now - lastPulseAt > profile.pulseIntervalMs && Math.random() < profile.pulseChance) {
      const pair = pairCache[Math.floor(Math.random() * pairCache.length)];
      pulses.push({
        from: pair[0],
        to: pair[1],
        progress: 0,
        speed: rand(profile.pulseSpeedMin, profile.pulseSpeedMax)
      });
      lastPulseAt = now;
    }

    for (let i = pulses.length - 1; i >= 0; i -= 1) {
      pulses[i].progress += pulses[i].speed;
      if (pulses[i].progress >= 1.02) {
        if (pulses[i].hot && pulses[i].to.glow !== undefined) {
          pulses[i].to.glow = Math.max(pulses[i].to.glow, 0.55);
        }
        pulses.splice(i, 1);
      }
    }
  }

  function drawStars() {
    stars.forEach(function (star) {
      const spark = star.spark || 0;
      const alpha = Math.min(1, star.alpha + spark * 0.55);
      const radius = star.r + spark * 1.7;

      ctx.beginPath();
      ctx.fillStyle = "rgba(" + P.star + "," + alpha.toFixed(3) + ")";
      ctx.arc(star.x, star.y, radius, 0, Math.PI * 2);
      ctx.fill();

      if (spark > 0.06) {
        ctx.beginPath();
        ctx.strokeStyle = "rgba(" + P.pulse + "," + (spark * 0.6).toFixed(3) + ")";
        ctx.lineWidth = 0.8;
        ctx.arc(star.x, star.y, radius + spark * 2.4, 0, Math.PI * 2);
        ctx.stroke();
      }
    });
  }

  function drawConnections() {
    pairCache = [];
    const nodes = allNodes();
    const threshold = linkThreshold();
    const reach = threshold * HOVER_REACH;

    for (let i = 0; i < nodes.length; i += 1) {
      for (let j = i + 1; j < nodes.length; j += 1) {
        const a = nodes[i];
        const b = nodes[j];
        const dist = Math.hypot(a.x - b.x, a.y - b.y);
        const isHot = a === hovered || b === hovered;
        const limit = isHot ? reach : threshold;
        if (dist >= limit) continue;

        if (isHot) {
          const alpha = (1 - dist / reach) * 0.95 * Math.max(a.glow, b.glow) + 0.08;
          ctx.strokeStyle = "rgba(" + P.lineHot + "," + Math.min(1, alpha).toFixed(3) + ")";
          ctx.lineWidth = 1.6;
        } else {
          const alpha = (1 - dist / threshold) * 0.95;
          ctx.strokeStyle = "rgba(" + P.line + "," + alpha.toFixed(3) + ")";
          ctx.lineWidth = 1.25;
        }
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();

        if (dist < threshold * 0.85) pairCache.push([a, b]);
      }
    }
  }

  function drawCursor() {
    if (!pointer.active) return;
    allNodes().forEach(function (n) {
      const d = Math.hypot(n.x - pointer.x, n.y - pointer.y);
      if (d < CURSOR_RADIUS) {
        const alpha = (1 - d / CURSOR_RADIUS) * 0.7;
        ctx.strokeStyle = "rgba(" + P.node + "," + alpha.toFixed(3) + ")";
        ctx.lineWidth = 0.9;
        ctx.setLineDash([3, 4]);
        ctx.beginPath();
        ctx.moveTo(pointer.x, pointer.y);
        ctx.lineTo(n.x, n.y);
        ctx.stroke();
        ctx.setLineDash([]);
      }
    });

    const g = ctx.createRadialGradient(pointer.x, pointer.y, 0, pointer.x, pointer.y, 90);
    g.addColorStop(0, "rgba(" + P.aura + ",0.28)");
    g.addColorStop(1, "rgba(" + P.aura + ",0)");
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.arc(pointer.x, pointer.y, 90, 0, Math.PI * 2);
    ctx.fill();

    ctx.beginPath();
    ctx.fillStyle = "rgba(" + P.node + ",0.9)";
    ctx.arc(pointer.x, pointer.y, 2.6, 0, Math.PI * 2);
    ctx.fill();
  }

  function drawPulses() {
    pulses.forEach(function (pulse) {
      const px = pulse.from.x + (pulse.to.x - pulse.from.x) * pulse.progress;
      const py = pulse.from.y + (pulse.to.y - pulse.from.y) * pulse.progress;
      const alpha = (1 - pulse.progress) * 0.95;

      const c = pulse.hot ? P.pulseHot : P.pulse;
      ctx.strokeStyle = "rgba(" + c + "," + alpha.toFixed(3) + ")";
      ctx.lineWidth = pulse.hot ? 1.8 : 1.4;
      ctx.beginPath();
      ctx.moveTo(pulse.from.x, pulse.from.y);
      ctx.lineTo(px, py);
      ctx.stroke();

      ctx.beginPath();
      ctx.fillStyle = "rgba(" + c + "," + Math.max(0.35, alpha).toFixed(3) + ")";
      ctx.arc(px, py, pulse.hot ? 3 : 2.5, 0, Math.PI * 2);
      ctx.fill();
    });
  }

  function drawAstronautRays() {
    astronauts.forEach(function (astronaut) {
      if (!astronaut.beam) return;
      const target = astronaut.beam.target;
      const progress = astronaut.beam.progress;
      const px = astronaut.x + (target.x - astronaut.x) * progress;
      const py = astronaut.y + (target.y - astronaut.y) * progress;
      const alpha = 0.8 - progress * 0.3;

      ctx.strokeStyle = "rgba(" + P.pulse + "," + alpha.toFixed(3) + ")";
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      ctx.moveTo(astronaut.x, astronaut.y);
      ctx.lineTo(px, py);
      ctx.stroke();

      ctx.beginPath();
      ctx.fillStyle = "rgba(" + P.pulse + ",0.95)";
      ctx.arc(px, py, 2.3, 0, Math.PI * 2);
      ctx.fill();
    });
  }

  function drawGlow(x, y, r, strength) {
    if (strength < 0.02) return;
    const g = ctx.createRadialGradient(x, y, 0, x, y, r);
    g.addColorStop(0, "rgba(" + P.aura + "," + (0.6 * strength).toFixed(3) + ")");
    g.addColorStop(1, "rgba(" + P.aura + ",0)");
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
  }

  function drawNodes() {
    graphNodes.forEach(function (node) {
      drawGlow(node.x, node.y, 26, node.glow);
      ctx.beginPath();
      ctx.fillStyle = "rgba(" + P.node + "," + (0.85 + node.glow * 0.15).toFixed(3) + ")";
      ctx.arc(node.x, node.y, node.radius + node.glow * 2.5, 0, Math.PI * 2);
      ctx.fill();

      if (node.glow > 0.05) {
        ctx.beginPath();
        ctx.strokeStyle = "rgba(" + P.pulseHot + "," + (node.glow * 0.9).toFixed(3) + ")";
        ctx.lineWidth = 1.4;
        ctx.arc(node.x, node.y, node.radius + 5 + node.glow * 3, 0, Math.PI * 2);
        ctx.stroke();
      }
    });
  }

  function drawAstronauts() {
    astronauts.forEach(function (a) {
      drawGlow(a.x, a.y, a.radius * 2.4, a.glow);

      ctx.beginPath();
      ctx.fillStyle = "rgba(" + P.aura + "," + (0.22 + a.glow * 0.2).toFixed(3) + ")";
      ctx.arc(a.x, a.y, a.radius * 1.25, 0, Math.PI * 2);
      ctx.fill();

      ctx.beginPath();
      ctx.fillStyle = "rgba(" + P.node + ",0.16)";
      ctx.arc(a.x, a.y, a.radius, 0, Math.PI * 2);
      ctx.fill();

      ctx.beginPath();
      ctx.strokeStyle = a.glow > 0.05
        ? "rgba(" + P.pulseHot + "," + (0.5 + a.glow * 0.5).toFixed(3) + ")"
        : "rgba(" + P.text + ",0.55)";
      ctx.lineWidth = 1.2;
      ctx.arc(a.x, a.y, a.radius * 0.92, Math.PI * 0.08, Math.PI * 1.92);
      ctx.stroke();

      ctx.beginPath();
      ctx.fillStyle = "rgba(" + P.text + ",0.12)";
      ctx.ellipse(a.x, a.y - a.radius * 0.05, a.radius * 0.56, a.radius * 0.43, 0, 0, Math.PI * 2);
      ctx.fill();

      ctx.beginPath();
      ctx.strokeStyle = "rgba(" + P.text + ",0.35)";
      ctx.lineWidth = 0.75;
      ctx.ellipse(a.x, a.y - a.radius * 0.05, a.radius * 0.56, a.radius * 0.43, 0, 0, Math.PI * 2);
      ctx.stroke();

      ctx.font = "10.5px 'JetBrains Mono', monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = "rgba(" + P.text + ",0.85)";
      ctx.fillText(a.face, a.x, a.y + 0.3);
    });
  }

  function draw() {
    ctx.clearRect(0, 0, width, height);
    drawStars();
    drawConnections();
    drawCursor();
    drawAstronautRays();
    drawPulses();
    drawNodes();
    drawAstronauts();
  }

  function animate(now) {
    const frameNow = typeof now === "number" ? now : performance.now();
    if (isCoarsePointer && frameNow - lastFrameAt < MOBILE_MIN_FRAME_DELTA) {
      rafId = window.requestAnimationFrame(animate);
      return;
    }
    lastFrameAt = frameNow;
    updateScene();
    draw();
    rafId = window.requestAnimationFrame(animate);
  }

  function stopLoop() {
    if (rafId) {
      window.cancelAnimationFrame(rafId);
      rafId = 0;
    }
  }

  function restartLoop() {
    stopLoop();
    if (reducedMotion) {
      draw();
      return;
    }
    if (!inView || document.hidden) return;
    lastFrameAt = 0;
    rafId = window.requestAnimationFrame(animate);
  }

  function handleCanvasResize() {
    const prevW = width;
    const prevH = height;
    resizeCanvas();
    if (Math.abs(prevW - width) > 1 || Math.abs(prevH - height) > 120) {
      initializeScene();
    }
    restartLoop();
  }

  function scheduleResize() {
    if (resizeTimeoutId) window.clearTimeout(resizeTimeoutId);
    resizeTimeoutId = window.setTimeout(function () {
      resizeTimeoutId = 0;
      handleCanvasResize();
    }, RESIZE_DEBOUNCE_MS);
  }

  // ── Pointer ─────────────────────────────────────────
  function toLocal(event) {
    const rect = canvas.getBoundingClientRect();
    pointer.x = event.clientX - rect.left;
    pointer.y = event.clientY - rect.top;
  }

  host.addEventListener("pointermove", function (event) {
    if (event.pointerType !== "mouse" && event.pointerType !== "pen") return;
    toLocal(event);
    pointer.active = true;
    if (reducedMotion) {
      hovered = nearestNode(pointer.x, pointer.y, HOVER_PICK);
      allNodes().forEach(function (n) { n.glow = n === hovered ? 1 : 0; });
      draw();
    }
  }, { passive: true });

  host.addEventListener("pointerleave", function () {
    pointer.active = false;
    if (reducedMotion) {
      hovered = null;
      allNodes().forEach(function (n) { n.glow = 0; });
      draw();
    }
  });

  host.addEventListener("pointerdown", function (event) {
    // Ignore clicks on real UI (buttons, links, inputs).
    if (event.target.closest("a, button, input")) return;
    toLocal(event);
    if (!reducedMotion) burstFrom(nearestNode(pointer.x, pointer.y, Infinity));
  });

  // ── Lifecycle ───────────────────────────────────────
  resizeCanvas();
  initializeScene();
  restartLoop();

  window.addEventListener("resize", scheduleResize, { passive: true });
  if (typeof ResizeObserver === "function") {
    new ResizeObserver(scheduleResize).observe(host);
  }

  // Pause when the hero scrolls out of view.
  if (typeof IntersectionObserver === "function") {
    new IntersectionObserver(function (entries) {
      inView = entries[0].isIntersecting;
      if (inView) restartLoop();
      else stopLoop();
    }).observe(host);
  }

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) stopLoop();
    else restartLoop();
  });

  function onChange(query, fn) {
    if (typeof query.addEventListener === "function") query.addEventListener("change", fn);
    else if (typeof query.addListener === "function") query.addListener(fn);
  }

  onChange(motionQuery, function (event) {
    reducedMotion = event.matches;
    restartLoop();
  });
  onChange(mobileQuery, function (event) {
    if (event.matches === isMobile) return;
    isMobile = event.matches;
    initializeScene();
    restartLoop();
  });
  onChange(coarsePointerQuery, function (event) {
    isCoarsePointer = event.matches;
    restartLoop();
  });
})();
