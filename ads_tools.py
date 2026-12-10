(function () {
  "use strict";
  const PLAN = __PLAN__;
  const PRODUCT_SRC = __PRODUCT_SRC__;
  const W = __WIDTH__, H = __HEIGHT__;
  const SLUG = __SLUG__;

  if (/[?&]embed\b/.test(location.search)) document.body.classList.add("embed");

  const $ = (id) => document.getElementById(id);
  const canvas = $("ad-canvas");
  const ctx = canvas.getContext("2d");
  canvas.width = W; canvas.height = H;

  const u = Math.min(W, H) / 1080;
  const portrait = H > W;
  const reduced = !!(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches);
  const canBlur = "filter" in ctx;
  const clamp = (v, a = 0, b = 1) => Math.max(a, Math.min(b, v));
  const easeOut = (p) => 1 - Math.pow(1 - clamp(p), 3);
  const easeBack = (p) => { p = clamp(p); const c1 = 1.70158, c3 = c1 + 1; return 1 + c3 * Math.pow(p - 1, 3) + c1 * Math.pow(p - 1, 2); };
  const FONT = (px) => `${px}px "Bebas Neue", Impact, "Arial Narrow", sans-serif`;
  const UI = (px, w) => `${w || 700} ${px}px "Manrope", system-ui, sans-serif`;

  const pal = Object.assign({ bg: "#0b0f14", accent: "#ff3d00" }, PLAN.palette || {});
  const ACCENT = /^#[0-9a-f]{6}$/i.test(pal.accent) ? pal.accent : "#ff3d00";
  const focus = PLAN.image_focus || {};
  const FX = clamp(+focus.x || 0.5), FY = clamp(+focus.y || 0.5);

  // ---------- timeline ----------
  const scenes = Array.isArray(PLAN.scenes) ? PLAN.scenes : [];
  const total = Math.max(6, scenes.reduce((a, s) => a + (+s.seconds || 0), 0) || +PLAN.duration || 13);
  const lastSec = scenes.length ? (+scenes[scenes.length - 1].seconds || 3) : 3;
  const outroLen = clamp(lastSec, 2.4, 3.4);
  const outroStart = total - outroLen;

  const words = (text) => String(text || "").replace(/\s+/g, " ").trim().toUpperCase().split(" ").filter(Boolean);
  function split2(ws) {
    if (ws.length < 2) return [ws.join(" "), ""];
    const mid = Math.ceil(ws.length / 2);
    return [ws.slice(0, mid).join(" "), ws.slice(mid).join(" ")];
  }
  function chunk(ws) {
    const out = [];
    for (let k = 0; k < ws.length; k += 4) out.push(ws.slice(k, k + 4));
    if (out.length > 1 && out[out.length - 1].length === 1) {
      const o = out.pop(); out[out.length - 1] = out[out.length - 1].concat(o);
    }
    return out;
  }
  function buildCaptions() {
    const items = [];
    if (Array.isArray(PLAN.captions)) {
      PLAN.captions.slice(0, 10).forEach((c) => {
        if (c && (c.line1 || c.line2)) {
          items.push({ l1: String(c.line1 || "").toUpperCase(), l2: String(c.line2 || "").toUpperCase(), w: +c.seconds || 1.6 });
        }
      });
    }
    if (!items.length) {
      scenes.forEach((s) => {
        if (s.kind === "cta") return;
        [s.title, s.caption].forEach((txt) => {
          chunk(words(txt)).forEach((ch) => { const p = split2(ch); items.push({ l1: p[0], l2: p[1], w: ch.length }); });
        });
      });
    }
    if (!items.length) { const p = split2(words(PLAN.headline || PLAN.product || "Meet the product")); items.push({ l1: p[0], l2: p[1], w: 4 }); }
    const list = items.slice(0, 10);
    const sum = list.reduce((a, c) => a + c.w, 0);
    let t0 = 0;
    list.forEach((c) => { const d = outroStart * c.w / sum; c.t0 = t0; c.t1 = t0 + d; t0 += d; });
    return list;
  }
  const captions = buildCaptions();

  const cardTexts = (Array.isArray(PLAN.cards) && PLAN.cards.length ? PLAN.cards : (PLAN.benefits || []))
    .map((x) => (typeof x === "string" ? x : (x && x.text) || "")).filter(Boolean).slice(0, 3)
    .map((s) => s.toUpperCase());
  const cardDur = Math.min(2.4, outroStart * 0.27);
  const cards = cardTexts.map((text, i) => ({ text, t0: outroStart * (0.1 + i * 0.3), t1: outroStart * (0.1 + i * 0.3) + cardDur }));

  const handleText = () => {
    const h = String(PLAN.handle || "").trim();
    if (h) return h.startsWith("@") ? h : "@" + h;
    return String(PLAN.brand || PLAN.product || "").toUpperCase();
  };
  const initial = String(PLAN.brand || PLAN.product || "R").trim().charAt(0).toUpperCase() || "R";

  // ---------- drawing helpers ----------
  function rr(x, y, w, h, r) {
    ctx.beginPath();
    if (ctx.roundRect) { ctx.roundRect(x, y, w, h, r); return; }
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath();
  }
  function withBlur(px, fn) {
    if (px > 0.3 && canBlur) { ctx.filter = `blur(${px}px)`; fn(); ctx.filter = "none"; } else fn();
  }

  const img = new Image();

  function drawPhoto(t) {
    const iw = img.naturalWidth || 1, ih = img.naturalHeight || 1;
    const base = Math.max(W / iw, H / ih);
    let punch = 0, blur = 0;
    for (const c of captions) {
      const d = t - c.t0;
      if (d >= 0 && d < 0.4) { punch = 0.04 * (1 - d / 0.4); blur = d < 0.14 ? (1 - d / 0.14) * 7 * u : 0; }
    }
    if (reduced) { punch = 0; blur = 0; }
    const z = 1 + 0.1 * clamp(t / total) + punch;
    const dw = iw * base * z, dh = ih * base * z;
    const x = clamp(W * 0.5 - FX * dw, W - dw, 0);
    const y = clamp(H * 0.45 - FY * dh, H - dh, 0);
    withBlur(blur, () => ctx.drawImage(img, x, y, dw, dh));
  }

  function drawGrade() {
    ctx.save();
    ctx.globalCompositeOperation = "overlay";
    ctx.fillStyle = "rgba(255,150,60,0.28)";
    ctx.fillRect(0, 0, W, H);
    ctx.restore();
    const v = ctx.createRadialGradient(W / 2, H / 2, Math.min(W, H) * 0.35, W / 2, H / 2, Math.max(W, H) * 0.75);
    v.addColorStop(0, "rgba(0,0,0,0)"); v.addColorStop(1, "rgba(0,0,0,0.5)");
    ctx.fillStyle = v; ctx.fillRect(0, 0, W, H);
    const g = ctx.createLinearGradient(0, H * 0.5, 0, H);
    g.addColorStop(0, "rgba(0,0,0,0)"); g.addColorStop(1, "rgba(0,0,0,0.7)");
    ctx.fillStyle = g; ctx.fillRect(0, H * 0.5, W, H * 0.5);
  }

  function drawCard(c, t) {
    const lt = t - c.t0, left = c.t1 - t;
    if (lt < 0 || left < 0) return;
    const inP = reduced ? 1 : easeBack(lt / 0.4);
    const outP = clamp(1 - left / 0.3);
    ctx.save();
    ctx.font = FONT(78 * u);
    const padX = 44 * u, h = 124 * u;
    const w = Math.min(W * 0.88, ctx.measureText(c.text).width + padX * 2);
    const top = H * 0.07 + (1 - inP) * -200 * u + (reduced ? 0 : -outP * 30 * u);
    ctx.globalAlpha = clamp(lt / 0.2) * (1 - outP);
    if (outP > 0 && !reduced && canBlur) ctx.filter = `blur(${outP * 8 * u}px)`;
    ctx.shadowColor = "rgba(0,0,0,.45)"; ctx.shadowBlur = 28 * u; ctx.shadowOffsetY = 10 * u;
    ctx.fillStyle = "#fff"; rr(W / 2 - w / 2, top, w, h, 28 * u); ctx.fill();
    ctx.shadowColor = "transparent";
    ctx.lineWidth = 4 * u; ctx.strokeStyle = "rgba(0,0,0,.85)"; ctx.stroke();
    ctx.fillStyle = ACCENT; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(c.text, W / 2, top + h / 2 + 4 * u, w - padX);
    ctx.restore();
  }

  function drawCaption(c, t) {
    const lt = t - c.t0, left = c.t1 - t;
    const inP = clamp(lt / 0.22), outP = left < 0.18 ? clamp(1 - left / 0.18) : 0;
    const scale = 0.82 + 0.18 * (reduced ? 1 : easeBack(inP));
    let size = 150 * u;
    ctx.save();
    ctx.font = FONT(size);
    const widest = Math.max(ctx.measureText(c.l1).width, ctx.measureText(c.l2).width);
    if (widest > W * 0.86) size *= (W * 0.86) / widest;
    ctx.font = FONT(size);
    ctx.translate(W / 2, H * (portrait ? 0.8 : 0.88) + (reduced ? 0 : -outP * 36 * u));
    ctx.scale(scale, scale);
    ctx.globalAlpha = clamp(lt / 0.12) * (1 - outP);
    const b = reduced ? 0 : outP * 10 * u + (1 - inP) * 5 * u;
    if (b > 0.4 && canBlur) ctx.filter = `blur(${b}px)`;
    ctx.textAlign = "center"; ctx.textBaseline = "alphabetic"; ctx.lineJoin = "round"; ctx.miterLimit = 2;
    const lines = c.l2 ? [[c.l1, "#ffffff", -size * 0.9], [c.l2, ACCENT, 0]] : [[c.l1, "#ffffff", 0]];
    lines.forEach(([txt, col, y]) => {
      ctx.shadowColor = "rgba(0,0,0,.6)"; ctx.shadowBlur = 18 * u; ctx.shadowOffsetY = 8 * u;
      ctx.lineWidth = size * 0.16; ctx.strokeStyle = "#000"; ctx.strokeText(txt, 0, y);
      ctx.shadowColor = "transparent"; ctx.fillStyle = col; ctx.fillText(txt, 0, y);
    });
    ctx.restore();
  }

  function drawWatermark(t) {
    const a = clamp((t - 1.2) / 0.5) * (1 - clamp((t - outroStart) / 0.3));
    if (a <= 0) return;
    const x = W * 0.06, y = H * (portrait ? 0.925 : 0.94), s = 46 * u;
    ctx.save();
    ctx.globalAlpha = a * 0.75;
    ctx.strokeStyle = "#fff"; ctx.fillStyle = "#fff"; ctx.lineWidth = 4 * u;
    rr(x, y - s / 2, s, s, 12 * u); ctx.stroke();
    ctx.beginPath(); ctx.arc(x + s / 2, y, s * 0.22, 0, Math.PI * 2); ctx.stroke();
    ctx.beginPath(); ctx.arc(x + s * 0.76, y - s * 0.26, 3 * u, 0, Math.PI * 2); ctx.fill();
    ctx.font = UI(26 * u, 700); ctx.textAlign = "left"; ctx.textBaseline = "middle";
    ctx.shadowColor = "rgba(0,0,0,.6)"; ctx.shadowBlur = 8 * u;
    ctx.fillText(handleText(), x + s + 14 * u, y + 1 * u);
    ctx.restore();
  }

  function drawOutro(t) {
    const p = t - outroStart;
    if (p < 0) return;
    ctx.save();
    ctx.fillStyle = `rgba(0,0,0,${0.58 * easeOut(p / 0.4)})`;
    ctx.fillRect(0, 0, W, H);
    const cx = W / 2, cy = H * (portrait ? 0.4 : 0.36);
    ctx.globalAlpha = clamp((p - 0.1) / 0.2);
    ctx.save();
    const pop = reduced ? 1 : easeBack((p - 0.1) / 0.45);
    ctx.translate(cx, cy); ctx.scale(pop, pop);
    const g = ctx.createLinearGradient(-110 * u, 110 * u, 110 * u, -110 * u);
    g.addColorStop(0, "#feda75"); g.addColorStop(0.4, "#fa7e1e"); g.addColorStop(0.7, "#d62976"); g.addColorStop(1, "#4f5bd5");
    ctx.beginPath(); ctx.arc(0, 0, 105 * u, 0, Math.PI * 2); ctx.fillStyle = g; ctx.fill();
    ctx.fillStyle = "#fff"; ctx.font = FONT(150 * u); ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(initial, 0, 8 * u);
    ctx.restore();
    ctx.globalAlpha = clamp((p - 0.35) / 0.25);
    ctx.font = FONT(70 * u); ctx.fillStyle = "#fff"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(handleText(), cx, cy + 175 * u, W * 0.9);
    ctx.globalAlpha = clamp((p - 0.6) / 0.3);
    const pressT = outroLen * 0.55, pressed = p > pressT;
    const dip = pressed && p < pressT + 0.18 && !reduced ? 0.94 : 1;
    const bw = Math.min(W * 0.8, 560 * u), bh = 112 * u, by = cy + 330 * u;
    ctx.translate(cx, by); ctx.scale(dip, dip);
    ctx.fillStyle = pressed ? "#0b4aa8" : "#1d7cf2";
    rr(-bw / 2, -bh / 2, bw, bh, bh / 2); ctx.fill();
    ctx.fillStyle = "#fff"; ctx.font = UI(44 * u, 800);
    ctx.fillText((pressed ? "\u2713 " : "") + String(PLAN.cta || "Learn more"), 0, 2 * u, bw - 60 * u);
    ctx.restore();
  }

  function draw(t) {
    ctx.fillStyle = pal.bg; ctx.fillRect(0, 0, W, H);
    drawPhoto(t); drawGrade();
    cards.forEach((c) => drawCard(c, t));
    if (t < outroStart) {
      const cap = captions.find((c) => t >= c.t0 && t < c.t1);
      if (cap) drawCaption(cap, t);
    }
    drawWatermark(t); drawOutro(t);
  }

  // ---------- soundtrack ----------
  function buildAudio(ac, out, from) {
    const T0 = ac.currentTime + 0.06 - from;
    const at = (s) => T0 + s;
    const nb = ac.createBuffer(1, Math.floor(ac.sampleRate * 0.4), ac.sampleRate);
    const nd = nb.getChannelData(0);
    for (let i = 0; i < nd.length; i++) nd[i] = Math.random() * 2 - 1;
    const fast = /aggress|energ|high|punk|fast|rock|bold/i.test(PLAN.music_mood || "");
    const beat = 60 / (fast ? 128 : 110);
    const roots = [55, 55, 65.41, 49];
    const env = (g, s, peak, dur) => {
      g.gain.setValueAtTime(0.0001, at(s));
      g.gain.exponentialRampToValueAtTime(peak, at(s) + 0.01);
      g.gain.exponentialRampToValueAtTime(0.0001, at(s) + dur);
    };
    const osc = (type, f0, f1, s, peak, dur, dest) => {
      const o = ac.createOscillator(), g = ac.createGain();
      o.type = type; o.frequency.setValueAtTime(f0, at(s));
      if (f1) o.frequency.exponentialRampToValueAtTime(f1, at(s) + dur * 0.6);
      env(g, s, peak, dur); o.connect(g); g.connect(dest || out);
      o.start(at(s)); o.stop(at(s) + dur + 0.05);
    };
    const noise = (s, dur, peak, type, f0, f1) => {
      const src = ac.createBufferSource(), flt = ac.createBiquadFilter(), g = ac.createGain();
      src.buffer = nb; flt.type = type; flt.frequency.setValueAtTime(f0, at(s));
      if (f1) flt.frequency.exponentialRampToValueAtTime(f1, at(s) + dur);
      env(g, s, peak, dur); src.connect(flt); flt.connect(g); g.connect(out);
      src.start(at(s)); src.stop(at(s) + dur + 0.05);
    };
    for (let i = 0; i * beat / 2 < total; i++) {
      const s = i * beat / 2;
      if (s < from) continue;
      if (i % 2 === 0) {
        osc("sine", 150, 42, s, 0.9, 0.24);
        const lp = ac.createBiquadFilter(); lp.type = "lowpass"; lp.frequency.value = 420; lp.connect(out);
        osc("sawtooth", roots[Math.floor(i / 8) % 4], 0, s, 0.2, beat * 0.8, lp);
      } else noise(s, 0.05, 0.12, "highpass", 7000);
    }
    captions.forEach((c) => {
      if (c.t0 < from) return;
      noise(Math.max(from, c.t0 - 0.08), 0.28, 0.3, "bandpass", 400, 3000);
      osc("sine", 100, 45, c.t0, 0.7, 0.25);
    });
    if (outroStart >= from) [523.25, 659.25, 783.99].forEach((f) => osc("sine", f, 0, outroStart, 0.12, 1.2));
  }

  // ---------- playback state ----------
  let t = 0, playing = false, recording = false, soundOn = false, ac = null, last = 0, stopping = false;
  let recorder = null, blobUrl = "", blobName = "";

  const status = (msg, isErr) => { const el = $("ad-status"); if (el) { el.textContent = msg || ""; el.classList.toggle("error", !!isErr); } };
  const setToggle = () => { const b = $("ad-toggle"); if (b) { b.textContent = playing ? "Pause" : (t >= total ? "Replay" : "Play"); b.setAttribute("aria-pressed", String(playing)); } };

  function stopSound() { if (ac) { try { ac.close(); } catch (e) { /* ignore */ } ac = null; } }
  function startSound() {
    stopSound();
    if (!soundOn || recording) return;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) { status("This browser has no audio support.", true); return; }
    ac = new AC();
    const m = ac.createGain(); m.gain.value = 0.55; m.connect(ac.destination);
    buildAudio(ac, m, t);
    if (!playing) ac.suspend();
  }

  function replay() {
    if (recording) return;
    t = 0; playing = true; startSound(); setToggle();
  }

  // ---------- video export ----------
  function pickMime() {
    const list = ["video/mp4;codecs=avc1.42E01E,mp4a.40.2", "video/mp4", "video/webm;codecs=vp9,opus", "video/webm;codecs=vp8,opus", "video/webm"];
    for (const m of list) { if (MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(m)) return m; }
    return "";
  }
  function saveBlob() {
    if (!blobUrl) return;
    const a = document.createElement("a");
    a.href = blobUrl; a.download = blobName;
    document.body.appendChild(a); a.click(); a.remove();
  }
  async function record() {
    if (recording) return;
    if (!window.MediaRecorder || !canvas.captureStream) { status("This browser cannot record video. Try Chrome or Edge.", true); return; }
    const AC = window.AudioContext || window.webkitAudioContext;
    recording = true; stopping = false;
    stopSound();
    $("ad-record").disabled = true; $("ad-toggle").disabled = true;
    status("Recording the video in real time. Keep this tab open and visible.");
    const rac = new AC();
    try { await rac.resume(); } catch (e) { /* ignore */ }
    const dest = rac.createMediaStreamDestination();
    const master = rac.createGain(); master.gain.value = 0.6; master.connect(dest);
    const stream = canvas.captureStream(30);
    dest.stream.getAudioTracks().forEach((tr) => stream.addTrack(tr));
    const mime = pickMime();
    const chunks = [];
    try {
      recorder = new MediaRecorder(stream, mime ? { mimeType: mime, videoBitsPerSecond: 6000000 } : { videoBitsPerSecond: 6000000 });
    } catch (e) {
      recording = false; $("ad-record").disabled = false; $("ad-toggle").disabled = false;
      status("Could not start the recorder in this browser.", true); return;
    }
    recorder.ondataavailable = (e) => { if (e.data && e.data.size) chunks.push(e.data); };
    recorder.onstop = () => {
      try { rac.close(); } catch (e) { /* ignore */ }
      const type = recorder.mimeType || mime || "video/webm";
      const ext = /mp4/.test(type) ? "mp4" : "webm";
      if (blobUrl) URL.revokeObjectURL(blobUrl);
      blobUrl = URL.createObjectURL(new Blob(chunks, { type }));
      blobName = `${SLUG}.${ext}`;
      recording = false; playing = false; t = total;
      $("ad-record").disabled = false; $("ad-toggle").disabled = false;
      const sv = $("ad-save"); if (sv) sv.hidden = false;
      setToggle(); saveBlob();
      status(`Video ready: ${blobName}. If the download did not start, press Save video.`);
    };
    t = 0; playing = true;
    buildAudio(rac, master, 0);
    recorder.start(250);
    setToggle();
  }

  // ---------- controls ----------
  $("ad-toggle").addEventListener("click", () => {
    if (recording) return;
    if (t >= total) { replay(); return; }
    playing = !playing;
    if (ac) { playing ? ac.resume() : ac.suspend(); }
    else if (playing && soundOn) startSound();
    setToggle();
  });
  $("ad-replay").addEventListener("click", replay);
  $("ad-sound").addEventListener("click", () => {
    soundOn = !soundOn;
    const b = $("ad-sound"); b.textContent = soundOn ? "Sound: on" : "Sound: off"; b.setAttribute("aria-pressed", String(soundOn));
    if (soundOn && playing) startSound(); else stopSound();
  });
  $("ad-record").addEventListener("click", record);
  if ($("ad-save")) $("ad-save").addEventListener("click", saveBlob);

  // ---------- main loop ----------
  function frame(now) {
    const dt = Math.min(0.1, (now - last) / 1000); last = now;
    if (playing) {
      t += dt;
      if (!recording && t >= total) { t = total; playing = false; stopSound(); setToggle(); }
    }
    if (recording && t >= total + 0.4 && !stopping) { stopping = true; recorder.stop(); }
    draw(Math.min(t, total - 0.001));
    requestAnimationFrame(frame);
  }

  async function start() {
    try {
      await Promise.race([
        document.fonts.load(`120px "Bebas Neue"`),
        new Promise((r) => setTimeout(r, 1500)),
      ]);
      await document.fonts.load(`700 26px "Manrope"`);
    } catch (e) { /* fall back to system fonts */ }
    playing = true; setToggle();
    last = performance.now();
    requestAnimationFrame(frame);
  }
  img.onload = start;
  img.onerror = () => status("The product photo could not be loaded.", true);
  img.src = PRODUCT_SRC;
})();