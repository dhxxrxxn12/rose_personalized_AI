/* Research mode for the Rose board. External page text is only ever inserted
   with textContent; research images are loaded through Rose's image proxy. */
(function () {
  const RESEARCH_TRIGGER = /\b(?:tell\s+me\s+everything\s+about|find\s+out\s+about|deep\s+dive(?:\s+(?:into|on|about))?|look\s+into|investigate|research)\b/i;
  const BACKGROUND_CUE = /\bin\s+(?:the\s+)?background\b|\bin\s+(?:the\s+)?back[\s-]+ground\b|\bbackground\b|\bwhile\s+(?:i['’]?m|i\s+am)\s+away\b|\b(?:even\s+)?if\s+i\s+close(?:\s+(?:you|the\s+app))?\b|\bkeep\s+working\s+on\b|\brun\s+this\s+later\b|\bgo\s+ahead\s+and\s+work\s+on\b/i;
  const RESEARCH_FILLERS = new Set(['can','could','would','will','you','please','again','general','a','an','the','about','on','abt','do','some','into','for','me','tell','everything','hey','hi','rose']);
  let ctl = null, lightbox = null, reader = null, awaitingTopic = false;
  window.roseBackgroundPending = false;

  function normalizeResearchText(value) {
    return String(value || '').replace(/\bre\s+search\b/gi,'research').replace(/\breasearch\b/gi,'research');
  }
  function hasBackgroundIntent(value) {
    return BACKGROUND_CUE.test(String(value || '').replace(/\bback[\s-]+ground\b/gi, 'background'));
  }
  function hasResearchTrigger(value) { return RESEARCH_TRIGGER.test(normalizeResearchText(value)); }
  function extractResearchTopic(value) {
    const text = normalizeResearchText(value), match = RESEARCH_TRIGGER.exec(text);
    if (!match) return null;
    const rest = text.slice(0,match.index)+' '+text.slice(match.index+match[0].length);
    return (rest.match(/[\p{L}\p{N}][\p{L}\p{N}'’&+./-]*/gu)||[])
      .filter(word=>!RESEARCH_FILLERS.has(word.toLowerCase())).join(' ').trim();
  }

  function askForTopic() {
    awaitingTopic = true;
    clearBoard();
    document.getElementById('said').textContent = 'Research';
    const card = h('div','card reply'); card.append(h('b','','Rose'),h('p','','What should I research?'));
    addCard(card); speak('What should I research?');
  }

  const style = document.createElement('style');
  style.textContent = `
    .research-section{grid-column:span 8;grid-row:span 3;overflow:auto}
    .research-section.research-images{grid-column:span 8;grid-row:span 3}
    .research-list{display:flex;flex-direction:column;gap:8px;overflow:auto;min-height:0}
    .research-fact,.research-entry{padding:8px 0;border-top:1px solid var(--line);color:#ded0d5;font-size:12px}
    .research-source{display:inline-block;margin-left:7px;font-size:10px;color:var(--rose-soft);text-decoration:none;border-bottom:1px solid #ff9db266}
    .research-source:hover{border-bottom-color:var(--rose-soft)}
    .research-meta{color:var(--faint);font-size:10px;margin:3px 0 6px}
    .research-actions{display:flex;gap:8px;align-items:center;margin-top:5px}
    .research-actions button{font-size:10px;padding:4px 7px}
    .research-gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:8px;overflow:auto}
    .research-thumb{border:1px solid var(--line);background:var(--surface-2);padding:0;cursor:pointer;min-width:0;color:var(--text);text-align:left}
    .research-thumb img{display:block;width:100%;height:95px;object-fit:cover}
    .research-thumb span{display:block;padding:5px 7px;font-size:10px;line-height:1.35}
    .research-reader{grid-column:span 12;grid-row:span 5;min-height:300px;overflow:auto}
    .research-lightbox{position:fixed;inset:4vh 5vw;z-index:20;background:#10090d;border:1px solid var(--line-bright);box-shadow:0 12px 70px #000d;padding:18px;overflow:auto}
    .research-reader-head{display:flex;justify-content:space-between;gap:14px;align-items:flex-start;position:sticky;top:-18px;background:#10090d;padding:4px 0 10px;z-index:1}
    .research-reader h2{font:700 20px var(--cond);margin:0;color:var(--text)}
    .research-reader pre{white-space:pre-wrap;overflow-wrap:anywhere;color:#ded0d5;font:12px/1.65 var(--mono)}
    .research-lightbox{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:9px;text-align:center}
    .research-lightbox img{max-width:100%;max-height:68vh;object-fit:contain}
    .research-lightbox p{margin:0;color:#ded0d5}
    .research-library-row{display:flex;justify-content:space-between;align-items:center;gap:10px;border-top:1px solid var(--line);padding:10px 0}
    .research-library-row .meta{color:var(--faint);font-size:10px}
    @media(max-width:800px){.research-section,.research-section.research-images,.research-reader{grid-column:span 6;grid-row:auto;min-height:150px}.research-lightbox{inset:6vh 4vw;padding:12px}}
  `;
  document.head.append(style);

  // Capture submit before the page's ordinary chat handler. Research stays Gemini-only.
  document.addEventListener('submit', (e) => {
    if (!e.target || e.target.id !== 'f') return;
    const input = document.getElementById('in');
    const raw = input.value.trim();
    if (!raw) return;
    if (window.roseBackgroundPending) return;
    if (hasBackgroundIntent(raw) && hasResearchTrigger(raw)) return; // Rose's job route handles it.
    if (!awaitingTopic && !hasResearchTrigger(raw)) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    input.value = '';
    input.blur();
    document.body.classList.remove('typing');
    const topic = awaitingTopic ? (extractResearchTopic(raw) || raw) : extractResearchTopic(raw);
    awaitingTopic = false;
    if (!topic) { askForTopic(); return; }
    research(topic);
  }, true);

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (lightbox) closeOverlay('lightbox');
      else if (reader) closeOverlay('reader');
      else if (ctl) ctl.abort();
    }
  });

  function safeUrl(value) {
    try { const u = new URL(value, location.href); return ['http:', 'https:'].includes(u.protocol) ? u.href : ''; }
    catch (_) { return ''; }
  }
  function imageProxy(value) {
    const url = safeUrl(value);
    return url ? '/research/img?u=' + encodeURIComponent(url) : '';
  }
  function footerLink(url, label='Source') {
    const href = safeUrl(url);
    if (!href) return document.createTextNode('');
    const a = h('a', 'research-source', label);
    a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer';
    return a;
  }
  function makeSection(title, extra='') {
    const card = h('section', 'card research-section ' + extra);
    card.append(h('b', '', title));
    return card;
  }
  function note(card, text) {
    const line = h('div', 'note', text);
    card.append(line);
  }
  function renderKeyFacts(items, gen) {
    if (!items || !items.length || gen !== boardGen) return;
    const card = makeSection('Key Facts'), list = h('div', 'research-list');
    items.forEach(item => {
      const row = h('div', 'research-fact');
      row.append(document.createTextNode(item.text || ''));
      row.append(footerLink(item.source_url));
      list.append(row);
    });
    card.append(list); addCard(card);
  }
  function openLightbox(item) {
    closeOverlay('reader');
    const box = h('div', 'research-lightbox');
    box.setAttribute('role', 'dialog'); box.setAttribute('aria-modal', 'true');
    const close = h('button', 'ghost', 'Close'); close.type = 'button'; close.onclick = () => closeOverlay('lightbox');
    const img = h('img'); img.alt = item.caption || 'Research image'; img.src = imageProxy(item.thumb || item.url);
    img.onerror = () => { img.removeAttribute('src'); img.alt = 'Image unavailable'; };
    box.append(close, img, h('b', '', item.caption || 'Research image'));
    if (item.credit) box.append(h('p', '', 'Credit: ' + item.credit));
    if (item.license) box.append(h('p', '', 'License: ' + item.license));
    box.append(footerLink(item.source_url, 'Image source'));
    document.body.append(box); lightbox = box;
  }
  function renderImages(items, gen) {
    if (!items || !items.length || gen !== boardGen) return;
    const card = makeSection('Images', 'research-images'), gallery = h('div', 'research-gallery');
    items.forEach(item => {
      const button = h('button', 'research-thumb'); button.type = 'button';
      button.setAttribute('aria-label', 'View image: ' + (item.caption || 'Research image'));
      const img = h('img'); img.loading = 'lazy'; img.alt = item.caption || '';
      img.src = imageProxy(item.thumb || item.url);
      img.onerror = () => button.remove();
      button.append(img, h('span', '', item.caption || 'View image'));
      button.onclick = () => openLightbox(item);
      gallery.append(button);
    });
    card.append(gallery);
    const credits = h('div', 'note');
    items.forEach((item, index) => { if (index) credits.append(document.createTextNode(' · ')); credits.append(footerLink(item.source_url, 'Source ' + (index + 1))); });
    card.append(credits);
    addCard(card);
  }
  function openReader(title, text, source) {
    closeOverlay('lightbox');
    closeOverlay('reader');
    const panel = h('section', 'card research-reader');
    panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-modal', 'true');
    const head = h('div', 'research-reader-head'), titleEl = h('h2', '', title || 'Source reader');
    const controls = h('div', 'research-actions');
    if (source) controls.append(footerLink(source, 'Open original'));
    const close = h('button', 'ghost', 'Close'); close.type = 'button'; close.onclick = () => closeOverlay('reader');
    controls.append(close); head.append(titleEl, controls);
    panel.append(head, h('pre', '', text || 'No extracted text was saved for this source.'));
    addCard(panel); reader = panel;
    panel.scrollTop = 0;
  }
  function readButton(item) {
    const button = h('button', 'ghost', 'Read here'); button.type = 'button';
    button.onclick = () => openReader(item.title, item.reader_text || item.excerpt, item.url);
    return button;
  }
  function renderDocuments(items, gen) {
    if (!items || !items.length || gen !== boardGen) return;
    const card = makeSection('Documents'), list = h('div', 'research-list');
    items.forEach(item => {
      const row = h('article', 'research-entry');
      row.append(h('b', '', item.title || 'Document'));
      const meta = [item.publisher, item.date, item.type].filter(Boolean).join(' · ');
      if (meta) row.append(h('div', 'research-meta', meta));
      if (item.takeaways && item.takeaways.length) {
        const ul = document.createElement('ul');
        item.takeaways.forEach(point => ul.append(h('li', '', point)));
        row.append(ul);
      }
      const actions = h('div', 'research-actions'); actions.append(readButton(item), footerLink(item.url));
      row.append(actions); list.append(row);
    });
    card.append(list); addCard(card);
  }
  function renderSites(items, gen) {
    if (!items || !items.length || gen !== boardGen) return;
    const card = makeSection('Sites'), list = h('div', 'research-list');
    items.forEach(item => {
      const row = h('article', 'research-entry');
      const heading = h('div', 'research-actions');
      const favicon = h('img'); favicon.width = 18; favicon.height = 18; favicon.alt = '';
      favicon.src = imageProxy('https://' + (item.domain || '') + '/favicon.ico');
      favicon.onerror = () => favicon.remove();
      heading.append(favicon, h('b', '', item.title || item.domain || 'Website'));
      row.append(heading, h('div', 'research-meta', item.domain || ''));
      if (item.extract) row.append(h('p', '', item.extract));
      if (item.why_relevant) row.append(h('p', '', item.why_relevant));
      const actions = h('div', 'research-actions');
      actions.append(readButton(item), footerLink(item.url, 'Open original'));
      row.append(actions); list.append(row);
    });
    card.append(list); addCard(card);
  }
  function renderForYou(items, gen) {
    if (!items || !items.length || gen !== boardGen) return;
    const card = makeSection('For You'), list = document.createElement('ul');
    items.forEach(point => list.append(h('li', '', point)));
    card.append(list); addCard(card);
  }
  function renderSchema(schema, gen) {
    if (!schema) return;
    renderKeyFacts(schema.key_facts, gen);
    renderImages(schema.images, gen);
    renderDocuments(schema.documents, gen);
    renderSites(schema.sites, gen);
    renderForYou(schema.for_you, gen);
  }
  function closeOverlay(which) {
    if (which === 'reader' && reader) { reader.remove(); reader = null; }
    if (which === 'lightbox' && lightbox) { lightbox.remove(); lightbox = null; }
  }
  function sourcesCard(list) {
    if (!list || !list.length) return;
    const card = h('div', 'card text');
    card.dataset.l = 'Sources';
    card.append(h('b', '', 'Sources (' + list.length + ')'));
    const p = h('p', '');
    list.forEach((source, i) => {
      const href = safeUrl(source.url);
      if (!href) return;
      const a = h('a', '', (i + 1) + '  ' + (source.title || new URL(href).hostname));
      a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer';
      a.style.color = 'var(--text)';
      p.append(a, document.createElement('br'));
    });
    if (p.childNodes.length) { card.append(p); addCard(card); }
  }

  // Retain the previous generic card event renderer for clients with cached events.
  function noteLegacy(el, text) {
    const old = el.querySelector('.note');
    if (old) old.remove();
    el.append(h('div', 'note', text));
  }
  function showLegacyCard(card, gen) {
    if (card.type === 'image' && typeof addImage === 'function') { addImage(card, gen); return; }
    if (typeof renderCard !== 'function') return;
    const el = renderCard(card);
    if (!el) return;
    if (card.source) noteLegacy(el, 'Source // ' + card.source);
    else if (card.type === 'text') el.append(h('div', 'note', 'Source // research'));
    addCard(el);
  }

  async function research(topic) {
    if (busy) { document.getElementById('act').textContent = 'Still working on your last message...'; return; }
    busy = true;
    clearBoard();
    document.getElementById('said').textContent = 'Research: ' + topic;
    const brain = document.getElementById('brain');
    brain.textContent = 'Gemini'; brain.className = 'on';
    orb.classList.add('thinking');
    const gen = boardGen;
    ctl = new AbortController();
    const act = document.getElementById('act');
    const loading = h('div', 'card text loadingcard');
    loading.dataset.l = 'Loading // research';
    loading.append(h('b', '', topic || 'Research'), h('p', '', 'Searching the web, reading sources, building the board.'));
    addCard(loading);
    const dropLoading = () => { if (loading.parentNode) loading.remove(); };
    let idle;
    const bump = () => { clearTimeout(idle); idle = setTimeout(() => ctl && ctl.abort(), 90000); };
    try {
      bump();
      const response = await fetch('/research_stream', {
        method: 'POST', signal: ctl.signal,
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ topic }),
      });
      if (!response.ok || !response.body) {
        const error = await response.json().catch(() => ({}));
        if (error.provider && window.setProvider) window.setProvider(error.provider);
        throw new Error(error.error || 'Request failed');
      }
      const stream = response.body.getReader(), decoder = new TextDecoder();
      let buffer = '';
      for (;;) {
        const { value, done } = await stream.read();
        bump();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let index;
        while ((index = buffer.indexOf('\n')) >= 0) {
          const line = buffer.slice(0, index).trim(); buffer = buffer.slice(index + 1);
          if (!line) continue;
          const event = JSON.parse(line);
          if (gen !== boardGen) return;
          if (event.error) throw new Error(event.error);
          if (event.done) {
            continue;
          }
          if (event.sources || event.summary || event.section || event.fallback || event.card) dropLoading();
          if (event.stage) act.textContent = event.stage + '...';
          if (event.sources) sourcesCard(event.sources);
          if (event.summary) {
            const card = h('div', 'card reply');
            card.dataset.l = 'Rose // research';
            card.append(h('b', '', topic), h('p', '', event.summary));
            if (event.built_without_google_search) card.append(h('div', 'note', 'built without Google Search'));
            addCard(card);
            speak(event.summary);
          }
          if (event.section === 'key_facts') renderKeyFacts(event.items, gen);
          if (event.section === 'images') renderImages(event.items, gen);
          if (event.section === 'documents') renderDocuments(event.items, gen);
          if (event.section === 'sites') renderSites(event.items, gen);
          if (event.section === 'for_you') renderForYou(event.items, gen);
          if (event.fallback) {
            const card = h('div', 'card text'); card.append(h('b', '', 'Research note'), h('p', '', event.fallback)); addCard(card);
          }
          if (event.card) showLegacyCard(event.card, gen);
        }
      }
    } catch (error) {
      dropLoading();
      const message = error.name === 'AbortError' ? 'Research stopped.' : error.message;
      const card = h('div', 'card err text');
      card.append(h('b', '', 'Research'), h('p', '', message)); addCard(card);
      speak(message);
    } finally {
      dropLoading();
      clearTimeout(idle); ctl = null; busy = false;
      if (window.refreshQuota) window.refreshQuota();
      act.textContent = ''; orb.classList.remove('thinking');
    }
  }

  function renderSaved(entry) {
    clearBoard();
    document.getElementById('said').textContent = 'Library: ' + (entry.topic || 'Research');
    const schema = entry.schema || {};
    if (schema.summary) {
      const summary = h('div', 'card reply');
      summary.append(h('b', '', entry.topic || 'Research'), h('p', '', schema.summary));
      if (schema.search_method === 'built without Google Search') summary.append(h('div', 'note', schema.search_method));
      addCard(summary);
    }
    renderSchema(schema, boardGen);
    if (entry.date) {
      const dateCard = h('div', 'card text'); dateCard.append(h('b', '', 'Saved'), h('p', '', entry.date)); addCard(dateCard);
    }
    sourcesCard(entry.sources || (schema.key_facts || []).map(fact => ({title: fact.source_url, url: fact.source_url})));
  }
  async function showLibrary() {
    if (busy) return;
    clearBoard(); document.getElementById('said').textContent = 'Research Library';
    const card = h('div', 'card research-section'); card.style.gridColumn = 'span 10'; card.style.gridRow = 'span 6';
    card.append(h('b', '', 'Library'));
    const list = h('div', 'research-list'); card.append(list); addCard(card);
    try {
      const response = await fetch('/research/library');
      const data = await response.json();
      const entries = data.researches || [];
      if (!entries.length) { list.append(h('p', '', 'Finished research will appear here.')); return; }
      entries.forEach(entry => {
        const row = h('div', 'research-library-row');
        const info = h('div', ''); info.append(h('b', '', entry.topic || 'Research'), h('div', 'meta', entry.date || ''));
        if (entry.summary) info.append(h('div', 'research-meta', entry.summary));
        const open = h('button', 'ghost', 'Open'); open.type = 'button'; open.onclick = async () => {
          try {
            const detail = await fetch('/research/library/' + encodeURIComponent(entry.id));
            const data = await detail.json(); if (data.research) renderSaved(data.research);
          } catch (_) {}
        };
        row.append(info, open); list.append(row);
      });
    } catch (_) { list.append(h('p', '', 'The research library could not be loaded.')); }
  }
  const libraryButton = document.getElementById('researchlibb');
  if (libraryButton) libraryButton.addEventListener('click', showLibrary);

  window.roseResearch = research;
  window.showResearchLibrary = showLibrary;
  window.roseOpenResearch = async function (request) {
    try {
      const list = await (await fetch('/research/library')).json();
      const entries = list.researches || [];
      if (!entries.length) return false;
      const stop = new Set(['bring','up','that','the','report','reports','research','library','you','gave',
        'me','earlier','open','show','pull','please','about','on','a','an','my','our','again','from','before']);
      const keys = (String(request || '').toLowerCase().match(/[a-z0-9]+/g) || [])
        .filter(word => word.length > 2 && !stop.has(word));
      let best = entries[0], score = -1;
      for (const entry of entries) {
        const hay = ((entry.topic || '') + ' ' + (entry.summary || '')).toLowerCase();
        const hits = keys.reduce((n, word) => n + (hay.includes(word) ? 1 : 0), 0);
        if (hits > score) { score = hits; best = entry; }
      }
      if (keys.length && score <= 0) return false;
      const detail = await (await fetch('/research/library/' + encodeURIComponent(best.id))).json();
      if (!detail.research) return false;
      renderSaved(detail.research);
      return true;
    } catch (_) { return false; }
  };
})();
