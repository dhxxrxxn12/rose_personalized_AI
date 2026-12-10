/* Rose Ad Studio player.
   Canvas-rendered product ad with scene sequencing, optional synth bed and
   in-browser video export (MediaRecorder).  Placeholders are replaced by
   ads_tools.py when a project is built. */
(() => {
  "use strict";

  const PLAN = __PLAN__;
  const PRODUCT_SRC = __PRODUCT_SRC__;
  const W = __WIDTH__;
  const H = __HEIGHT__;
  const SLUG = __SLUG__;

  const canvas = document.getElementById("ad-canvas");
  const ctx = canvas.getContext("2d");
  const CANVAS_FILTER = "filter" in ctx;
  canvas.width = W;
  canvas.height = H;

  const stage = document.querySelector(".ad-stage");
  const statusEl = document.getElementById("ad-status");
  const toggleBtn = document.getElementById("ad-toggle");
  const replayBtn = document.getElementById("ad-replay");
  const soundBtn = document.getElementById("ad-sound");
  const recordBtn = document.getElementById("ad-record");
  const saveBtn = document.getElementById("ad-save");

  const DISPLAY = '"Bebas Neue",Impact,"Arial Narrow",sans-serif';
  const BODY = '"Manrope","Inter",system-ui,-apple-system,"Segoe UI",sans-serif';
  const P = PLAN.palette;
  const M = Math.min(W, H);
  const S = Math.round(M * 0.065);
  const vertical = H > W * 1.2;
  const wide = W > H * 1.2;
  const square = !vertical && !wide;
  const REEL = PLAN.style === "reel";
  const up = (text) => String(text || "").toUpperCase();
  const scenes = Array.isArray(PLAN.scenes) && PLAN.scenes.length ? PLAN.scenes : [];
  const CAPTIONS = Array.isArray(PLAN.captions) ? PLAN.captions : [];
  const REEL_CAPTION_LINES = [];
  const CAPTION_STARTS = [];
  const CAPTION_SECONDS = [];
  const REEL_CARDS = Array.isArray(PLAN.cards)
    ? PLAN.cards.map((card) => up(card))
    : [];
  const REEL_HANDLE = String(PLAN.handle || "");
  const REEL_CTA = String(PLAN.cta || "Follow");
  const BLUR_OFFSETS = [-1, -0.5, 0.5, 1];
  const REEL_BLUR_FILTER = "blur(12px)";
  const REEL_VIGNETTE = ctx.createRadialGradient(
    W / 2, H * 0.45, M * 0.20, W / 2, H / 2, Math.max(W, H) * 0.72
  );
  REEL_VIGNETTE.addColorStop(0, "rgba(0,0,0,0)");
  REEL_VIGNETTE.addColorStop(1, "rgba(28,12,4,0.50)");
  const REEL_LOGO_GRADIENT = ctx.createLinearGradient(
    W / 2 - M * 0.105, H * 0.40 - M * 0.105,
    W / 2 + M * 0.105, H * 0.40 + M * 0.105
  );
  REEL_LOGO_GRADIENT.addColorStop(0, P.accent);
  REEL_LOGO_GRADIENT.addColorStop(1, P.bg2);
  const REEL_ACCENT_WASH = rgba(P.accent, 0.13);
  const REEL_BG_WASH = rgba(P.bg, 0.08);
  const REEL_SHADOW = rgba(P.accent, 0.55);
  const REEL_CAPTION_STATE = { item: null, index: -1, local: 0, duration: 1 };
  const starts = [];
  let total = 0;
  for (const scene of scenes) {
    starts.push(total);
    total += Math.max(1.5, Number(scene.seconds) || 3);
  }
  if (!total) total = 12;
  let captionTotal = 0;
  for (const caption of CAPTIONS) {
    CAPTION_STARTS.push(captionTotal);
    const seconds = Math.max(1.2, Math.min(2.2, Number(caption.seconds) || 1.6));
    CAPTION_SECONDS.push(seconds);
    captionTotal += seconds;
    REEL_CAPTION_LINES.push({
      line1: up(caption.line1),
      line2: up(caption.line2)
    });
  }

  // Ambient light particles drifting behind every scene.
  const PARTICLES = [
    { x: 0.10, y: 0.22, r: 2.2, s: 0.55, ph: 0.0 },
    { x: 0.24, y: 0.68, r: 1.6, s: 0.42, ph: 1.3 },
    { x: 0.38, y: 0.16, r: 1.9, s: 0.68, ph: 2.1 },
    { x: 0.52, y: 0.58, r: 2.6, s: 0.36, ph: 0.7 },
    { x: 0.66, y: 0.30, r: 1.5, s: 0.50, ph: 1.9 },
    { x: 0.80, y: 0.70, r: 2.3, s: 0.46, ph: 2.6 },
    { x: 0.90, y: 0.12, r: 1.4, s: 0.60, ph: 1.1 },
    { x: 0.05, y: 0.45, r: 1.2, s: 0.34, ph: 2.9 }
  ];

  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const embed = new URLSearchParams(location.search).get("embed") === "1";

  let product = null;
  let productReady = false;
  let fontsReady = false;
  let playing = !reduceMotion;
  let elapsed = reduceMotion ? Math.min(total * 0.42, 3.2) : 0;
  let anchor = performance.now() - elapsed * 1000;
  let raf = 0;
  let simTime = 0;
  let recording = false;
  let recorder = null;
  let chunks = [];
  let bed = null;
  let soundOn = false;
  let lastLoop = 0;
  let lastVideoUrl = null;
  let lastVideoName = "";
  let lastVideoBytes = 0;
  let lastReelCaption = -1;

  /* ---------------------------------------------------------------- helpers */
  const clamp = (value, min = 0, max = 1) =>
    Math.max(min, Math.min(max, value));
  const lerp = (a, b, t) => a + (b - a) * t;
  const easeOut = (t) => 1 - Math.pow(1 - clamp(t), 3);
  const easeInOut = (t) =>
    t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
  const smooth = (a, b, t) => {
    const x = clamp((t - a) / (b - a));
    return x * x * (3 - 2 * x);
  };

  function hexRgb(hex) {
    const clean = String(hex || "").replace("#", "");
    const value = clean.length === 3
      ? clean.split("").map((c) => c + c).join("")
      : clean;
    const n = parseInt(value || "0", 16);
    return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 };
  }
  function rgba(hex, alpha) {
    const c = hexRgb(hex);
    return "rgba(" + c.r + "," + c.g + "," + c.b + "," + alpha + ")";
  }
  function luminance(hex) {
    const c = hexRgb(hex);
    const channel = (v) => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * channel(c.r) + 0.7152 * channel(c.g) + 0.0722 * channel(c.b);
  }
  function inkFor(hex) {
    return luminance(hex) > 0.48 ? "#081018" : "#ffffff";
  }

  function pathRound(x, y, w, h, r) {
    const radius = Math.min(r, Math.abs(w) / 2, Math.abs(h) / 2);
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.arcTo(x + w, y, x + w, y + h, radius);
    ctx.arcTo(x + w, y + h, x, y + h, radius);
    ctx.arcTo(x, y + h, x, y, radius);
    ctx.arcTo(x, y, x + w, y, radius);
    ctx.closePath();
  }
  function fillRound(x, y, w, h, r, color) {
    pathRound(x, y, w, h, r);
    ctx.fillStyle = color;
    ctx.fill();
  }
  function strokeRound(x, y, w, h, r, color, width) {
    pathRound(x, y, w, h, r);
    ctx.strokeStyle = color;
    ctx.lineWidth = width || 1;
    ctx.stroke();
  }
  function circle(x, y, r, color) {
    ctx.beginPath();
    ctx.arc(x, y, Math.max(0, r), 0, Math.PI * 2);
    ctx.fillStyle = color;
    ctx.fill();
  }

  function setFont(size, weight, family) {
    ctx.font = (weight || 400) + " " + size + "px " + family;
  }
  function track(amount) {
    try { ctx.letterSpacing = amount + "px"; } catch (error) { /* older canvas */ }
  }
  function wrapLines(text, maxWidth, maxLines) {
    const words = String(text || "").split(/\s+/).filter(Boolean);
    const lines = [];
    let line = "";
    for (const word of words) {
      const test = line ? line + " " + word : word;
      if (ctx.measureText(test).width <= maxWidth || !line) {
        line = test;
      } else {
        lines.push(line);
        line = word;
      }
    }
    if (line) lines.push(line);
    return lines.slice(0, maxLines);
  }
  function fitText(text, maxWidth, maxLines, maxSize, minSize, family, weight) {
    let size = Math.round(maxSize);
    const floor = Math.round(minSize);
    while (size > floor) {
      ctx.save();
      setFont(size, weight, family);
      const lines = wrapLines(text, maxWidth, maxLines);
      const fits = lines.length <= maxLines &&
        lines.every((line) => ctx.measureText(line).width <= maxWidth + 1);
      ctx.restore();
      if (fits) return { size, lines };
      size -= Math.max(2, Math.round(maxSize * 0.03));
    }
    ctx.save();
    setFont(floor, weight, family);
    const lines = wrapLines(text, maxWidth, maxLines);
    ctx.restore();
    return { size: floor, lines };
  }
  function drawLines(lines, x, y, size, lineHeight, color, align, weight, family, spacing) {
    ctx.save();
    setFont(size, weight, family);
    track(spacing || 0);
    ctx.fillStyle = color;
    ctx.textAlign = align || "left";
    ctx.textBaseline = "middle";
    (lines || []).forEach((line, index) => {
      ctx.fillText(line, x, y + index * lineHeight);
    });
    ctx.restore();
  }

  /* --------------------------------------------------------------- drawing */
  function glow(x, y, radius, color) {
    const gradient = ctx.createRadialGradient(x, y, 0, x, y, radius);
    gradient.addColorStop(0, color);
    gradient.addColorStop(1, "rgba(0,0,0,0)");
    ctx.save();
    ctx.fillStyle = gradient;
    ctx.fillRect(x - radius, y - radius, radius * 2, radius * 2);
    ctx.restore();
  }

  function drawBackground(time) {
    const base = ctx.createLinearGradient(0, 0, W, H);
    base.addColorStop(0, P.bg);
    base.addColorStop(1, P.bg2);
    ctx.fillStyle = base;
    ctx.fillRect(0, 0, W, H);

    glow(
      W * 0.18 + Math.sin(time * 0.35) * W * 0.05,
      H * 0.20 + Math.cos(time * 0.27) * H * 0.03,
      M * 0.55,
      rgba(P.accent, 0.16)
    );
    glow(
      W * 0.86 + Math.cos(time * 0.24) * W * 0.04,
      H * 0.74 + Math.sin(time * 0.31) * H * 0.03,
      M * 0.48,
      rgba(P.accent, 0.10)
    );

    ctx.save();
    ctx.globalAlpha = 0.045;
    ctx.strokeStyle = P.text;
    ctx.lineWidth = Math.max(1, M * 0.0012);
    const drift = (time * 26) % H;
    for (let x = -H; x < W + H; x += M * 0.11) {
      ctx.beginPath();
      ctx.moveTo(((x + drift) % (W + H * 0.45)), 0);
      ctx.lineTo(((x + drift) % (W + H * 0.45)) + H * 0.45, H);
      ctx.stroke();
    }
    ctx.restore();

    for (const part of PARTICLES) {
      const px = (part.x * W + Math.sin(time * part.s + part.ph) * W * 0.07) % W;
      const py = (part.y * H - Math.cos(time * part.s * 0.6 + part.ph) * H * 0.07 + H) % H;
      ctx.globalAlpha = 0.04 + 0.07 * (0.5 + 0.5 * Math.sin(time * part.s * 1.3 + part.ph));
      ctx.fillStyle = P.accent;
      ctx.beginPath();
      ctx.arc(px, py, part.r, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = 1;

    // Slow diagonal sheen sweeping across the stage.
    const sheen = ctx.createLinearGradient(0, -H, W, H * 0.6);
    sheen.addColorStop(0, "rgba(0,0,0,0)");
    sheen.addColorStop(0.5, rgba(P.accent, 0.05));
    sheen.addColorStop(1, "rgba(0,0,0,0)");
    ctx.save();
    ctx.globalAlpha = 0.6;
    ctx.translate(Math.sin(time * 0.4) * W * 0.08, 0);
    ctx.fillStyle = sheen;
    ctx.fillRect(-W, 0, W * 2, H);
    ctx.restore();

    const vignette = ctx.createRadialGradient(
      W / 2, H / 2, M * 0.25, W / 2, H / 2, Math.max(W, H) * 0.72
    );
    vignette.addColorStop(0, "rgba(0,0,0,0)");
    vignette.addColorStop(1, "rgba(0,0,0,0.52)");
    ctx.fillStyle = vignette;
    ctx.fillRect(0, 0, W, H);
  }

  function coverImage(x, y, w, h, zoom, focus) {
    if (!productReady || !product) {
      const fallback = ctx.createLinearGradient(x, y, x + w, y + h);
      fallback.addColorStop(0, rgba(P.accent, 0.28));
      fallback.addColorStop(1, rgba(P.accent, 0.06));
      fillRound(x, y, w, h, M * 0.03, fallback);
      circle(x + w / 2, y + h / 2, Math.min(w, h) * 0.16, rgba(P.text, 0.12));
      return;
    }
    const pulse = REEL ? 1 : 1 + Math.sin(simTime * 0.0011) * 0.02;
    const scale = Math.max(w / product.width, h / product.height) * (zoom || 1) * pulse;
    const iw = product.width * scale;
    const ih = product.height * scale;
    const fx = clamp(focus && focus.x != null ? focus.x : 0.5, 0.04, 0.96);
    const fy = clamp(focus && focus.y != null ? focus.y : 0.5, 0.04, 0.96);
    const dx = x + (w - iw) * fx;
    const dy = y + (h - ih) * fy;
    ctx.drawImage(product, dx, dy, iw, ih);
  }

  function drawImageCard(x, y, w, h, zoom, progress) {
    ctx.save();
    ctx.shadowColor = "rgba(0,0,0,0.55)";
    ctx.shadowBlur = M * 0.045;
    ctx.shadowOffsetY = M * 0.018;
    fillRound(x, y, w, h, M * 0.035, "rgba(255,255,255,0.06)");
    ctx.restore();

    ctx.save();
    pathRound(x, y, w, h, M * 0.035);
    ctx.clip();
    coverImage(x, y, w, h, zoom, PLAN.image_focus);
    const shade = ctx.createLinearGradient(x, y + h * 0.45, x, y + h);
    shade.addColorStop(0, "rgba(0,0,0,0)");
    shade.addColorStop(1, "rgba(0,0,0,0.34)");
    ctx.fillStyle = shade;
    ctx.fillRect(x, y, w, h);
    ctx.restore();

    strokeRound(x, y, w, h, M * 0.035, rgba(P.text, 0.18), Math.max(2, M * 0.0022));
    strokeRound(
      x - M * 0.012, y - M * 0.012, w + M * 0.024, h + M * 0.024,
      M * 0.042, rgba(P.accent, 0.24 + 0.10 * Math.sin(progress * Math.PI)),
      Math.max(1.5, M * 0.0018)
    );
  }

  function drawBrandTag(label, x, y) {
    if (!label) return;
    ctx.save();
    const size = Math.round(M * 0.022);
    setFont(size, 700, BODY);
    track(M * 0.005);
    const text = String(label).toUpperCase();
    const textWidth = ctx.measureText(text).width;
    const padX = M * 0.018;
    const height = M * 0.048;
    const width = textWidth + padX * 2 + height * 0.32;
    fillRound(x, y, width, height, height / 2, "rgba(255,255,255,0.075)");
    strokeRound(x, y, width, height, height / 2, "rgba(255,255,255,0.15)", 1.5);
    circle(x + padX + height * 0.14, y + height / 2, height * 0.08, P.accent);
    ctx.fillStyle = "rgba(255,255,255,0.92)";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(text, x + padX + height * 0.34, y + height / 2);
    ctx.restore();
  }

  function drawCaption(scene, progress) {
    if (!scene.caption) return;
    const size = Math.round(M * 0.031);
    ctx.save();
    setFont(size, 600, BODY);
    const maxWidth = W - 2 * S - M * 0.06;
    const lines = wrapLines(scene.caption, maxWidth, 2);
    const lineHeight = size * 1.34;
    const height = lines.length * lineHeight + M * 0.038;
    const y = H - M * 0.095 - height;
    ctx.globalAlpha *= clamp(progress / 0.18) * (1 - smooth(0.92, 1, progress));
    fillRound(S, y, W - 2 * S, height, M * 0.018, "rgba(3,8,14,0.72)");
    fillRound(S, y + M * 0.008, M * 0.006, height - M * 0.016, M * 0.003, P.accent);
    ctx.fillStyle = "rgba(255,255,255,0.94)";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    lines.forEach((line, index) => {
      ctx.fillText(line, S + M * 0.028, y + M * 0.019 + lineHeight * (index + 0.5));
    });
    ctx.restore();
  }

  function drawCheck(x, y, radius) {
    circle(x, y, radius, P.accent);
    ctx.save();
    ctx.strokeStyle = inkFor(P.accent);
    ctx.lineWidth = Math.max(2, radius * 0.22);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.beginPath();
    ctx.moveTo(x - radius * 0.42, y + radius * 0.02);
    ctx.lineTo(x - radius * 0.10, y + radius * 0.34);
    ctx.lineTo(x + radius * 0.46, y - radius * 0.30);
    ctx.stroke();
    ctx.restore();
  }

  function reelCaptionAt(time) {
    if (!CAPTIONS.length) return null;
    let index = 0;
    for (let i = 1; i < CAPTION_STARTS.length; i += 1) {
      if (time >= CAPTION_STARTS[i]) index = i;
      else break;
    }
    const start = CAPTION_STARTS[index];
    const end = index + 1 < CAPTION_STARTS.length
      ? CAPTION_STARTS[index + 1]
      : Math.max(total, start + CAPTION_SECONDS[index]);
    REEL_CAPTION_STATE.item = REEL_CAPTION_LINES[index];
    REEL_CAPTION_STATE.index = index;
    REEL_CAPTION_STATE.local = Math.max(0, time - start);
    REEL_CAPTION_STATE.duration = Math.max(0.01, end - start);
    return REEL_CAPTION_STATE;
  }

  function sceneCutBlur(time) {
    if (reduceMotion) return 0;
    let amount = 0;
    for (let i = 1; i < starts.length; i += 1) {
      const distance = Math.abs(time - starts[i]);
      if (distance < 0.24) amount = Math.max(amount, 1 - distance / 0.24);
    }
    return amount;
  }

  function drawReelPhoto(time, blur) {
    const zoom = reduceMotion ? 1 : 1 + 0.08 * easeInOut(time / total);
    const focus = PLAN.image_focus;
    if (blur > 0) {
      if (CANVAS_FILTER) {
        ctx.save();
        ctx.filter = REEL_BLUR_FILTER;
        ctx.globalAlpha = 0.42 * blur;
        coverImage(0, 0, W, H, zoom, focus);
        ctx.restore();
      } else {
        for (const offset of BLUR_OFFSETS) {
          ctx.save();
          ctx.globalAlpha = 0.09 * blur;
          coverImage(offset * M * 0.006 * blur, 0, W, H, zoom, focus);
          ctx.restore();
        }
      }
    }
    ctx.save();
    ctx.globalAlpha = 1 - blur * 0.35;
    coverImage(0, 0, W, H, zoom, focus);
    ctx.restore();

    ctx.fillStyle = REEL_ACCENT_WASH;
    ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = REEL_BG_WASH;
    ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = REEL_VIGNETTE;
    ctx.fillRect(0, 0, W, H);
  }

  function drawReelCard(sceneIndex, progress) {
    if (!REEL_CARDS.length) return;
    const card = REEL_CARDS[sceneIndex % REEL_CARDS.length] || "";
    if (!card) return;
    const enter = easeOut(clamp(progress / 0.16));
    const leave = reduceMotion ? 1 : 1 - smooth(0.78, 1, progress);
    const blur = 1 - leave;
    const alpha = enter * leave;
    const height = M * 0.09;
    const fontSize = Math.round(M * 0.036);
    ctx.save();
    ctx.globalAlpha *= alpha;
    if (CANVAS_FILTER && blur > 0) {
      ctx.filter = REEL_BLUR_FILTER;
    }
    setFont(fontSize, 800, BODY);
    track(M * 0.001);
    const width = Math.min(W - 2 * S, ctx.measureText(card).width + M * 0.10);
    const x = (W - width) / 2 + (1 - enter) * W * 0.10 - blur * M * 0.025;
    const y = H * 0.105 - (1 - enter) * M * 0.10;
    ctx.shadowColor = "rgba(0,0,0,0.35)";
    ctx.shadowBlur = M * 0.025;
    ctx.shadowOffsetY = M * 0.008;
    fillRound(x, y, width, height, height / 2, "#fffaf4");
    ctx.shadowColor = "transparent";
    ctx.shadowBlur = 0;
    ctx.fillStyle = P.accent;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    if (!CANVAS_FILTER && blur > 0) {
      const textAlpha = ctx.globalAlpha;
      ctx.globalAlpha = textAlpha * 0.045;
      for (const offset of BLUR_OFFSETS) {
        ctx.fillText(card, W / 2 + offset * M * 0.003,
          y + height / 2 + offset * M * 0.001);
      }
      ctx.globalAlpha = textAlpha;
    }
    ctx.fillText(card, W / 2, y + height / 2);
    ctx.restore();
  }

  function drawReelCaptionLine(text, y, color, size, alpha, blur) {
    let fittedSize = size;
    ctx.save();
    ctx.globalAlpha *= alpha;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    setFont(fittedSize, 400, DISPLAY);
    while (ctx.measureText(text).width > W - 2 * S && fittedSize > M * 0.055) {
      fittedSize = Math.max(M * 0.055, fittedSize - M * 0.005);
      setFont(fittedSize, 400, DISPLAY);
    }
    ctx.lineJoin = "round";
    ctx.lineWidth = M * 0.012;
    ctx.strokeStyle = "rgba(13,10,8,0.96)";
    ctx.shadowColor = "rgba(0,0,0,0.72)";
    ctx.shadowBlur = M * 0.018;
    ctx.shadowOffsetY = M * 0.008;
    if (CANVAS_FILTER && blur > 0) {
      ctx.filter = REEL_BLUR_FILTER;
    }
    if (!CANVAS_FILTER && blur > 0) {
      const textAlpha = ctx.globalAlpha;
      ctx.globalAlpha = textAlpha * blur * 0.045;
      for (const offset of BLUR_OFFSETS) {
        ctx.strokeText(text, W / 2 + offset * M * 0.003, y + offset * M * 0.001);
        ctx.fillStyle = color;
        ctx.fillText(text, W / 2 + offset * M * 0.003, y + offset * M * 0.001);
      }
      ctx.globalAlpha = textAlpha;
    }
    ctx.strokeText(text, W / 2, y);
    ctx.fillStyle = color;
    ctx.fillText(text, W / 2, y);
    ctx.restore();
  }

  function drawReelCaption(state) {
    if (!state || !state.item) return;
    const enter = reduceMotion ? 1 : easeOut(clamp(state.local / 0.16));
    const leave = reduceMotion ? 1 : clamp((state.duration - state.local) / 0.18);
    const alpha = enter * leave;
    const blur = 1 - leave;
    const scale = reduceMotion ? 1 : 0.85 + 0.15 * enter;
    const baseY = H * 0.745 + (1 - leave) * M * 0.035;
    const size = M * 0.108;
    ctx.save();
    ctx.translate(W / 2, baseY);
    ctx.scale(scale, scale);
    ctx.translate(-W / 2, -baseY);
    drawReelCaptionLine(state.item.line1 || "", baseY - size * 0.43,
      "#ffffff", size, alpha, blur);
    drawReelCaptionLine(state.item.line2 || "", baseY + size * 0.47,
      P.accent, size, alpha, blur);
    ctx.restore();
  }

  function drawReelWatermark() {
    if (!PLAN.handle) return;
    const x = S;
    const y = H * 0.91;
    const radius = M * 0.022;
    ctx.save();
    ctx.globalAlpha = 0.70;
    circle(x + radius, y, radius, P.accent);
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = Math.max(2, M * 0.003);
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.moveTo(x + radius * 0.55, y + radius * 0.10);
    ctx.lineTo(x + radius * 0.95, y - radius * 0.35);
    ctx.lineTo(x + radius * 1.32, y + radius * 0.10);
    ctx.stroke();
    const fontSize = Math.round(M * 0.026);
    setFont(fontSize, 700, BODY);
    ctx.fillStyle = "#fff";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(REEL_HANDLE, x + radius * 2.5, y);
    ctx.restore();
  }

  function drawReelOutro(progress) {
    const enter = reduceMotion ? 1 : easeOut(clamp(progress / 0.18));
    ctx.save();
    ctx.globalAlpha = 0.60 * enter;
    ctx.fillStyle = "#000";
    ctx.fillRect(0, 0, W, H);
    ctx.restore();

    const centerX = W / 2;
    const centerY = H * 0.40;
    const radius = M * 0.105 * enter;
    ctx.save();
    ctx.globalAlpha = enter;
    ctx.shadowColor = REEL_SHADOW;
    ctx.shadowBlur = M * 0.05;
    circle(centerX, centerY, radius, REEL_LOGO_GRADIENT);
    ctx.shadowColor = "transparent";
    ctx.shadowBlur = 0;
    circle(centerX, centerY, radius * 0.43, "rgba(255,255,255,0.88)");
    circle(centerX, centerY, radius * 0.23, P.accent);
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    setFont(Math.round(M * 0.034), 800, BODY);
    ctx.fillStyle = "#fff";
    ctx.fillText(REEL_HANDLE, centerX, centerY + radius + M * 0.07);

    const buttonProgress = reduceMotion ? 1 : clamp((progress - 0.48) / 0.42);
    const buttonW = M * 0.52;
    const buttonH = M * 0.09;
    const buttonX = centerX - buttonW / 2;
    const buttonY = H * 0.65 + (1 - easeOut(buttonProgress)) * M * 0.06;
    const buttonColor = buttonProgress < 0.72 ? "#1877f2" : "#1452a3";
    fillRound(buttonX, buttonY, buttonW, buttonH, buttonH / 2, buttonColor);
    ctx.fillStyle = "#fff";
    setFont(Math.round(buttonH * 0.34), 800, BODY);
    const label = buttonProgress < 0.72
      ? REEL_CTA
      : "Following...";
    ctx.fillText(label, centerX, buttonY + buttonH / 2);
    ctx.restore();
  }

  function drawReel(time, sceneIndex, scene, progress) {
    const blur = sceneCutBlur(time);
    drawReelPhoto(time, blur);
    if (sceneIndex === scenes.length - 1) {
      drawReelOutro(progress);
      return;
    }
    drawReelCard(sceneIndex, progress);
    const caption = reelCaptionAt(time);
    if (caption && soundOn && bed && caption.index !== lastReelCaption) {
      bed.hit();
    }
    lastReelCaption = caption ? caption.index : -1;
    drawReelCaption(caption);
    if (sceneIndex > 0) drawReelWatermark();
  }

  /* ----------------------------------------------------------------- scenes */
  function drawHook(scene, p) {
    const brand = PLAN.brand || PLAN.product;
    drawBrandTag(brand, S, S * 0.85);
    const enter = easeOut(clamp(p / 0.55));
    const fade = 1 - smooth(0.9, 1, p);
    let head;
    let colX;
    let colW;
    let headY;
    if (wide) {
      colX = S;
      colW = W * 0.46;
      headY = H * 0.24;
      head = fitText(up(scene.title || PLAN.headline), colW, 3, M * 0.165, M * 0.085, DISPLAY, 400);
    } else if (square) {
      colX = S;
      colW = W - 2 * S;
      headY = H * 0.18;
      head = fitText(up(scene.title || PLAN.headline), colW, 2, M * 0.125, M * 0.075, DISPLAY, 400);
    } else {
      colX = S;
      colW = W - 2 * S;
      headY = H * 0.225;
      head = fitText(up(scene.title || PLAN.headline), colW, 3, M * 0.15, M * 0.082, DISPLAY, 400);
    }
    ctx.save();
    ctx.globalAlpha = fade;
    const drop = (1 - enter) * M * 0.05;
    drawLines(
      head.lines, colX, headY + drop, head.size, head.size * 0.9,
      P.text, "left", 400, DISPLAY, M * 0.002
    );
    let cursor = headY + drop + head.lines.length * head.size * 0.9 + M * 0.012;
    fillRound(colX, cursor, colW * enter, M * 0.009, M * 0.0045, P.accent);
    cursor += M * 0.048;

    const subText = scene.caption || PLAN.subheadline;
    const subSize = Math.round(M * (square ? 0.030 : 0.035));
    setFont(subSize, 500, BODY);
    const subLines = wrapLines(subText, colW * 0.94, wide ? 3 : 2);
    drawLines(
      subLines, colX, cursor + subSize * 0.62, subSize, subSize * 1.38,
      "rgba(255,255,255,0.72)", "left", 500, BODY, 0
    );

    const cardIn = easeOut(clamp((p - 0.12) / 0.55));
    if (wide) {
      drawImageCard(
        W * 0.56, H * 0.10 + (1 - cardIn) * M * 0.06,
        W * 0.36, H * 0.80, 1.03, p
      );
    } else if (square) {
      drawImageCard(
        S, H * 0.57 + (1 - cardIn) * M * 0.06,
        W - 2 * S, H * 0.34, 1.03, p
      );
    } else {
      drawImageCard(
        S, H * 0.60 + (1 - cardIn) * M * 0.07,
        W - 2 * S, H * 0.32, 1.03, p
      );
    }
    ctx.restore();
  }

  function drawProduct(scene, p) {
    const brand = PLAN.brand || PLAN.product;
    drawBrandTag(brand, S, S * 0.85);
    const fade = 1 - smooth(0.9, 1, p);
    const zoom = 1.075 - 0.075 * easeOut(clamp(p / 0.9));
    ctx.save();
    ctx.globalAlpha = fade;
    if (wide) {
      drawImageCard(S, H * 0.115, W * 0.46, H * 0.77, zoom, p);
      const x = W * 0.55;
      const width = W - x - S;
      const title = fitText(up(PLAN.product), width, 3, M * 0.105, M * 0.060, DISPLAY, 400);
      const titleY = H * 0.30;
      drawLines(title.lines, x, titleY, title.size, title.size * 0.9, P.text, "left", 400, DISPLAY, M * 0.0015);
      const lineY = titleY + title.lines.length * title.size * 0.9 + M * 0.02;
      fillRound(x, lineY, Math.min(width, M * 0.24) * easeOut(clamp(p / 0.5)), M * 0.008, M * 0.004, P.accent);
      const subSize = Math.round(M * 0.034);
      setFont(subSize, 500, BODY);
      const lines = wrapLines(scene.caption || PLAN.subheadline, width, 4);
      drawLines(lines, x, lineY + M * 0.055, subSize, subSize * 1.42, "rgba(255,255,255,0.74)", "left", 500, BODY, 0);
    } else {
      const cardH = square ? H * 0.47 : H * 0.535;
      const cardY = square ? H * 0.155 : H * 0.135;
      drawImageCard(S, cardY, W - 2 * S, cardH, zoom, p);
      const titleY = square ? H * 0.71 : H * 0.735;
      const title = fitText(up(PLAN.product), W - 2 * S, 2, M * (square ? 0.095 : 0.088), M * 0.055, DISPLAY, 400);
      drawLines(title.lines, S, titleY, title.size, title.size * 0.9, P.text, "left", 400, DISPLAY, M * 0.0015);
      const lineY = titleY + title.lines.length * title.size * 0.9 + M * 0.012;
      fillRound(S, lineY, Math.min(W - 2 * S, M * 0.24) * easeOut(clamp(p / 0.5)), M * 0.008, M * 0.004, P.accent);
    }
    ctx.restore();
    drawCaption(scene, p);
  }

  function drawBenefits(scene, p) {
    const fade = 1 - smooth(0.9, 1, p);
    ctx.save();
    ctx.globalAlpha = fade;
    if (productReady) {
      ctx.save();
      ctx.globalAlpha = 0.16;
      coverImage(0, 0, W, H, 1.05, PLAN.image_focus);
      ctx.restore();
    }
    ctx.fillStyle = "rgba(3,8,14,0.74)";
    ctx.fillRect(0, 0, W, H);

    const brand = PLAN.brand || PLAN.product;
    drawBrandTag(brand, S, S * 0.85);

    const titleSize = Math.round(M * (wide ? 0.075 : 0.082));
    const title = fitText(up(scene.title || "Why it works"), W - 2 * S, 2, titleSize, M * 0.05, DISPLAY, 400);
    const titleY = wide ? H * 0.20 : H * 0.175;
    drawLines(title.lines, S, titleY, title.size, title.size * 0.9, P.text, "left", 400, DISPLAY, M * 0.0015);
    const barY = titleY + title.lines.length * title.size * 0.9 + M * 0.018;
    fillRound(S, barY, Math.min(W - 2 * S, M * 0.28) * easeOut(clamp(p / 0.5)), M * 0.009, M * 0.0045, P.accent);

    const benefits = (PLAN.benefits || []).slice(0, wide ? 3 : 4);
    if (wide) {
      const gap = M * 0.025;
      const cardW = (W - 2 * S - gap * 2) / 3;
      const cardH = M * 0.30;
      const y = H * 0.46;
      benefits.forEach((benefit, index) => {
        const local = easeOut(clamp((p - 0.08 - index * 0.10) / 0.35));
        const x = S + index * (cardW + gap);
        ctx.save();
        ctx.globalAlpha *= local;
        fillRound(x, y + (1 - local) * M * 0.03, cardW, cardH, M * 0.024, "rgba(255,255,255,0.065)");
        strokeRound(x, y + (1 - local) * M * 0.03, cardW, cardH, M * 0.024, "rgba(255,255,255,0.12)", 1.5);
        drawCheck(x + M * 0.045, y + M * 0.055, M * 0.024);
        const textSize = Math.round(M * 0.030);
        setFont(textSize, 600, BODY);
        const lines = wrapLines(benefit, cardW - M * 0.07, 3);
        drawLines(lines, x + M * 0.03, y + M * 0.115, textSize, textSize * 1.34, "rgba(255,255,255,0.9)", "left", 600, BODY, 0);
        ctx.restore();
      });
    } else {
      const gap = M * 0.024;
      const cardH = M * 0.105;
      const startY = square ? H * 0.30 : H * 0.315;
      benefits.forEach((benefit, index) => {
        const local = easeOut(clamp((p - 0.08 - index * 0.11) / 0.34));
        const y = startY + index * (cardH + gap);
        const x = S + (1 - local) * -M * 0.045;
        ctx.save();
        ctx.globalAlpha *= local;
        fillRound(x, y, W - 2 * S, cardH, M * 0.020, "rgba(255,255,255,0.07)");
        strokeRound(x, y, W - 2 * S, cardH, M * 0.020, "rgba(255,255,255,0.13)", 1.5);
        drawCheck(x + M * 0.050, y + cardH / 2, M * 0.026);
        const textSize = Math.round(M * (square ? 0.030 : 0.032));
        setFont(textSize, 600, BODY);
        const lines = wrapLines(benefit, W - 2 * S - M * 0.14, 2);
        drawLines(lines, x + M * 0.09, y + cardH / 2, textSize, textSize * 1.3, "rgba(255,255,255,0.92)", "left", 600, BODY, 0);
        ctx.restore();
      });
    }
    ctx.restore();
    drawCaption(scene, p);
  }

  function drawCta(scene, p) {
    const fade = 1 - smooth(0.92, 1, p);
    const enter = easeOut(clamp(p / 0.5));
    ctx.save();
    ctx.globalAlpha = fade;

    glow(W * 0.5, H * 0.35, M * 0.7, rgba(P.accent, 0.20));
    const band = ctx.createLinearGradient(0, H * 0.86, 0, H);
    band.addColorStop(0, "rgba(0,0,0,0)");
    band.addColorStop(1, "rgba(0,0,0,0.45)");
    ctx.fillStyle = band;
    ctx.fillRect(0, H * 0.86, W, H * 0.14);

    let cx;
    let cy;
    let radius;
    if (wide) {
      cx = W * 0.27;
      cy = H * 0.47;
      radius = M * 0.18;
    } else if (square) {
      cx = W / 2;
      cy = H * 0.235;
      radius = M * 0.135;
    } else {
      cx = W / 2;
      cy = H * 0.255;
      radius = M * 0.155;
    }

    ctx.save();
    ctx.shadowColor = rgba(P.accent, 0.55);
    ctx.shadowBlur = M * 0.06;
    circle(cx, cy, radius + M * 0.012, rgba(P.accent, 0.10));
    ctx.restore();
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, radius, 0, Math.PI * 2);
    ctx.clip();
    coverImage(cx - radius, cy - radius, radius * 2, radius * 2, 1.02, PLAN.image_focus);
    ctx.restore();
    ctx.beginPath();
    ctx.arc(cx, cy, radius, 0, Math.PI * 2);
    ctx.strokeStyle = rgba(P.accent, 0.85);
    ctx.lineWidth = Math.max(3, M * 0.006);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(cx, cy, radius + M * 0.024, 0, Math.PI * 2);
    ctx.strokeStyle = rgba(P.text, 0.18);
    ctx.lineWidth = 1.5;
    ctx.stroke();
    // Rotating dashed orbit ring around the CTA disc.
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, radius + M * 0.036, simTime * 0.0008, simTime * 0.0008 + Math.PI * 2);
    ctx.strokeStyle = rgba(P.accent, 0.5);
    ctx.lineWidth = Math.max(1.5, M * 0.002);
    ctx.setLineDash([Math.max(4, M * 0.008), Math.max(6, M * 0.016)]);
    ctx.lineDashOffset = -simTime * 0.012;
    ctx.stroke();
    ctx.restore();

    const textX = wide ? W * 0.51 : W / 2;
    const textWidth = wide ? W - textX - S : W - 2 * S;
    const align = wide ? "left" : "center";
    const headSize = Math.round(M * (wide ? 0.115 : square ? 0.105 : 0.112));
    const head = fitText(up(PLAN.headline), textWidth, wide ? 3 : 2, headSize, M * 0.06, DISPLAY, 400);
    const headY = wide ? H * 0.31 : square ? H * 0.44 : H * 0.48;
    drawLines(head.lines, textX, headY + (1 - enter) * M * 0.03, head.size, head.size * 0.9, P.text, align, 400, DISPLAY, M * 0.0015);

    const subSize = Math.round(M * (wide ? 0.034 : 0.032));
    setFont(subSize, 500, BODY);
    const subLines = wrapLines(PLAN.subheadline, textWidth * 0.94, 3);
    const subY = headY + head.lines.length * head.size * 0.9 + M * 0.035;
    drawLines(subLines, textX, subY, subSize, subSize * 1.38, "rgba(255,255,255,0.72)", align, 500, BODY, 0);

    const buttonW = Math.min(textWidth * 0.82, M * (wide ? 0.52 : 0.70));
    const buttonH = M * (wide ? 0.085 : 0.092);
    const buttonX = wide ? textX : (W - buttonW) / 2;
    const buttonY = wide ? H * 0.68 : square ? H * 0.64 : H * 0.67;
    const scale = Math.max(0.01, easeOut(clamp((p - 0.12) / 0.42)));
    ctx.save();
    ctx.translate(buttonX + buttonW / 2, buttonY + buttonH / 2);
    ctx.scale(scale, scale);
    ctx.translate(-(buttonX + buttonW / 2), -(buttonY + buttonH / 2));
    ctx.shadowColor = rgba(P.accent, 0.55);
    ctx.shadowBlur = M * 0.05;
    fillRound(buttonX, buttonY, buttonW, buttonH, buttonH / 2, P.accent);
    ctx.shadowColor = "transparent";
    ctx.shadowBlur = 0;
    ctx.fillStyle = inkFor(P.accent);
    setFont(Math.round(buttonH * 0.33), 800, BODY);
    track(M * 0.002);
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(String(PLAN.cta || "Learn more").toUpperCase(), buttonX + buttonW / 2, buttonY + buttonH / 2 + 1);
    ctx.restore();

    const contact = [PLAN.website, PLAN.phone].filter(Boolean).join("   ·   ");
    if (contact) {
      const contactSize = Math.round(M * 0.028);
      drawLines([contact], textX, wide ? H * 0.82 : H * 0.80, contactSize, contactSize, "rgba(255,255,255,0.68)", align, 500, BODY, M * 0.001);
    }
    const brand = PLAN.brand || PLAN.product;
    if (brand) {
      const brandSize = Math.round(M * 0.024);
      drawLines([String(brand).toUpperCase()], wide ? textX : W / 2, wide ? H * 0.88 : H * 0.88, brandSize, brandSize, "rgba(255,255,255,0.55)", align, 700, BODY, M * 0.006);
    }
    ctx.restore();
  }

  function drawProgress(time) {
    const barY = H - M * 0.024;
    const width = W - 2 * S;
    fillRound(S, barY, width, Math.max(4, M * 0.005), M * 0.003, "rgba(255,255,255,0.18)");
    fillRound(S, barY, width * clamp(time / total), Math.max(4, M * 0.005), M * 0.003, P.accent);
  }

  // Accent sweep line that plays at each scene boundary.
  function drawSceneSweep(t) {
    for (let i = 0; i < scenes.length; i += 1) {
      const boundary = starts[i];
      if (t < boundary || t > boundary + 0.5) continue;
      const sweep = clamp((t - boundary) / 0.5);
      const x = W - (W * 0.72) * easeOut(clamp(sweep));
      ctx.save();
      ctx.globalAlpha = 0.9 * (0.35 + 0.65 * sweep);
      ctx.strokeStyle = P.accent;
      ctx.lineWidth = Math.max(2, M * 0.0035);
      ctx.beginPath();
      ctx.moveTo(x, H - M * 0.05);
      ctx.lineTo(x + Math.max(2, M * 0.01), H - M * 0.05);
      ctx.stroke();
      ctx.restore();
    }
  }

  function draw(time) {
    if (!fontsReady) return;
    const t = ((time % total) + total) % total;
    simTime = t;
    let index = 0;
    for (let i = 0; i < scenes.length; i += 1) {
      if (t >= starts[i]) index = i;
    }
    const scene = scenes[index] || scenes[0];
    if (scene) {
      const local = clamp((t - starts[index]) / Math.max(0.01, scene.seconds));
      if (REEL) {
        drawReel(t, index, scene, local);
      } else {
        drawBackground(t);
        drawHookOr(scene, local, index);
      }
    } else {
      drawBackground(t);
    }
    if (!REEL) drawSceneSweep(t);
    drawProgress(t);
  }

  function drawHookOr(scene, local, index) {
    const kind = scene.kind;
    if (kind === "product") drawProduct(scene, local);
    else if (kind === "benefits") drawBenefits(scene, local);
    else if (kind === "cta") drawCta(scene, local);
    else drawHook(scene, local);
  }

  /* ------------------------------------------------------------------ loop */
  function frame(now) {
    if (playing) {
      elapsed = ((now - anchor) / 1000) % total;
      if (elapsed < lastLoop - 0.25 && soundOn && bed && !recording) {
        bed.restart();
      }
      lastLoop = elapsed;
    }
    draw(elapsed);
    raf = requestAnimationFrame(frame);
  }
  function startLoop() {
    cancelAnimationFrame(raf);
    raf = requestAnimationFrame(frame);
  }
  function setPlaying(next) {
    if (recording) return;
    if (next) {
      playing = true;
      anchor = performance.now() - elapsed * 1000;
      startLoop();
      toggleBtn.textContent = "Pause";
      toggleBtn.setAttribute("aria-pressed", "true");
    } else {
      playing = false;
      cancelAnimationFrame(raf);
      draw(elapsed);
      toggleBtn.textContent = "Play";
      toggleBtn.setAttribute("aria-pressed", "false");
    }
  }
  function restart() {
    elapsed = 0;
    anchor = performance.now();
    lastLoop = 0;
    if (!playing) {
      playing = true;
      toggleBtn.textContent = "Pause";
      toggleBtn.setAttribute("aria-pressed", "true");
      startLoop();
    }
    draw(0);
  }
  function setStatus(text, error) {
    if (!statusEl) return;
    statusEl.textContent = text || "";
    statusEl.classList.toggle("error", Boolean(error));
  }
  function setSoundButton() {
    if (!soundBtn) return;
    soundBtn.textContent = soundOn ? "Sound: on" : "Sound: off";
    soundBtn.setAttribute("aria-pressed", soundOn ? "true" : "false");
  }

  /* ----------------------------------------------------------------- audio */
  class Bed {
    constructor() {
      this.context = null;
      this.master = null;
      this.stream = null;
      this.length = 0;
    }
    async start() {
      const AudioCtor = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtor) return false;
      if (this.context) {
        try { await this.context.resume(); } catch (error) { return false; }
        return true;
      }
      this.context = new AudioCtor();
      try { await this.context.resume(); } catch (error) { /* gesture required */ }
      this.master = this.context.createGain();
      this.master.gain.setValueAtTime(0.0001, this.context.currentTime);
      this.master.gain.exponentialRampToValueAtTime(0.16, this.context.currentTime + 0.8);
      this.stream = this.context.createMediaStreamDestination();
      this.master.connect(this.context.destination);
      this.master.connect(this.stream);
      this.length = Math.max(total * 3, 42);
      this.schedule(this.length);
      return true;
    }
    schedule(length) {
      const audio = this.context;
      if (!audio) return;
      const now = audio.currentTime + 0.05;
      const roots = [110.0, 98.0, 123.47, 87.31];
      const bar = 4;
      for (let offset = 0; offset < length; offset += bar) {
        const root = roots[Math.floor(offset / bar) % roots.length];
        const chord = [0, 7, 12, 15];
        chord.forEach((semitone) => {
          this.pad(root * Math.pow(2, semitone / 12), now + offset, Math.min(bar, length - offset));
        });
        this.bass(root / 2, now + offset, Math.min(bar, length - offset));
      }
      for (let punch = 0; punch < length; punch += 2) {
        this.kick(now + punch);
      }
    }
    pad(freq, at, duration) {
      const audio = this.context;
      const osc = audio.createOscillator();
      const warm = audio.createOscillator();
      osc.type = "sawtooth";
      osc.frequency.value = freq;
      warm.type = "triangle";
      warm.frequency.value = freq * 1.006;
      const filter = audio.createBiquadFilter();
      filter.type = "lowpass";
      filter.frequency.value = 880;
      filter.Q.value = 0.6;
      const gain = audio.createGain();
      gain.gain.setValueAtTime(0.0001, at);
      gain.gain.exponentialRampToValueAtTime(0.045, at + 0.4);
      gain.gain.setValueAtTime(0.045, at + Math.max(0.45, duration - 0.6));
      gain.gain.exponentialRampToValueAtTime(0.0001, at + duration);
      osc.connect(filter);
      warm.connect(filter);
      filter.connect(gain);
      gain.connect(this.master);
      osc.start(at);
      warm.start(at);
      osc.stop(at + duration + 0.05);
      warm.stop(at + duration + 0.05);
    }
    bass(freq, at, duration) {
      const audio = this.context;
      const osc = audio.createOscillator();
      osc.type = "sine";
      osc.frequency.value = freq;
      const gain = audio.createGain();
      gain.gain.setValueAtTime(0.0001, at);
      gain.gain.exponentialRampToValueAtTime(0.11, at + 0.08);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + duration);
      osc.connect(gain);
      gain.connect(this.master);
      osc.start(at);
      osc.stop(at + duration + 0.05);
    }
    kick(at) {
      const audio = this.context;
      const osc = audio.createOscillator();
      osc.type = "sine";
      osc.frequency.setValueAtTime(118, at);
      osc.frequency.exponentialRampToValueAtTime(44, at + 0.18);
      const gain = audio.createGain();
      gain.gain.setValueAtTime(0.07, at);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.24);
      osc.connect(gain);
      gain.connect(this.master);
      osc.start(at);
      osc.stop(at + 0.28);
    }
    hit() {
      const audio = this.context;
      if (!audio || !this.master) return;
      const at = audio.currentTime + 0.015;
      const osc = audio.createOscillator();
      const gain = audio.createGain();
      osc.type = "triangle";
      osc.frequency.setValueAtTime(620, at);
      osc.frequency.exponentialRampToValueAtTime(150, at + 0.13);
      gain.gain.setValueAtTime(0.0001, at);
      gain.gain.exponentialRampToValueAtTime(0.045, at + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.16);
      osc.connect(gain);
      gain.connect(this.master);
      osc.start(at);
      osc.stop(at + 0.18);
    }
    restart() {
      if (!this.context) return;
      try {
        this.master.gain.cancelScheduledValues(this.context.currentTime);
        this.master.gain.setValueAtTime(0.0001, this.context.currentTime);
        this.master.gain.exponentialRampToValueAtTime(0.16, this.context.currentTime + 0.4);
        this.schedule(this.length);
      } catch (error) { /* audio is optional */ }
    }
    stop() {
      if (this.context) {
        try { this.context.close(); } catch (error) { /* ignore */ }
        this.context = null;
        this.master = null;
        this.stream = null;
      }
    }
  }

  async function enableSound(restartTimeline) {
    if (!bed) bed = new Bed();
    const ok = await Promise.race([
      bed.start().catch(() => false),
      new Promise((resolve) => setTimeout(() => resolve(false), 1200))
    ]);
    if (!ok) {
      if (bed) {
        try { bed.stop(); } catch (error) { /* ignore */ }
        bed = null;
      }
      setStatus("Audio is unavailable in this browser. Recording will be silent.", true);
      return false;
    }
    soundOn = true;
    setSoundButton();
    if (restartTimeline) restart();
    return true;
  }
  function disableSound() {
    if (bed) bed.stop();
    bed = null;
    soundOn = false;
    setSoundButton();
  }

  /* --------------------------------------------------------------- controls */
  if (soundBtn) {
    soundBtn.addEventListener("click", async () => {
      if (soundOn) {
        disableSound();
        setStatus("");
      } else {
        await enableSound(true);
        setStatus("Soundtrack on.");
      }
    });
  }
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => setPlaying(!playing));
    toggleBtn.textContent = playing ? "Pause" : "Play";
    toggleBtn.setAttribute("aria-pressed", playing ? "true" : "false");
  }
  if (replayBtn) {
    replayBtn.addEventListener("click", () => {
      if (recording) return;
      restart();
      setStatus("");
    });
  }

  function bestMime() {
    if (!window.MediaRecorder || !MediaRecorder.isTypeSupported) return "";
    const types = [
      "video/mp4;codecs=avc1.42E01E",
      "video/mp4",
      "video/webm;codecs=vp9",
      "video/webm;codecs=vp8",
      "video/webm"
    ];
    for (const type of types) {
      if (MediaRecorder.isTypeSupported(type)) return type;
    }
    return "";
  }

  async function waitForDisplayFont() {
    if (!document.fonts || typeof document.fonts.load !== "function") return;
    try {
      await document.fonts.load('120px "Bebas Neue"');
    } catch (error) {
      // The canvas font stack supplies the local fallback.
    }
  }

  async function recordVideo() {
    if (recording) return;
    if (!window.MediaRecorder || !canvas.captureStream) {
      setStatus("This browser cannot record video. Open the ad in Chrome or Safari.", true);
      return;
    }
    recording = true;
    recordBtn.disabled = true;
    toggleBtn.disabled = true;
    replayBtn.disabled = true;
    soundBtn.disabled = true;
    if (saveBtn) saveBtn.disabled = true;
    setStatus("Preparing the video…");

    await waitForDisplayFont();
    let audio = null;
    try { audio = await enableSound(false); } catch (error) { audio = false; }
    restart();
    playing = true;
    setStatus("Recording " + Math.round(total) + "s of video. Keep this tab visible…");

    const stream = canvas.captureStream(30);
    if (audio && bed && bed.stream && bed.stream.stream) {
      bed.stream.stream.getAudioTracks().forEach((track) => stream.addTrack(track));
    }
    const mime = bestMime();
    try {
      recorder = new MediaRecorder(
        stream,
        mime ? { mimeType: mime, videoBitsPerSecond: 8000000 } : { videoBitsPerSecond: 8000000 }
      );
    } catch (error) {
      cleanupRecording();
      setStatus("Video recording could not start in this browser.", true);
      return;
    }
    chunks = [];
    recorder.addEventListener("dataavailable", (event) => {
      if (event.data && event.data.size) chunks.push(event.data);
    });
    recorder.addEventListener("stop", () => {
      try {
        const type = recorder.mimeType || mime || "video/webm";
        const blob = new Blob(chunks, { type });
        const extension = type.indexOf("mp4") >= 0 ? "mp4" : "webm";
        if (lastVideoUrl) URL.revokeObjectURL(lastVideoUrl);
        lastVideoUrl = URL.createObjectURL(blob);
        lastVideoName = SLUG + "." + extension;
        lastVideoBytes = blob.size;
        if (saveBtn) {
          saveBtn.hidden = false;
          saveBtn.textContent = "Save " + extension.toUpperCase() + " ("
            + (blob.size / 1048576).toFixed(1) + " MB)";
        }
        const link = document.createElement("a");
        link.href = lastVideoUrl;
        link.download = lastVideoName;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setStatus("Video ready (" + Math.round(total) + "s, " + extension.toUpperCase()
          + ", " + (blob.size / 1048576).toFixed(1) + " MB). If it did not download, press Save "
          + extension.toUpperCase() + ".");
      } catch (error) {
        setStatus("The video was recorded but the download could not start.", true);
      } finally {
        cleanupRecording();
      }
    });
    recorder.start(120);
    setTimeout(() => {
      if (recorder && recorder.state !== "inactive") {
        try { recorder.stop(); } catch (error) { cleanupRecording(); }
      }
    }, total * 1000 + 220);
  }

  function cleanupRecording() {
    recording = false;
    if (recordBtn) recordBtn.disabled = false;
    if (toggleBtn) toggleBtn.disabled = false;
    if (replayBtn) replayBtn.disabled = false;
    if (soundBtn) soundBtn.disabled = false;
    if (saveBtn) saveBtn.disabled = false;
    if (bed) {
      try { bed.stop(); } catch (error) { /* ignore */ }
      bed = null;
    }
    soundOn = false;
    setSoundButton();
  }

  if (recordBtn) recordBtn.addEventListener("click", recordVideo);
  if (saveBtn) {
    saveBtn.addEventListener("click", () => {
      if (!lastVideoUrl) return;
      const link = document.createElement("a");
      link.href = lastVideoUrl;
      link.download = lastVideoName;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setStatus("Saving " + lastVideoName + " ("
        + (lastVideoBytes / 1048576).toFixed(1) + " MB).");
    });
  }

  /* -------------------------------------------------------------- lifecycle */
  window.addEventListener("beforeunload", () => {
    cancelAnimationFrame(raf);
    if (bed) bed.stop();
    if (lastVideoUrl) URL.revokeObjectURL(lastVideoUrl);
    if (recorder && recorder.state !== "inactive") {
      try { recorder.stop(); } catch (error) { /* ignore */ }
    }
  });

  product = new Image();
  product.onload = () => {
    productReady = true;
    if (fontsReady) draw(elapsed);
  };
  product.onerror = () => {
    productReady = false;
    if (fontsReady) draw(elapsed);
  };
  product.src = PRODUCT_SRC;

  if (embed) document.body.classList.add("embed");
  setSoundButton();
  waitForDisplayFont().then(() => {
    fontsReady = true;
    draw(elapsed);
    startLoop();
  });
})();
