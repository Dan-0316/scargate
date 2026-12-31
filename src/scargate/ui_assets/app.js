(function () {
  'use strict';

  const SVG_NS = (document.querySelector('svg') && document.querySelector('svg').namespaceURI) || '';

  const STATE = {
    data: null,
    view: 'home', // home | home:evidence | home:scars | gates | compose | compose:agents | compose:soft | clients | clients:health
    gateFilter: 'all', // all | enforce | shadow | candidate | retired
    gateQuery: '',
    selectedGateKey: null,
    gateViewMode: 'list', // list | detail
    expandedClients: {},
    homeStatsOpen: false,
    reconcileOpen: false,
    sidebarCollapsed: false,
    theme: 'auto', // auto | light | dark
    pendingConfirm: null,
    refineState: {
      gateKey: null,
      loading: false,
      error: '',
      previewId: null,
      result: null,
      pickIndex: 0,
      showRawDiff: false,
      receipt: null,
    },
    pinState: {
      rule: '',
      scope: 'global',
      provider: '',
      previewId: null,
      result: null,
      stale: false,
      loading: false,
      error: '',
      receipt: null,
    },
    drawer: {
      open: false,
      loading: false,
      reqSeq: 0,
      status: '',
      record: null,
      candidates: [],
      error: '',
      showMore: false,
      markedFpGateId: '',
    },
    cmdk: {
      open: false,
      query: '',
      activeIdx: 0,
      ambiguous: null,
      lookupError: '',
      loading: false,
    },
    aboutOpen: false,
    toastTimer: null,
    toastPaused: false,
    toastTone: '',
  };

  const THEME_STORAGE_KEY = 'scargate-color-scheme';
  const SUPPORTS_POPOVER = Object.hasOwn(HTMLElement.prototype, 'popover');

  function supportsTopLayerExit() {
    return Boolean(
      window.CSS &&
      typeof window.CSS.supports === 'function' &&
      window.CSS.supports('overlay', 'auto') &&
      window.CSS.supports('transition-behavior', 'allow-discrete')
    );
  }

  function openModalDialog(dialog) {
    if (!dialog) return;
    dialog.removeAttribute('data-closing');
    if (dialog.open) return;
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
  }

  async function closeModalDialog(dialog) {
    if (!dialog || !dialog.open) return;
    if (dialog.hasAttribute('data-closing')) return;
    if (!supportsTopLayerExit() && typeof dialog.getAnimations === 'function') {
      dialog.setAttribute('data-closing', '');
      const anims = dialog.getAnimations({ subtree: true });
      if (anims.length > 0) {
        await Promise.race([
          Promise.allSettled(anims.map(function (a) { return a.finished; })),
          new Promise(function (resolve) { setTimeout(resolve, 400); }),
        ]);
      }
      if (!dialog.hasAttribute('data-closing')) return;
      dialog.removeAttribute('data-closing');
    }
    if (typeof dialog.close === 'function') dialog.close();
    else dialog.removeAttribute('open');
  }

  /* ---------- Safe DOM & SVG Builders (zero raw HTML parsing) ---------- */

  function h(tag, props, children) {
    const el = document.createElement(tag);
    if (props) {
      Object.keys(props).forEach(function (k) {
        const v = props[k];
        if (v === undefined || v === null || v === false) return;
        if (k === 'className') el.className = String(v);
        else if (k === 'text') el.textContent = String(v);
        else if (k === 'value') el.value = String(v);
        else if (k === 'dataset' && typeof v === 'object') {
          Object.keys(v).forEach(function (dk) {
            if (v[dk] !== undefined && v[dk] !== null) el.dataset[dk] = String(v[dk]);
          });
        } else if (k === 'disabled' || k === 'hidden' || k === 'open' || k === 'selected') {
          el[k] = Boolean(v);
        } else {
          el.setAttribute(k, String(v));
        }
      });
    }
    appendNodes(el, children);
    return el;
  }

  function svgEl(tag, attrs, children) {
    const el = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        const v = attrs[k];
        if (v === undefined || v === null || v === false) return;
        if (k === 'text') el.textContent = String(v);
        else el.setAttribute(k, String(v));
      });
    }
    appendNodes(el, children);
    return el;
  }

  function appendNodes(parent, children) {
    if (children === undefined || children === null || children === false) return;
    if (Array.isArray(children)) {
      children.forEach(function (c) { appendNodes(parent, c); });
      return;
    }
    if (typeof children === 'string' || typeof children === 'number') {
      parent.appendChild(document.createTextNode(String(children)));
      return;
    }
    parent.appendChild(children);
  }

  function setChildren(el, children) {
    if (!el) return;
    while (el.firstChild) el.removeChild(el.firstChild);
    appendNodes(el, children);
  }

  function iconSvg(name) {
    const defs = {
      home: [['rect', { x: 3, y: 3, width: 6, height: 6, rx: 1.5 }], ['rect', { x: 11, y: 3, width: 6, height: 6, rx: 1.5 }], ['rect', { x: 3, y: 11, width: 6, height: 6, rx: 1.5 }], ['rect', { x: 11, y: 11, width: 6, height: 6, rx: 1.5 }]],
      gates: [['path', { d: 'M4 17V5.5A2.5 2.5 0 0 1 6.5 3H11M14 3h-.5A2.5 2.5 0 0 1 16 5.5V17' }], ['path', { d: 'M9.5 11.5H16' }]],
      compose: [['path', { d: 'M10 4v12M4 10h12' }]],
      clients: [['rect', { x: 3, y: 4, width: 14, height: 10, rx: 2 }], ['path', { d: 'M7 17h6M10 14v3' }]],
      refresh: [['path', { d: 'M16 10a6 6 0 1 1-1.7-4.2L16 7.5' }], ['path', { d: 'M16 3.5v4h-4' }]],
      chevRight: [['path', { d: 'M7.5 5.5L12 10l-4.5 4.5' }]],
      chevDown: [['path', { d: 'M5.5 7.5L10 12l4.5-4.5' }]],
      copy: [['rect', { x: 7, y: 7, width: 9, height: 9, rx: 1.5 }], ['path', { d: 'M5 13H4.5A1.5 1.5 0 0 1 3 11.5v-7A1.5 1.5 0 0 1 4.5 3h7A1.5 1.5 0 0 1 13 4.5V5' }]],
      check: [['path', { d: 'M4.5 10.5L8.2 14.2L15.5 6.5' }]],
      arrowRight: [['path', { d: 'M4 10h12M11.5 5.5L16 10l-4.5 4.5' }]],
    };
    const shapes = defs[name] || [];
    return svgEl('svg', {
      viewBox: '0 0 20 20',
      fill: 'none',
      stroke: 'currentColor',
      'stroke-width': '1.65',
      'stroke-linecap': 'round',
      'stroke-linejoin': 'round',
      'aria-hidden': 'true',
    }, shapes.map(function (s) { return svgEl(s[0], s[1]); }));
  }

  /* ---------- Utilities & API ---------- */

  function gateKey(g) {
    return String(g.scope || 'global') + '::' + String(g.id || '');
  }

  function gateTitle(g) {
    return (g && g.title && g.title !== g.id) ? g.title : String((g && g.id) || '');
  }

  function clientDisplayName(c) {
    const map = {
      codex: 'ChatGPT / Codex',
      claude: 'Claude Code',
      qoder: 'Qoder CLI',
      antigravity: 'Antigravity (Gemini)',
      dsh: 'DeepSeek Harness (DSH)',
      cursor: 'Cursor',
    };
    return map[c] || String(c || '');
  }

  function modeZh(mode, action) {
    if (mode === 'enforce') {
      if (action === 'hint') return '提醒';
      if (action === 'ask') return '确认';
      return '拦截';
    }
    const map = { shadow: '观察', candidate: '待确认', approved: '已批准', retired: '已退役', hint: '提醒' };
    return map[mode] || String(mode || '');
  }

  function clientModeZh(m) {
    if (m === 'enforce') return '强制生效';
    if (m === 'shadow') return '影子观察';
    if (m === 'off') return '已关闭';
    return String(m || '影子观察');
  }

  function verdictInfo(v) {
    const map = {
      verified_save: ['局部恢复已核验', 'text-ok'],
      false_positive: ['已标记误拦', 'text-danger'],
      bypass: ['检测到绕过', 'text-danger'],
      unresolved_stop: ['未正常收尾', 'text-danger'],
      pending: ['待核验', 'text-warn'],
      ask_approved: ['人工批准放行', 'text-warn'],
      shadow_hit: ['影子命中', 'text-muted'],
      hint_sent: ['已发送提醒', 'text-muted'],
    };
    return map[v] || [String(v || ''), 'text-muted'];
  }

  function controlNotice(bt) {
    if (bt && bt.verdict === 'insufficient_controls') {
      return h('div', { className: 'notice-box is-warn', text: '留出会话缺少应放行的样本。请核对通配符范围和 must_allow，再用 scar review 复核。' });
    }
    if (!bt || !bt.overall || !bt.overall.controls) return null;
    const conflicts = bt.overall.conflicts;
    const sample = (bt.counterexamples || [])[0];
    return h('div', {
      className: 'notice-box' + (conflicts ? ' is-danger' : ''),
      text: '应放行样本 ' + bt.overall.controls + ' 次，冲突 ' + conflicts + ' 次。' +
        (sample ? '例如 ' + (sample.preview || sample.event_id) + '。请先修正规则，或用 scar review 复核。' : ''),
    });
  }

  function shortTs(ts) {
    const s = String(ts || '');
    const m = s.match(/(\d{2}:\d{2}:\d{2})/);
    if (m) return m[1];
    return s.slice(0, 16) || '—';
  }

  function dismissToast() {
    const bar = document.getElementById('toast-bar');
    if (!bar) return;
    if (STATE.toastTimer) {
      clearTimeout(STATE.toastTimer);
      STATE.toastTimer = null;
    }
    STATE.toastPaused = false;
    if (SUPPORTS_POPOVER && typeof bar.hidePopover === 'function') {
      if (bar.matches(':popover-open')) {
        try { bar.hidePopover(); } catch (_e) { /* ignore */ }
      }
    }
    bar.classList.remove('is-open');
  }

  function scheduleToastDismiss() {
    if (STATE.toastTimer) {
      clearTimeout(STATE.toastTimer);
      STATE.toastTimer = null;
    }
    if (STATE.toastTone === 'error' || STATE.toastTone === 'warn' || STATE.toastPaused) return;
    STATE.toastTimer = setTimeout(function () {
      const bar = document.getElementById('toast-bar');
      if (bar && bar.contains(document.activeElement)) return;
      dismissToast();
    }, 3400);
  }

  function announceNotification(msg) {
    if (typeof document.ariaNotify === 'function') {
      try {
        document.ariaNotify(String(msg || ''));
        return;
      } catch (_e) {
        /* fallback to live region below */
      }
    }
    const live = document.getElementById('toast-live');
    if (live) {
      live.textContent = '';
      setTimeout(function () { live.textContent = String(msg || ''); }, 16);
    }
  }

  function showToast(msg, tone) {
    const bar = document.getElementById('toast-bar');
    if (!bar) return;
    if (STATE.toastTimer) clearTimeout(STATE.toastTimer);
    STATE.toastTone = tone || '';
    STATE.toastPaused = false;
    bar.className = 'local-toast' + (tone ? ' is-' + tone : '');
    setChildren(bar, [
      h('span', { text: msg }),
      h('button', {
        type: 'button',
        className: 'btn-icon',
        popovertarget: 'toast-bar',
        popovertargetaction: 'hide',
        dataset: { uiCmd: 'dismiss-toast' },
        'aria-label': '关闭提示',
      }, iconSvg('check')),
    ]);
    if (SUPPORTS_POPOVER && typeof bar.showPopover === 'function') {
      if (!bar.matches(':popover-open')) {
        try { bar.showPopover(); } catch (_e) { bar.classList.add('is-open'); }
      }
    } else {
      bar.classList.add('is-open');
    }
    announceNotification(msg);
    scheduleToastDismiss();
  }

  async function apiGet(path) {
    const r = await fetch(path, {
      credentials: 'same-origin',
      headers: { 'Accept': 'application/json' },
    });
    let payload = null;
    try { payload = await r.json(); } catch (_e) { payload = null; }
    if (r.status === 403) {
      throw new Error('本地会话凭证失效，请在终端重新运行 scar ui 打开页面。');
    }
    return { status: r.status, ok: r.ok, data: payload };
  }

  async function apiPost(body) {
    const r = await fetch('/api/action', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
      body: JSON.stringify(body),
    });
    let data = null;
    try { data = await r.json(); } catch (_e) { data = null; }
    if (r.status === 403) {
      throw new Error('本地会话凭证失效，请在终端重新运行 scar ui 打开页面。');
    }
    if (!r.ok) {
      throw new Error((data && data.error) || ('请求失败 (' + r.status + ')'));
    }
    if (data && Array.isArray(data.warnings) && data.warnings.length) {
      showToast(data.warnings.join('；'), 'warn');
    }
    return data;
  }

  async function copyInPlace(text, btn) {
    let copied = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        copied = true;
      }
    } catch (_e) {
      copied = false;
    }
    if (!copied) {
      const ta = h('textarea', { className: 'sr-only', text: text });
      document.body.appendChild(ta);
      ta.select();
      try { copied = document.execCommand('copy'); } catch (_e2) { copied = false; }
      document.body.removeChild(ta);
    }
    if (copied && btn) {
      const origChildren = Array.from(btn.childNodes);
      setChildren(btn, iconSvg('check'));
      btn.classList.add('text-ok');
      setTimeout(function () {
        btn.classList.remove('text-ok');
        setChildren(btn, origChildren);
      }, 1200);
    } else if (!copied) {
      showToast('浏览器未允许自动复制，请手动选中复制。', 'warn');
    }
  }

  function applyTheme(theme, persist) {
    const norm = (theme === 'light' || theme === 'dark') ? theme : 'auto';
    STATE.theme = norm;
    const root = document.documentElement;
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (norm === 'auto') {
      root.removeAttribute('data-theme');
      if (meta) meta.setAttribute('content', 'light dark');
    } else {
      root.setAttribute('data-theme', norm);
      if (meta) meta.setAttribute('content', norm);
    }
    if (persist) {
      try {
        if (norm === 'auto') localStorage.removeItem(THEME_STORAGE_KEY);
        else localStorage.setItem(THEME_STORAGE_KEY, norm);
      } catch (_e) { /* storage blocked */ }
    }
    const lbl = document.getElementById('theme-label');
    if (lbl) lbl.textContent = norm === 'auto' ? '自动' : (norm === 'dark' ? '深色' : '浅色');
  }

  /* ---------- Bespoke Data-Driven SVG Graphics (zero fake charts) ---------- */

  function buildHeroGateFlowSvg(totals) {
    const blocked = Number((totals && totals.blocked) || 0);
    const saves = Number((totals && totals.verified_saves) || 0);
    const shadowHits = Number((totals && totals.shadow_hits) || 0);
    const others = Math.max(0, blocked - saves);

    const defs = svgEl('defs', null, [
      svgEl('pattern', { id: 'eng-grid', width: 24, height: 24, patternUnits: 'userSpaceOnUse' }, [
        svgEl('path', { d: 'M 24 0 L 0 0 0 24', fill: 'none', stroke: '#FFFFFF', 'stroke-opacity': '0.06', 'stroke-width': 1 }),
      ]),
      svgEl('radialGradient', { id: 'grid-fade', cx: '46%', cy: '50%', r: '54%' }, [
        svgEl('stop', { offset: '0%', 'stop-color': '#FFFFFF', 'stop-opacity': 1 }),
        svgEl('stop', { offset: '100%', 'stop-color': '#FFFFFF', 'stop-opacity': 0 }),
      ]),
      svgEl('mask', { id: 'grid-mask' }, [svgEl('rect', { width: 460, height: 300, fill: 'url(#grid-fade)' })]),
      svgEl('linearGradient', { id: 'in-grad', x1: 0, y1: 0, x2: 1, y2: 0 }, [
        svgEl('stop', { offset: '0%', 'stop-color': '#8FAAC0', 'stop-opacity': '0.08' }),
        svgEl('stop', { offset: '100%', 'stop-color': '#DCEBF0', 'stop-opacity': '0.42' }),
      ]),
      svgEl('linearGradient', { id: 'ok-grad', x1: 0, y1: 0, x2: 1, y2: 0 }, [
        svgEl('stop', { offset: '0%', 'stop-color': '#8EDAC8', 'stop-opacity': '0.95' }),
        svgEl('stop', { offset: '100%', 'stop-color': '#5AC1AA', 'stop-opacity': '0.30' }),
      ]),
      svgEl('linearGradient', { id: 'other-grad', x1: 0, y1: 0, x2: 1, y2: 0 }, [
        svgEl('stop', { offset: '0%', 'stop-color': '#7896AA', 'stop-opacity': '0.68' }),
        svgEl('stop', { offset: '100%', 'stop-color': '#7896AA', 'stop-opacity': '0.14' }),
      ]),
    ]);

    const layers = [
      defs,
      svgEl('rect', { x: 0, y: 0, width: 460, height: 300, fill: 'url(#eng-grid)', mask: 'url(#grid-mask)' }),
      svgEl('line', { x1: 196, y1: 20, x2: 196, y2: 32, stroke: '#8EDAC8', 'stroke-opacity': '0.45', 'stroke-width': 1.2 }),
      svgEl('line', { x1: 196, y1: 268, x2: 196, y2: 280, stroke: '#FFFFFF', 'stroke-opacity': '0.2', 'stroke-width': 1.2 }),
    ];

    if (blocked > 0) {
      const totalH = 114;
      const topY = 94;
      const okH = saves > 0 ? Math.max(18, Math.min(totalH - (others > 0 ? 18 : 0), Math.round(totalH * saves / blocked))) : 0;
      const otherH = others > 0 ? (totalH - okH) : 0;

      layers.push(svgEl('path', { d: 'M 10 ' + topY + ' H 176 V ' + (topY + totalH) + ' H 10 Z', fill: 'url(#in-grad)' }));
      for (let y = topY + 14; y < topY + totalH; y += 14) {
        layers.push(svgEl('line', { x1: 18, y1: y, x2: 174, y2: y, stroke: '#E3F1F5', 'stroke-opacity': '0.22', 'stroke-width': 1 }));
      }

      if (okH > 0) {
        const y0 = topY;
        const y1 = topY + okH;
        const targetTop = 52;
        const targetBot = targetTop + okH;
        layers.push(svgEl('path', {
          d: 'M 218 ' + y0 + ' C 292 ' + y0 + ', 310 ' + targetTop + ', 434 ' + targetTop + ' L 420 ' + targetBot + ' C 314 ' + targetBot + ', 294 ' + y1 + ', 218 ' + y1 + ' Z',
          fill: 'url(#ok-grad)',
        }));
        for (let dy = 12; dy < okH; dy += 14) {
          layers.push(svgEl('path', {
            d: 'M 218 ' + (y0 + dy) + ' C 292 ' + (y0 + dy) + ', 310 ' + (targetTop + dy) + ', 428 ' + (targetTop + dy),
            stroke: '#E8FFF9', 'stroke-opacity': '0.32', 'stroke-width': 1, fill: 'none',
          }));
        }
        layers.push(svgEl('text', {
          x: 424, y: 40, 'text-anchor': 'end', fill: '#8EDAC8', 'font-size': 13, 'font-weight': 600,
          text: '合规恢复 ' + saves,
        }));
      }

      if (otherH > 0) {
        const oy0 = topY + okH + (okH > 0 ? 2 : 0);
        const oy1 = topY + totalH;
        const otTop = 250 - otherH;
        const otBot = 250;
        layers.push(svgEl('path', {
          d: 'M 218 ' + oy0 + ' C 288 ' + oy0 + ', 314 ' + otTop + ', 428 ' + otTop + ' L 418 ' + otBot + ' C 310 ' + otBot + ', 286 ' + oy1 + ', 218 ' + oy1 + ' Z',
          fill: 'url(#other-grad)',
        }));
        layers.push(svgEl('text', {
          x: 424, y: 272, 'text-anchor': 'end', fill: '#98B2C4', 'font-size': 12.5, 'font-weight': 500,
          text: '其他拦截结果 ' + others,
        }));
      }

      layers.push(svgEl('text', {
        x: 14, y: 82, fill: '#98B2C4', 'font-size': 12.5, 'font-weight': 500,
        text: '命中拦截 ' + blocked,
      }));
    } else if (shadowHits > 0) {
      layers.push(svgEl('path', { d: 'M 14 128 H 424 L 412 174 H 14 Z', fill: 'url(#other-grad)' }));
      for (let y = 138; y < 172; y += 12) {
        layers.push(svgEl('line', { x1: 20, y1: y, x2: 410, y2: y, stroke: '#DCEBF0', 'stroke-opacity': '0.24', 'stroke-width': 1, 'stroke-dasharray': '6 5' }));
      }
      layers.push(svgEl('text', { x: 420, y: 116, 'text-anchor': 'end', fill: '#8EDAC8', 'font-size': 13, 'font-weight': 500, text: '影子观察命中 ' + shadowHits }));
    } else {
      layers.push(svgEl('line', { x1: 28, y1: 150, x2: 428, y2: 150, stroke: '#98B2C4', 'stroke-opacity': '0.28', 'stroke-width': 1.2, 'stroke-dasharray': '4 6' }));
      layers.push(svgEl('text', { x: 424, y: 138, 'text-anchor': 'end', fill: '#98B2C4', 'font-size': 12.5, text: '等待拦截记录' }));
    }

    // Central 45-degree Architectural Gate Monolith
    layers.push(
      svgEl('path', { d: 'M 176 40 H 218 V 110 L 176 152 V 40 Z', fill: '#0E2231', stroke: '#A6C8DC', 'stroke-opacity': '0.35', 'stroke-width': 1.2 }),
      svgEl('path', { d: 'M 218 130 L 176 172 V 260 H 218 V 130 Z', fill: '#0E2231', stroke: '#A6C8DC', 'stroke-opacity': '0.35', 'stroke-width': 1.2 }),
      svgEl('path', { d: 'M 192 142 L 218 116 V 140 L 192 166 Z', fill: '#8EDAC8' })
    );

    return svgEl('svg', { viewBox: '0 0 460 300', fill: 'none', 'aria-hidden': 'true' }, layers);
  }

  function buildClientBusSvg(clients, clientModes, defaultMode) {
    // Dynamic pure-SVG bus: only detected/installed clients join the wheel;
    // only clients approved for active enforcement (`mounted && mode === 'enforce'`) illuminate as connected.
    const meta = {
      codex: { label: 'Codex', sub: 'ChatGPT' },
      claude: { label: 'Claude', sub: 'Anthropic' },
      qoder: { label: 'Qoder', sub: 'CLI' },
      antigravity: { label: 'Antigravity', sub: 'Gemini' },
      dsh: { label: 'DeepSeek', sub: 'DSH' },
      cursor: { label: 'Cursor', sub: 'IDE / CLI' },
    };
    const detected = (clients || []).filter(function (c) {
      return Boolean(c && (c.installed || c.mounted));
    });

    if (!detected.length) {
      const cyEmpty = 76;
      return svgEl('svg', { viewBox: '0 0 360 152', fill: 'none', 'aria-hidden': 'true' }, [
        svgEl('circle', { cx: 180, cy: cyEmpty, r: 44, stroke: 'currentColor', 'stroke-opacity': '0.07', 'stroke-width': 1 }),
        svgEl('circle', { cx: 180, cy: cyEmpty, r: 66, stroke: 'currentColor', 'stroke-opacity': '0.055', 'stroke-width': 1, 'stroke-dasharray': '3 5' }),
        svgEl('rect', { x: 150, y: cyEmpty - 29, width: 60, height: 58, rx: 14, fill: 'var(--mineral-bg)' }),
        svgEl('g', { transform: 'translate(164, ' + (cyEmpty - 16) + ')' }, [
          svgEl('path', { d: 'M3 29V8.5A5.5 5.5 0 0 1 8.5 3H17.5L11.5 9H9V29H3Z', fill: '#F2F7F8' }),
          svgEl('path', { d: 'M22.5 3H23.5A5.5 5.5 0 0 1 29 8.5V29H23V9H16.5L22.5 3Z', fill: '#F2F7F8' }),
          svgEl('path', { d: 'M18.5 15.5H23V21.5H12.5L18.5 15.5Z', fill: '#8EDAC8' }),
        ]),
        svgEl('text', {
          x: 180, y: 138, 'text-anchor': 'middle', fill: 'var(--ink-3)', 'font-size': 11,
          text: '未检测到已安装的 AI 编程客户端',
        }),
      ]);
    }

    const leftItems = [];
    const rightItems = [];
    detected.forEach(function (info, idx) {
      if (idx % 2 === 0) leftItems.push(info);
      else rightItems.push(info);
    });

    const maxRows = Math.max(leftItems.length, rightItems.length);
    const cardH = 44;
    const rowStep = maxRows >= 3 ? 77 : 76;
    const H = maxRows === 1 ? 136 : (maxRows === 2 ? 186 : 222);
    const cy = H / 2;

    const slots = [];
    function placeCol(items, side) {
      const n = items.length;
      const span = (n - 1) * rowStep;
      items.forEach(function (info, i) {
        const ty = cy - span / 2 + i * rowStep;
        const by = ty - cardH / 2;
        const hy = n === 1 ? cy : (cy + (i - (n - 1) / 2) * (n >= 3 ? 18 : 19));
        const m = meta[info.client] || { label: String(info.client || ''), sub: '' };
        if (side === 'left') {
          slots.push({ info: info, label: m.label, sub: m.sub, bx: 8, by: by, tx: 112, ty: ty, ex: 134, ey: ty, hx: 150, hy: hy });
        } else {
          slots.push({ info: info, label: m.label, sub: m.sub, bx: 248, by: by, tx: 248, ty: ty, ex: 226, ey: ty, hx: 210, hy: hy });
        }
      });
    }
    placeCol(leftItems, 'left');
    placeCol(rightItems, 'right');

    const nodes = [
      svgEl('circle', { cx: 180, cy: cy, r: 48, stroke: 'currentColor', 'stroke-opacity': '0.07', 'stroke-width': 1 }),
      svgEl('circle', { cx: 180, cy: cy, r: maxRows === 1 ? 62 : 82, stroke: 'currentColor', 'stroke-opacity': '0.055', 'stroke-width': 1, 'stroke-dasharray': '3 5' }),
      svgEl('line', { x1: 180, y1: 10, x2: 180, y2: 18, stroke: 'currentColor', 'stroke-opacity': '0.16', 'stroke-width': 1 }),
      svgEl('line', { x1: 180, y1: H - 18, x2: 180, y2: H - 10, stroke: 'currentColor', 'stroke-opacity': '0.16', 'stroke-width': 1 }),
    ];

    slots.forEach(function (sl) {
      const info = sl.info;
      const effMode = (clientModes && clientModes[info.client]) || defaultMode || 'shadow';
      const active = Boolean(info.mounted && effMode === 'enforce');
      const pathD = Math.abs(sl.ty - sl.hy) < 1
        ? ('M ' + sl.tx + ' ' + sl.ty + ' L ' + sl.hx + ' ' + sl.hy)
        : ('M ' + sl.tx + ' ' + sl.ty + ' L ' + sl.ex + ' ' + sl.ey + ' L ' + sl.hx + ' ' + sl.hy);
      const traceAttrs = {
        d: pathD,
        fill: 'none',
        stroke: active ? 'var(--brand-blade)' : 'currentColor',
        'stroke-opacity': active ? '0.95' : '0.22',
        'stroke-width': active ? 1.8 : 1.35,
        'stroke-linecap': 'round',
        'stroke-linejoin': 'round',
      };
      if (!active) traceAttrs['stroke-dasharray'] = '4 4';
      nodes.push(svgEl('path', traceAttrs));
      nodes.push(svgEl('circle', {
        cx: sl.tx, cy: sl.ty, r: 2.5,
        fill: active ? 'var(--brand-blade)' : 'currentColor',
        'fill-opacity': active ? '1' : '0.25',
      }));

      nodes.push(svgEl('rect', {
        x: sl.bx, y: sl.by, width: 104, height: cardH, rx: 10,
        fill: 'var(--surface)',
        stroke: active ? 'var(--brand-blade)' : 'var(--border-control)',
        'stroke-width': active ? 1.5 : 1,
        opacity: active ? '1' : '0.72',
      }));
      nodes.push(svgEl('circle', {
        cx: sl.bx + 12, cy: sl.by + 22, r: 3.2,
        fill: active ? 'var(--brand-blade)' : 'var(--ink-3)',
        opacity: active ? '1' : '0.32',
      }));
      nodes.push(svgEl('text', {
        x: sl.bx + 21, y: sl.by + 20.5,
        fill: active ? 'var(--ink-1)' : 'var(--ink-2)',
        opacity: active ? '1' : '0.75',
        'font-size': 11.6,
        'font-weight': 600,
        text: sl.label,
      }));
      nodes.push(svgEl('text', {
        x: sl.bx + 21, y: sl.by + 34,
        fill: 'var(--ink-3)',
        opacity: active ? '0.88' : '0.62',
        'font-size': 9.6,
        'font-weight': 500,
        text: sl.sub,
      }));
    });

    // Central Scargate Hub inside the exact same SVG coordinate space
    nodes.push(
      svgEl('rect', { x: 150, y: cy - 29, width: 60, height: 58, rx: 14, fill: 'var(--mineral-bg)' }),
      svgEl('g', { transform: 'translate(164, ' + (cy - 16) + ')' }, [
        svgEl('path', { d: 'M3 29V8.5A5.5 5.5 0 0 1 8.5 3H17.5L11.5 9H9V29H3Z', fill: '#F2F7F8' }),
        svgEl('path', { d: 'M22.5 3H23.5A5.5 5.5 0 0 1 29 8.5V29H23V9H16.5L22.5 3Z', fill: '#F2F7F8' }),
        svgEl('path', { d: 'M18.5 15.5H23V21.5H12.5L18.5 15.5Z', fill: '#8EDAC8' }),
      ])
    );

    return svgEl('svg', { viewBox: '0 0 360 ' + H, fill: 'none', 'aria-hidden': 'true' }, nodes);
  }

  function buildBacktestBarSvg(trainHits, holdoutHits, maxVal) {
    const mx = Math.max(maxVal, 1);
    const w = 240;
    const tw = trainHits > 0 ? Math.max(10, Math.round((trainHits / mx) * w)) : 0;
    const hw = holdoutHits > 0 ? Math.max(10, Math.round((holdoutHits / mx) * w)) : 0;
    const nodes = [
      svgEl('rect', { x: 0, y: 2, width: w, height: 7, rx: 2, fill: 'var(--surface-inset)' }),
      svgEl('rect', { x: 0, y: 15, width: w, height: 7, rx: 2, fill: 'var(--surface-inset)' }),
    ];
    if (tw > 0) {
      const cut = Math.max(0, tw - 5);
      nodes.push(svgEl('polygon', { points: '0,2 ' + tw + ',2 ' + cut + ',9 0,9', fill: 'var(--bar-train)' }));
    }
    if (hw > 0) {
      const cut = Math.max(0, hw - 5);
      nodes.push(svgEl('polygon', { points: '0,15 ' + hw + ',15 ' + cut + ',22 0,22', fill: 'var(--bar-holdout)' }));
    }
    return svgEl('svg', { viewBox: '0 0 ' + w + ' 24', fill: 'none', preserveAspectRatio: 'none', 'aria-hidden': 'true' }, nodes);
  }

  function buildBudgetBladesSvg(activeCount, budgetMax) {
    const total = Math.max(1, Number(budgetMax || 15));
    const w = 14;
    const gap = 7;
    const x0 = 4;
    const blades = [];
    for (let i = 0; i < total; i += 1) {
      const x = x0 + i * (w + gap);
      const pts = (x + 4) + ',6 ' + (x + w) + ',6 ' + (x + w) + ',72 ' + x + ',72 ' + x + ',14';
      const filled = i < activeCount;
      blades.push(svgEl('polygon', filled
        ? { points: pts, fill: 'var(--brand-blade)' }
        : { points: pts, fill: 'var(--surface-inset)', stroke: 'var(--border-control)', 'stroke-width': 1 }
      ));
    }
    const totalW = x0 * 2 + total * w + (total - 1) * gap;
    return svgEl('svg', { viewBox: '0 0 ' + totalW + ' 78', fill: 'none', 'aria-hidden': 'true' }, blades);
  }

  /* ---------- Sidebar Renderer ---------- */

  function renderSidebar(s) {
    const shell = document.getElementById('app-shell');
    if (shell) shell.classList.toggle('is-collapsed', STATE.sidebarCollapsed);

    const ver = document.getElementById('version-label');
    if (ver) ver.textContent = 'v' + String(s.version || '1.4.0');

    const gates = s.gates || [];
    const cntByState = { enforce: 0, shadow: 0, candidate: 0, retired: 0 };
    let evTotal = 0;
    gates.forEach(function (g) {
      if (cntByState[g.state] !== undefined) cntByState[g.state] += 1;
      const ac = g.accounting || {};
      evTotal += (ac.timeline_examples || []).length;
    });

    const isHome = STATE.view.startsWith('home');
    const isGates = STATE.view === 'gates';
    const isCompose = STATE.view.startsWith('compose');
    const isClients = STATE.view.startsWith('clients');

    const nav = document.getElementById('side-nav');

    function navGroup(primaryOpts, subs) {
      const children = [
        h('button', {
          type: 'button',
          className: 'nav-primary' + (primaryOpts.active ? ' active' : ''),
          dataset: { uiCmd: 'go', view: primaryOpts.view, filter: primaryOpts.filter || '' },
          title: primaryOpts.label,
        }, [
          h('span', { className: 'nav-primary-l' }, [iconSvg(primaryOpts.icon), h('span', { className: 'nav-label', text: primaryOpts.label })]),
          primaryOpts.count !== '' ? h('span', { className: 'nav-count', text: String(primaryOpts.count) }) : null,
        ]),
      ];
      if (subs && subs.length) {
        children.push(h('div', { className: 'sub-list' }, subs.map(function (sb) {
          return h('button', {
            type: 'button',
            className: 'nav-sub' + (sb.active ? ' active' : ''),
            dataset: { uiCmd: 'go', view: sb.view, filter: sb.filter || '' },
          }, [
            h('span', { text: sb.label }),
            sb.count !== '' ? h('span', { className: 'nav-count', text: String(sb.count) }) : null,
          ]);
        })));
      }
      return h('div', { className: 'nav-group' }, children);
    }

    const groups = [
      navGroup(
        { icon: 'home', label: '总览', view: 'home', count: '', active: STATE.view === 'home' },
        isHome ? [
          { label: '核验样例', view: 'home:evidence', count: evTotal, active: STATE.view === 'home:evidence' },
          { label: '历史纠偏', view: 'home:scars', count: (s.scars_preview || []).length, active: STATE.view === 'home:scars' },
        ] : null
      ),
      navGroup(
        { icon: 'gates', label: '门禁', view: 'gates', filter: 'all', count: gates.length, active: isGates && STATE.gateFilter === 'all' },
        isGates ? [
          { label: '已启用', view: 'gates', filter: 'enforce', count: cntByState.enforce, active: STATE.gateFilter === 'enforce' },
          { label: '观察中', view: 'gates', filter: 'shadow', count: cntByState.shadow, active: STATE.gateFilter === 'shadow' },
          { label: '待确认', view: 'gates', filter: 'candidate', count: cntByState.candidate, active: STATE.gateFilter === 'candidate' },
          { label: '已退役', view: 'gates', filter: 'retired', count: cntByState.retired, active: STATE.gateFilter === 'retired' },
        ] : null
      ),
      navGroup(
        { icon: 'compose', label: '立规矩', view: 'compose', count: '', active: STATE.view === 'compose' },
        isCompose ? [
          { label: 'AGENTS.md', view: 'compose:agents', count: (s.agents_md_rows || []).length, active: STATE.view === 'compose:agents' },
          { label: '个人偏好', view: 'compose:soft', count: (s.soft_preferences || []).length, active: STATE.view === 'compose:soft' },
        ] : null
      ),
      navGroup(
        { icon: 'clients', label: '客户端', view: 'clients', count: '', active: STATE.view === 'clients' },
        isClients ? [
          { label: '运行诊断', view: 'clients:health', count: s.hook_errors > 0 ? s.hook_errors : '', active: STATE.view === 'clients:health' },
        ] : null
      ),
    ];

    setChildren(nav, groups);
  }

  /* ---------- View 1: Artful Home Showcase + Evidence/Scars Sub-views ---------- */

  function renderHome(s) {
    const t = s.totals || {};
    const gates = s.gates || [];
    const clients = s.clients || [];
    const clientModes = s.client_modes || {};
    const detectedClients = clients.filter(function (c) { return Boolean(c && (c.installed || c.mounted)); });
    const enforcedClientsCnt = detectedClients.filter(function (c) {
      const eff = clientModes[c.client] || s.mode || 'shadow';
      return Boolean(c.mounted && eff === 'enforce');
    }).length;
    const enforceCnt = gates.filter(function (g) { return g.state === 'enforce'; }).length;
    const activePlaybooksCnt = (s.playbooks || []).filter(function (pb) { return pb.state === 'enforce' || pb.state === 'approved'; }).length;
    const budget = Number(s.max_enforce_budget || 15);
    const blocked = Number(t.blocked || 0);
    const saves = Number(t.verified_saves || 0);

    let heroLabel = '拦截后局部恢复';
    let heroVal = saves;
    let heroUnit = '次';
    let heroSub = blocked > 0 ? ((saves / blocked * 100).toFixed(1) + '% 合规恢复') : '等待拦截记录';
    if (blocked === 0 && (t.shadow_hits || 0) > 0) {
      heroLabel = '影子观察命中';
      heroVal = t.shadow_hits || 0;
      heroSub = '当前处于观察模式';
    }

    // Top 4 gates by holdout + train hits for Card C
    const rankedGates = gates.slice().sort(function (a, b) {
      const ab = a.backtest || {};
      const bb = b.backtest || {};
      return ((bb.holdout_hits || 0) * 10 + (bb.train_hits || 0)) - ((ab.holdout_hits || 0) * 10 + (ab.train_hits || 0));
    }).slice(0, 4);

    let maxHit = 1;
    rankedGates.forEach(function (g) {
      const bt = g.backtest || {};
      maxHit = Math.max(maxHit, Number(bt.train_hits || 0), Number(bt.holdout_hits || 0));
    });

    const btContent = rankedGates.length
      ? h('div', { className: 'bt-rows' }, rankedGates.map(function (g) {
          const bt = g.backtest || {};
          const tr = Number(bt.train_hits || 0);
          const ho = Number(bt.holdout_hits || 0);
          return h('button', {
            type: 'button',
            className: 'bt-row-btn',
            dataset: { uiCmd: 'open-gate', gateKey: gateKey(g) },
          }, [
            h('span', { className: 'bt-name', text: gateTitle(g) }),
            h('span', { className: 'bt-svg-cell' }, buildBacktestBarSvg(tr, ho, maxHit)),
            h('span', { className: 'bt-nums' }, [
              h('span', { className: 'bt-num-train', text: String(tr) }),
              h('span', { className: 'bt-num-holdout', text: String(ho) }),
            ]),
          ]);
        }))
      : h('div', { className: 'empty-card' }, [
          h('p', { text: '暂无门禁回测数据。' }),
          h('button', { type: 'button', className: 'btn btn-primary btn-sm', dataset: { uiCmd: 'go', view: 'compose' }, text: '立第一条规矩' }),
        ]);

    const extraStats = STATE.homeStatsOpen
      ? h('section', { className: 'surface home-stats-expand' }, [
          ['硬拦截', t.blocked || 0],
          ['待核验', t.pending || 0],
          ['误拦', t.false_positives || 0],
          ['绕过', t.bypasses || 0],
          ['影子命中', t.shadow_hits || 0],
          ['已发送提醒', t.hints_sent || 0],
          ['人工批准放行', t.ask_approved || 0],
          ['未正常收尾', t.unresolved_stops || 0],
        ].map(function (pair) {
          return h('div', null, [
            h('div', { className: 'stat-k', text: pair[0] }),
            h('div', { className: 'stat-v', text: String(pair[1]) }),
          ]);
        }))
      : null;

    return [
      h('div', { className: 'ws-topbar' }, [
        h('h1', { className: 'ws-title', text: '总览' }),
        h('div', { className: 'ws-actions' }, [
          h('button', { type: 'button', className: 'btn btn-quiet', dataset: { uiCmd: 'toggle-home-stats' }, text: STATE.homeStatsOpen ? '收起明细' : '全部统计' }),
          h('button', { type: 'button', className: 'btn', dataset: { uiCmd: 'refresh' } }, [iconSvg('refresh'), h('span', { text: '刷新' })]),
          h('button', { type: 'button', className: 'btn btn-primary', dataset: { uiCmd: 'go', view: 'compose' } }, [iconSvg('compose'), h('span', { text: '立规矩' })]),
        ]),
      ]),

      h('div', { className: 'bento-home' }, [
        h('div', { className: 'bento-col-left' }, [
          // Card A: Mineral Blue Engraved Gate-Split Showcase
          h('section', { className: 'showcase-card card-hero' }, [
            h('div', { className: 'hero-left' }, [
              h('div', null, [
                h('div', { className: 'hero-kicker', text: heroLabel }),
                h('div', { className: 'hero-big-row' }, [
                  h('span', { className: 'hero-big-num', text: String(heroVal) }),
                  h('span', { className: 'hero-big-unit', text: heroUnit }),
                ]),
                h('div', { className: 'hero-ratio', text: heroSub }),
              ]),
              h('div', { className: 'hero-bottom-stats' }, [
                h('button', { type: 'button', className: 'hero-mini-btn', dataset: { uiCmd: 'go', view: 'home:evidence' } }, [
                  h('div', { className: 'hero-mini-k', text: '命中拦截' }),
                  h('div', { className: 'hero-mini-v', text: String(blocked) }),
                ]),
                h('button', { type: 'button', className: 'hero-mini-btn', dataset: { uiCmd: 'go', view: 'gates', filter: 'enforce' } }, [
                  h('div', { className: 'hero-mini-k', text: '恢复手册' }),
                  h('div', { className: 'hero-mini-v', text: String(activePlaybooksCnt) }),
                ]),
                h('button', { type: 'button', className: 'hero-mini-btn', dataset: { uiCmd: 'toggle-home-stats' } }, [
                  h('div', { className: 'hero-mini-k', text: '误拦' }),
                  h('div', { className: 'hero-mini-v', text: String(t.false_positives || 0) }),
                ]),
              ]),
            ]),
            h('div', { className: 'hero-art-wrap' }, buildHeroGateFlowSvg(t)),
          ]),

          // Card C: Editorial 45-deg Chamfered Backtest Bars
          h('section', { className: 'showcase-card card-backtest' }, [
            h('div', { className: 'card-head' }, [
              h('h2', { className: 'card-title', text: '门禁历史回测' }),
              h('div', { className: 'legend-row' }, [
                h('span', { className: 'leg-item' }, [h('i', { className: 'leg-chip train' }), '训练命中']),
                h('span', { className: 'leg-item' }, [h('i', { className: 'leg-chip holdout' }), '留出命中']),
              ]),
            ]),
            btContent,
          ]),
        ]),

        h('div', { className: 'bento-col-right' }, [
          // Card B: Dynamic Pure-SVG Detected Client Bus + Interactive Client Strip
          h('section', { className: 'showcase-card card-clients-bento' }, [
            h('div', { className: 'card-head' }, [
              h('h2', { className: 'card-title', text: '客户端连接' }),
              h('button', { type: 'button', className: 'card-link-btn', dataset: { uiCmd: 'go', view: 'clients' } }, [
                h('span', { text: enforcedClientsCnt + ' / ' + detectedClients.length + ' 已生效' }),
                iconSvg('chevRight'),
              ]),
            ]),
            h('div', { className: 'bus-svg-wrap' }, buildClientBusSvg(clients, clientModes, s.mode)),
            h('div', { className: 'bus-client-list' }, (detectedClients.length ? detectedClients : clients).map(function (c) {
              const eff = clientModes[c.client] || s.mode || 'shadow';
              const active = Boolean(c.mounted && eff === 'enforce');
              const statusTxt = c.mounted ? clientModeZh(eff) : (c.installed ? '未挂载' : '未发现');
              return h('button', {
                type: 'button',
                className: 'bus-client-row',
                dataset: { uiCmd: 'open-client', client: c.client },
              }, [
                h('span', { className: 'bus-client-l' }, [
                  h('span', { className: 'status-dot' + (active ? ' is-mounted' : '') }),
                  h('span', { text: clientDisplayName(c.client) }),
                ]),
                h('span', { className: 'bus-client-r' + (active ? ' is-mounted' : ''), text: statusTxt }),
              ]);
            })),
          ]),

          // Card D: 15 Machined Gate Blades Budget Meter
          h('section', { className: 'showcase-card card-budget' }, [
            h('div', { className: 'card-head' }, [
              h('h2', { className: 'card-title', text: '强制门禁预算' }),
              h('button', { type: 'button', className: 'card-link-btn', dataset: { uiCmd: 'go', view: 'gates', filter: 'enforce' } }, [
                h('span', { text: '查看门禁' }),
                iconSvg('chevRight'),
              ]),
            ]),
            h('div', { className: 'blades-wrap' }, buildBudgetBladesSvg(enforceCnt, budget)),
            h('div', { className: 'budget-foot' }, [
              h('span', { className: 'budget-strong', text: '配置启用 ' + enforceCnt + ' 条' }),
              h('span', { className: 'budget-limit' + (enforceCnt > budget ? ' text-danger' : ''), text: enforceCnt > budget ? ('超额 · 上限 ' + budget + ' 条') : ('预算上限 ' + budget + ' 条') }),
            ]),
          ]),
        ]),
      ]),

      extraStats,
    ];
  }

  function renderEvidenceSubView(s) {
    const examples = [];
    (s.gates || []).forEach(function (g) {
      const ac = g.accounting || {};
      (ac.timeline_examples || []).forEach(function (ex) {
        examples.push({ gate: g, ex: ex });
      });
    });
    examples.sort(function (a, b) {
      return String((b.ex && b.ex.ts) || '').localeCompare(String((a.ex && a.ex.ts) || ''));
    });

    return [
      h('div', { className: 'ws-topbar' }, [
        h('h1', { className: 'ws-title is-compact', text: '核验样例' }),
        h('div', { className: 'ws-actions' }, [
          h('button', { type: 'button', className: 'btn', dataset: { uiCmd: 'open-cmdk' }, text: '按事件 ID 查找' }),
        ]),
      ]),
      h('section', { className: 'surface' }, [
        examples.length
          ? h('div', { className: 'table-scroll' }, [
              h('table', { className: 'data-table' }, [
                h('thead', null, h('tr', null, [
                  h('th', { text: '门禁' }),
                  h('th', { text: '触发操作' }),
                  h('th', { text: '时间' }),
                  h('th', { text: '事件 ID' }),
                  h('th', { className: 'num', text: '' }),
                ])),
                h('tbody', null, examples.map(function (item) {
                  const ex = item.ex || {};
                  const eid = String(ex.event_id || '');
                  return h('tr', {
                    className: 'clickable',
                    dataset: { uiCmd: 'open-explain', eventId: eid, gateId: item.gate.runtime_id || item.gate.id },
                  }, [
                    h('td', { text: gateTitle(item.gate) }),
                    h('td', { className: 'mono', text: String(ex.signature || ex.session_id || '—').slice(0, 44) }),
                    h('td', { className: 'num', text: shortTs(ex.ts) }),
                    h('td', { className: 'mono', text: eid.slice(0, 14) }),
                    h('td', { className: 'num' }, iconSvg('chevRight')),
                  ]);
                })),
              ]),
            ])
          : h('div', { className: 'empty-card' }, [
              h('p', { text: '当前暂无已核验恢复样例。可按 Ctrl+K 粘贴任意事件 ID 查看五步证据链。' }),
            ]),
      ]),
    ];
  }

  function renderScarsSubView(s) {
    const scars = s.scars_preview || [];
    return [
      h('div', { className: 'ws-topbar' }, [
        h('h1', { className: 'ws-title is-compact', text: '历史纠偏' }),
        h('div', { className: 'ws-actions' }, [
          h('button', { type: 'button', className: 'btn btn-primary', dataset: { uiCmd: 'go', view: 'compose' } }, [iconSvg('compose'), h('span', { text: '立规矩' })]),
        ]),
      ]),
      h('section', { className: 'surface' }, [
        scars.length
          ? h('div', { className: 'table-scroll' }, [
              h('table', { className: 'data-table' }, [
                h('thead', null, h('tr', null, [
                  h('th', { text: '客户端' }),
                  h('th', { text: '纠偏原话' }),
                  h('th', { text: '会话' }),
                  h('th', { className: 'num', text: '' }),
                ])),
                h('tbody', null, scars.map(function (w) {
                  return h('tr', null, [
                    h('td', { text: clientDisplayName(w.client) }),
                    h('td', { text: String(w.user_message || '') }),
                    h('td', { className: 'mono', text: String(w.session_id || '').slice(0, 10) }),
                    h('td', { className: 'num' }, [
                      h('button', {
                        type: 'button',
                        className: 'btn btn-sm',
                        dataset: { uiCmd: 'prefill-compose', ruleText: String(w.user_message || '') },
                        text: '去立规矩',
                      }),
                    ]),
                  ]);
                })),
              ]),
            ])
          : h('div', { className: 'empty-card', text: '本地历史会话中暂未检出纠偏样本。' }),
      ]),
    ];
  }

  /* ---------- View 2: Compact Gates List + Detail + Single-Candidate Refine ---------- */

  function filteredGates(s) {
    const q = STATE.gateQuery.trim().toLowerCase();
    return (s.gates || []).filter(function (g) {
      if (STATE.gateFilter !== 'all' && g.state !== STATE.gateFilter) return false;
      if (!q) return true;
      return (String(g.id || '') + ' ' + String(g.title || '') + ' ' + String(g.reason || '')).toLowerCase().includes(q);
    });
  }

  function renderGates(s) {
    const list = filteredGates(s);
    const demoteGates = (s.gates || []).filter(function (g) {
      const ac = g.accounting || {};
      return g.scope === 'global' && ac.recommended_state && ac.recommended_state !== g.state;
    }).map(function (g) {
      const ac = g.accounting || {};
      return { name: gateTitle(g), recommended_state: ac.recommended_state, reason: ac.demotion_reason || '' };
    });
    const demotePlaybooks = (s.playbooks || []).filter(function (pb) {
      const ac = pb.accounting || {};
      return pb.scope === 'global' && ac.recommended_state && ac.recommended_state !== pb.state;
    }).map(function (pb) {
      const ac = pb.accounting || {};
      return { name: '恢复手册 · ' + (pb.title || pb.id), recommended_state: ac.recommended_state, reason: ac.demotion_reason || '' };
    });
    const demoteList = demoteGates.concat(demotePlaybooks);

    const reconcileBox = STATE.reconcileOpen
      ? h('div', { className: 'card-compact', dataset: { panel: 'reconcile' } }, [
          h('div', { className: 'detail-sec-head' }, [
            h('span', { className: 'card-title', text: '全局降级建议（门禁 / 恢复手册）' }),
            h('button', { type: 'button', className: 'btn btn-quiet btn-sm', dataset: { uiCmd: 'toggle-reconcile' }, text: '收起' }),
          ]),
          demoteList.length
            ? h('div', null, [
                h('table', { className: 'cmp-tbl' }, [
                  h('thead', null, h('tr', null, [h('th', { text: '条目' }), h('th', { text: '建议状态' }), h('th', { text: '原因' })])),
                  h('tbody', null, demoteList.map(function (item) {
                    return h('tr', null, [
                      h('td', { text: item.name }),
                      h('td', { text: modeZh(item.recommended_state) }),
                      h('td', { text: String(item.reason || '') }),
                    ]);
                  })),
                ]),
                h('button', { type: 'button', className: 'btn btn-primary btn-sm', dataset: { uiCmd: 'run-reconcile' }, text: '应用降级建议' }),
              ])
            : h('p', { className: 'text-muted', text: '当前所有全局门禁与恢复手册表现稳定，无需自动降级。' }),
        ])
      : null;

    const filterLabelMap = { all: '全部门禁', enforce: '已启用', shadow: '观察中', candidate: '待确认', retired: '已退役' };

    if (STATE.gateViewMode === 'detail' && STATE.selectedGateKey) {
      const selected = (s.gates || []).find(function (g) { return gateKey(g) === STATE.selectedGateKey; });
      if (selected) {
        return renderGateDetailView(s, selected, list, reconcileBox, demoteList.length);
      }
    }

    return [
      h('div', { className: 'ws-topbar' }, [
        h('h1', { className: 'ws-title is-compact', text: filterLabelMap[STATE.gateFilter] || '门禁' }),
        h('div', { className: 'ws-actions' }, [
          h('button', { type: 'button', className: 'btn', dataset: { uiCmd: 'toggle-reconcile' }, text: demoteList.length ? ('降级建议 (' + demoteList.length + ')') : '降级建议' }),
          h('button', { type: 'button', className: 'btn btn-primary', dataset: { uiCmd: 'go', view: 'compose' } }, [iconSvg('compose'), h('span', { text: '立规矩' })]),
        ]),
      ]),
      reconcileBox,
      h('div', { className: 'gates-filter-bar' }, [
        h('input', {
          id: 'gates-search-input',
          className: 'text-input gates-search-box',
          type: 'text',
          value: STATE.gateQuery,
          placeholder: '搜索门禁名称或 ID…',
          autocomplete: 'off',
        }),
      ]),
      h('section', { className: 'surface' }, [
        list.length
          ? h('div', { className: 'table-scroll' }, [
              h('table', { className: 'data-table' }, [
                h('thead', null, h('tr', null, [
                  h('th', { text: '门禁' }),
                  h('th', { text: '状态' }),
                  h('th', { text: '作用域' }),
                  h('th', { className: 'num', text: '局部恢复' }),
                  h('th', { className: 'num', text: '误拦' }),
                  h('th', { className: 'num', text: '留出命中' }),
                ])),
                h('tbody', null, list.map(function (g) {
                  const ac = g.accounting || {};
                  const bt = g.backtest || {};
                  return h('tr', {
                    className: 'clickable',
                    dataset: { uiCmd: 'open-gate', gateKey: gateKey(g) },
                  }, [
                    h('td', { text: gateTitle(g) }),
                    h('td', { text: modeZh(g.state, g.action) }),
                    h('td', { text: g.scope === 'project' ? '项目' : '全局' }),
                    h('td', { className: 'num text-ok', text: String(ac.verified_saves || 0) }),
                    h('td', { className: 'num' + ((ac.false_positives || 0) > 0 ? ' text-danger' : ''), text: String(ac.false_positives || 0) }),
                    h('td', { className: 'num' + (bt.verdict === 'reject_counterexample' ? ' text-danger' : ''), text: bt.verdict === 'reject_counterexample' ? '放行冲突' : String(bt.holdout_hits || 0) }),
                  ]);
                })),
              ]),
            ])
          : h('div', { className: 'empty-card', text: '该分类下暂无门禁规则。' }),
      ]),
    ];
  }

  function renderGateDetailView(s, g, siblings, reconcileBox, demoteCount) {
    const key = gateKey(g);
    const bt = g.backtest || {};
    const ac = g.accounting || {};
    const curMode = g.state === 'enforce' ? (g.action === 'hint' ? 'hint' : 'enforce') : g.state;
    const filterLabelMap = { all: '全部', enforce: '已启用', shadow: '观察中', candidate: '待确认', retired: '已退役' };

    const modeSelect = h('select', {
      id: 'gate-mode-select',
      className: 'pill-select',
      'aria-label': '修改门禁模式',
      dataset: { gateId: g.id, scope: g.scope || 'global', currentMode: curMode },
    }, [
      h('option', { value: 'enforce', selected: curMode === 'enforce', disabled: ['reject_counterexample', 'insufficient_controls'].includes(bt.verdict), text: g.action === 'ask' ? '启用（请求确认）' : '启用（阻止执行）' }),
      h('option', { value: 'shadow', selected: curMode === 'shadow', text: '仅观察' }),
      h('option', { value: 'hint', selected: curMode === 'hint', text: '仅提醒' }),
      h('option', { value: 'retired', selected: curMode === 'retired', text: '退役' }),
    ]);

    let modeConfirm = null;
    if (STATE.pendingConfirm && STATE.pendingConfirm.type === 'mode' && STATE.pendingConfirm.gateKey === key) {
      const pm = STATE.pendingConfirm.mode;
      modeConfirm = h('div', { className: 'confirm-strip' + (pm === 'enforce' ? ' is-accent' : '') }, [
        h('span', { text: pm === 'retired' ? ('确认将 ' + gateTitle(g) + ' 移入已退役？') : ('确认启用强制门禁 ' + gateTitle(g) + '？') }),
        h('div', { className: 'confirm-btns' }, [
          h('button', {
            type: 'button',
            className: pm === 'retired' ? 'btn btn-danger-solid btn-sm' : 'btn btn-primary btn-sm',
            dataset: { uiCmd: 'confirm-mode', gateId: g.id, scope: g.scope || 'global', mode: pm },
            text: pm === 'retired' ? '确认退役' : '确认启用',
          }),
          h('button', { type: 'button', className: 'btn btn-quiet btn-sm', dataset: { uiCmd: 'cancel-confirm' }, text: '取消' }),
        ]),
      ]);
    }

    const notices = [];
    const control = controlNotice(bt);
    if (control) notices.push(control);
    if (ac.demotion_reason) {
      notices.push(h('div', { className: 'notice-box is-warn', text: ac.demotion_reason }));
    }
    const mountedShadowClients = (s.clients || []).filter(function (c) {
      return c.mounted && ((s.client_modes || {})[c.client] || s.mode) === 'shadow';
    }).map(function (c) { return clientDisplayName(c.client); });
    if (g.state === 'enforce' && mountedShadowClients.length) {
      notices.push(h('div', { className: 'notice-box', text: '此规则已配置为启用；但 ' + mountedShadowClients.join('、') + ' 当前处于观察模式。' }));
    }

    const linkedPlaybooks = (s.playbooks || []).filter(function (pb) {
      return pb.gate_ids.includes(g.runtime_id || g.id) || (pb.scope === 'project' && pb.gate_ids.includes(g.id));
    });
    const evidenceLinks = (ac.timeline_examples || []).map(function (ex) {
      return h('button', {
        type: 'button',
        className: 'btn btn-sm mono',
        dataset: { uiCmd: 'open-explain', eventId: ex.event_id, gateId: g.runtime_id || g.id },
        text: String(ex.event_id || '').slice(0, 12),
      });
    });

    const dslJson = JSON.stringify({
      applies_when: g.applies_when || undefined,
      condition: g.condition || undefined,
      must_allow: g.must_allow || undefined,
      resolved_by: g.resolved_by || undefined,
    }, null, 2);

    return [
      h('div', { className: 'sub-toolbar' }, [
        h('div', { className: 'breadcrumb' }, [
          h('button', { type: 'button', className: 'breadcrumb-btn', dataset: { uiCmd: 'back-to-gates' }, text: '门禁' }),
          iconSvg('chevRight'),
          h('button', { type: 'button', className: 'breadcrumb-btn', dataset: { uiCmd: 'back-to-gates' }, text: filterLabelMap[STATE.gateFilter] || '全部' }),
          iconSvg('chevRight'),
          h('strong', { text: gateTitle(g) }),
        ]),
        h('div', { className: 'ws-actions' }, [
          h('button', { type: 'button', className: 'btn btn-sm', dataset: { uiCmd: 'toggle-reconcile' }, text: demoteCount ? ('降级建议 (' + demoteCount + ')') : '降级建议' }),
          h('button', { type: 'button', className: 'btn btn-primary btn-sm', dataset: { uiCmd: 'go', view: 'compose' } }, [iconSvg('compose'), h('span', { text: '立规矩' })]),
        ]),
      ]),
      reconcileBox,
      h('div', { className: 'detail-grid-2' }, [
        h('section', { className: 'card-compact' }, [
          h('div', { className: 'detail-header' }, [
            h('div', null, [
              h('h1', { className: 'detail-h1', text: gateTitle(g) }),
              h('div', { className: 'detail-subline' }, [
                h('span', { text: modeZh(g.state, g.action) }),
                h('span', { text: g.scope === 'project' ? '项目' : '全局' }),
                h('span', { className: 'mono', text: g.id }),
              ]),
            ]),
            modeSelect,
          ]),
          modeConfirm,
          notices.length ? h('div', { className: 'detail-sec' }, notices) : null,

          h('div', { className: 'detail-sec' }, [
            h('div', { className: 'detail-sec-head' }, [
              h('span', { className: 'detail-sec-label', text: '规则说明与触发条件' }),
            ]),
            h('p', { text: g.reason || '未填写说明。' }),
            linkedPlaybooks.map(function (pb) {
              const stats = pb.accounting;
              return h('p', { className: 'text-muted', text: '恢复手册 · ' + pb.title + ' (' + pb.id + ') · ' +
                modeZh(pb.state) + ' · 展示 ' + stats.shown_count + ' 次，核验恢复 ' + stats.guided_verified_saves + ' 次' });
            }),
            h('details', { className: 'fold-details' }, [
              h('summary', { text: '查看规则定义 (DSL)' }),
              h('pre', { className: 'code-block', text: dslJson }),
            ]),
          ]),

          evidenceLinks.length ? h('div', { className: 'detail-sec' }, [
            h('div', { className: 'detail-sec-head' }, [
              h('span', { className: 'detail-sec-label', text: '已核验样例' }),
            ]),
            h('div', { className: 'ws-actions' }, evidenceLinks),
          ]) : null,

          renderRefineSection(g),
        ]),

        h('aside', { className: 'card-compact' }, [
          h('div', { className: 'detail-sec-label', text: '运行与回测' }),
          h('div', { className: 'compact-stats' }, [
            ['局部恢复', ac.verified_saves || 0, 'text-ok'],
            ['误拦', ac.false_positives || 0, (ac.false_positives || 0) > 0 ? 'text-danger' : ''],
            ['硬拦截', ac.blocked || 0, ''],
            ['影子命中', ac.shadow_hits || 0, ''],
            ['训练命中', bt.train_hits || 0, ''],
            ['留出命中', bt.holdout_hits || 0, ''],
          ].map(function (st) {
            return h('div', null, [
              h('div', { className: 'stat-k', text: st[0] }),
              h('div', { className: 'stat-v' + (st[2] ? ' ' + st[2] : ''), text: String(st[1]) }),
            ]);
          })),
          siblings.length > 1 ? h('div', { className: 'sibling-list' }, [
            h('div', { className: 'detail-sec-label', text: (filterLabelMap[STATE.gateFilter] || '门禁') + '列表 (↑↓ 切换)' }),
          ].concat(siblings.slice(0, 12).map(function (sib) {
            const sk = gateKey(sib);
            return h('button', {
              type: 'button',
              className: 'sibling-btn' + (sk === key ? ' selected' : ''),
              dataset: { uiCmd: 'open-gate', gateKey: sk },
            }, [h('span', { className: 'sibling-title', text: gateTitle(sib) })]);
          }))) : null,
        ]),
      ]),
    ];
  }

  function renderRefineSection(g) {
    const key = gateKey(g);
    const rs = STATE.refineState;
    const isSame = rs.gateKey === key;
    const fpCount = Number(((g.accounting || {}).false_positives) || 0);

    const children = [
      h('div', { className: 'detail-sec-head' }, [
        h('span', { className: 'detail-sec-label', text: '缩窄规则' }),
        h('button', {
          type: 'button',
          className: 'btn btn-sm',
          disabled: isSame && rs.loading,
          dataset: { uiCmd: 'refine-preview', gateId: g.id, scope: g.scope || 'global' },
          text: (isSame && rs.loading) ? '校验中…' : '预览缩窄方案',
        }),
      ]),
    ];

    if (isSame && rs.receipt) {
      const rec = rs.receipt;
      const rollbackCmd = 'scar refine ' + rec.gate_id + ' --rollback' + (rec.scope === 'project' ? ' --project <项目根目录>' : '');
      children.push(h('div', { className: 'notice-box is-ok' }, [
        h('div', { text: '已应用缩窄并备份原规则至 gate_history/。' }),
        h('div', { className: 'cmd-copy-box' }, [
          h('code', { text: rollbackCmd }),
          h('button', { type: 'button', className: 'btn-icon', dataset: { uiCmd: 'copy-inline', copyValue: rollbackCmd }, 'aria-label': '复制回滚命令' }, iconSvg('copy')),
        ]),
      ]));
    }

    if (isSame && rs.error) {
      children.push(h('div', { className: 'notice-box is-danger', text: rs.error }));
    }

    if (isSame && rs.result) {
      const res = rs.result;
      (res.warnings || []).forEach(function (w) {
        children.push(h('div', { className: 'notice-box is-warn', text: String(w) }));
      });
      const cands = res.candidates || [];
      if (!cands.length) {
        children.push(h('div', { className: 'notice-box', text: '暂无通过校验的缩窄方案。请先在证据抽屉中标记确认的误拦事件。' }));
      } else {
        const idx = Math.min(rs.pickIndex, cands.length - 1);
        const pickNum = idx + 1;
        const c = cands[idx];

        const picker = cands.length > 1
          ? h('select', { id: 'refine-pick-select', className: 'pill-select', 'aria-label': '切换缩窄方案' }, cands.map(function (item, i) {
              return h('option', { value: String(i), selected: i === idx, text: '方案 ' + (i + 1) + '，共 ' + cands.length + ' 个 · ' + String(item.strategy || '') });
            }))
          : h('span', { className: 'text-muted', text: '方案 1 / 1 · ' + String(c.strategy || '') });

        const diffLines = String(c.diff || '').split('\n');
        const diffBox = h('div', { className: 'diff-box' }, diffLines.map(function (line) {
          let cls = 'diff-line diff-ctx';
          if (line.startsWith('@@') || line.startsWith('---') || line.startsWith('+++')) cls = 'diff-line diff-hunk';
          else if (line.startsWith('+')) cls = 'diff-line diff-add';
          else if (line.startsWith('-')) cls = 'diff-line diff-del';
          return h('div', { className: cls, text: line || ' ' });
        }));

        const metrics = [
          ['误拦样本', 'fp_hits'],
          ['受保护样本', 'protected_hits'],
          ['训练命中', 'train_hits'],
          ['留出命中', 'holdout_hits'],
        ];

        const isConfirming = STATE.pendingConfirm
          && STATE.pendingConfirm.type === 'refine'
          && STATE.pendingConfirm.previewId === rs.previewId
          && STATE.pendingConfirm.pick === pickNum;

        children.push(
          h('div', { className: 'detail-sec-head' }, [
            h('strong', { text: String(c.field || '') }),
            picker,
          ]),
          diffBox,
          h('table', { className: 'cmp-tbl' }, [
            h('thead', null, h('tr', null, [h('th', { text: '指标' }), h('th', { text: '当前规则' }), h('th', { text: '修改后' })])),
            h('tbody', null, metrics.map(function (m) {
              const bv = c.before ? c.before[m[1]] : 0;
              const av = c.after ? c.after[m[1]] : 0;
              return h('tr', null, [
                h('td', { text: m[0] }),
                h('td', { text: String(bv) }),
                h('td', { className: (m[1] === 'fp_hits' && av < bv) ? 'text-ok' : '', text: String(av) }),
              ]);
            })),
          ]),
          h('div', { className: 'review-foot' }, [
            h('span', {
              className: (c.saves_lost || c.new_hits_outside_original) ? 'text-danger' : 'text-ok',
              text: c.saves_lost
                ? ('注意：将少覆盖 ' + c.saves_lost + ' 条受保护样本')
                : '本次回测未发现范围外新增命中',
            }),
            isConfirming
              ? h('div', { className: 'confirm-btns' }, [
                  h('button', {
                    type: 'button',
                    className: c.saves_lost ? 'btn btn-danger-solid btn-sm' : 'btn btn-primary btn-sm',
                    dataset: { uiCmd: 'confirm-refine-apply', previewId: rs.previewId, pick: String(pickNum) },
                    text: '确认应用并备份',
                  }),
                  h('button', { type: 'button', className: 'btn btn-quiet btn-sm', dataset: { uiCmd: 'cancel-confirm' }, text: '取消' }),
                ])
              : h('button', {
                  type: 'button',
                  className: 'btn btn-primary btn-sm',
                  dataset: { uiCmd: 'request-refine-apply', previewId: rs.previewId, pick: String(pickNum) },
                  text: '应用并备份',
                }),
          ])
        );
      }
    } else if (!isSame || (!rs.loading && !rs.receipt && !rs.error)) {
      children.push(h('p', { className: 'text-muted', text: fpCount > 0 ? ('已标记 ' + fpCount + ' 次误拦，可点击右上角预览单调缩窄方案。') : '当该门禁出现已标记误拦时，可在此生成安全缩窄方案。' }));
    }

    return h('div', { className: 'detail-sec' }, children);
  }

  /* ---------- View 3: Centered Rule Composer (立规矩) + AGENTS.md + Soft Prefs ---------- */

  function renderCompose(s) {
    const ps = STATE.pinState;
    const warnTpl = document.getElementById('provider-warn-tpl');
    const warnText = warnTpl ? warnTpl.textContent : '';
    const showProvWarn = ps.provider === 'codex' || ps.provider === 'agy';

    let resultNode = null;
    if (ps.loading) {
      resultNode = h('div', { className: 'card-compact preview-result-wrap', text: '正在调用所选提供方翻译，并在本地历史日志中执行回测…' });
    } else if (ps.error) {
      resultNode = h('div', { className: 'notice-box is-danger preview-result-wrap', text: ps.error });
    } else if (ps.receipt) {
      const rec = ps.receipt;
      resultNode = h('div', { className: 'card-compact preview-result-wrap' }, [
        h('div', { className: 'notice-box is-ok', text: rec.archived_soft ? '已归档到个人偏好（未强制）。' : ('已保存并重新编译门禁：' + String(rec.gate_id || '') + ' (' + modeZh(rec.state) + ')') }),
        !rec.archived_soft ? h('div', { className: 'ws-actions' }, [
          h('button', { type: 'button', className: 'btn btn-primary btn-sm', dataset: { uiCmd: 'jump-gate-id', gateId: rec.gate_id || '' }, text: '查看该门禁' }),
        ]) : null,
      ]);
    } else if (ps.result) {
      const p = ps.result;
      const staleBanner = ps.stale ? h('div', { className: 'notice-box is-warn', text: '输入、提供方或作用域已修改，请重新点击「翻译并回测」。' }) : null;
      if (!p.enforceable) {
        resultNode = h('div', { className: 'card-compact preview-result-wrap' }, [
          staleBanner,
          h('h2', { className: 'card-title', text: '纯风格偏好（不可确定性拦截）' }),
          h('p', { text: String(p.reason || '') }),
          h('div', { className: 'ws-actions' }, [
            h('button', { type: 'button', className: 'btn btn-primary btn-sm', disabled: ps.stale, dataset: { uiCmd: 'pin-save', saveState: 'shadow' }, text: '保存为个人偏好' }),
          ]),
        ]);
      } else {
        const bt = p.backtest || {};
        const tGates = (p.temporal_backtest && Array.isArray(p.temporal_backtest.gates)) ? p.temporal_backtest.gates : [];
        const split = tGates.length ? tGates[0] : null;
        const totalHits = Number(bt.total_hits || 0);
        const samples = (bt.sample_hits || []).slice(0, 5);
        const isConfirming = STATE.pendingConfirm && STATE.pendingConfirm.type === 'pin-enforce';

        resultNode = h('div', { className: 'card-compact preview-result-wrap' }, [
          staleBanner,
          h('div', { className: 'detail-header' }, [
            h('div', null, [
              h('h2', { className: 'card-title', text: gateTitle(p.gate) }),
              h('p', { className: 'text-muted', text: String((p.gate && p.gate.reason) || '') }),
            ]),
            h('span', { className: 'pill-select', text: modeZh('enforce', p.gate && p.gate.action) }),
          ]),
          h('div', { className: 'preview-stats-row' }, [
            ['历史命中', totalHits],
            ['涉及会话', bt.sessions_hit || 0],
            ['训练命中', split ? split.train_hits : 0],
            ['留出命中', split ? split.holdout_hits : 0],
          ].map(function (st) {
            return h('div', null, [
              h('div', { className: 'stat-k', text: st[0] }),
              h('div', { className: 'stat-v', text: String(st[1]) }),
            ]);
          })),
          totalHits === 0 ? h('div', { className: 'notice-box is-warn', text: '历史日志中零命中，建议先保存为观察模式验证。' }) : null,
          controlNotice(split),
          h('details', { className: 'fold-details' }, [
            h('summary', { text: '命中样例 (' + samples.length + ')' }),
            samples.length
              ? h('ul', { className: 'hit-ul' }, samples.map(function (sm) {
                  return h('li', null, [h('code', { text: String(sm.client || '') + ':' + String(sm.session_id || '').slice(0, 8) }), ' ', String(sm.preview || '')]);
                }))
              : h('p', { className: 'text-muted', text: '无命中样例。' }),
          ]),
          h('details', { className: 'fold-details' }, [
            h('summary', { text: '规则定义 (DSL)' }),
            h('pre', { className: 'code-block', text: JSON.stringify(p.gate, null, 2) }),
          ]),
          h('div', { className: 'review-foot' }, [
            h('span', { className: 'text-muted', text: '翻译由所选提供方完成，回测在本地执行' }),
            h('div', { className: 'ws-actions' }, [
              h('button', { type: 'button', className: 'btn', disabled: ps.stale || (split && split.verdict === 'reject_counterexample'), dataset: { uiCmd: 'request-pin-enforce' }, text: '直接启用' }),
              h('button', { type: 'button', className: 'btn btn-primary', disabled: ps.stale, dataset: { uiCmd: 'pin-save', saveState: 'shadow' }, text: '保存为观察' }),
            ]),
          ]),
          isConfirming ? h('div', { className: 'confirm-strip' + (totalHits === 0 ? '' : ' is-accent') }, [
            h('span', { text: totalHits === 0 ? '该规则零历史证据，直接启用存在误拦风险，确认继续？' : '确认跳过观察直接保存为强制启用？' }),
            h('div', { className: 'confirm-btns' }, [
              h('button', { type: 'button', className: totalHits === 0 ? 'btn btn-danger-solid btn-sm' : 'btn btn-primary btn-sm', disabled: ps.stale, dataset: { uiCmd: 'pin-save', saveState: 'enforce' }, text: '确认直接启用' }),
              h('button', { type: 'button', className: 'btn btn-quiet btn-sm', dataset: { uiCmd: 'cancel-confirm' }, text: '取消' }),
            ]),
          ]) : null,
        ]);
      }
    }

    return [
      h('div', { className: 'composer-wrap' }, [
        h('div', { className: 'ws-topbar' }, [
          h('h1', { className: 'ws-title is-compact', text: '立规矩' }),
        ]),
        h('div', { className: 'composer-card' }, [
          h('textarea', {
            id: 'pin-input',
            className: 'composer-textarea',
            value: ps.rule,
            placeholder: '例如：在 Python 项目中安装依赖时，优先使用 uv 而不是 pip。',
          }),
          showProvWarn ? h('div', { className: 'notice-box is-warn', text: warnText }) : null,
          h('div', { className: 'composer-bar' }, [
            h('div', { className: 'composer-bar-l' }, [
              (function () {
                const sel = h('select', { id: 'pin-provider', className: 'pill-select', 'aria-label': '翻译提供方' });
                const tpl = document.getElementById('pin-provider-options-tpl');
                if (tpl && tpl.content) {
                  Array.from(tpl.content.children).forEach(function (opt) {
                    const cloned = opt.cloneNode(true);
                    cloned.selected = cloned.value === ps.provider;
                    sel.appendChild(cloned);
                  });
                }
                return sel;
              })(),
              h('select', { id: 'pin-scope', className: 'pill-select', 'aria-label': '作用域' }, [
                h('option', { value: 'global', selected: ps.scope === 'global', text: '全局' }),
                h('option', { value: 'project', selected: ps.scope === 'project', text: '项目' }),
              ]),
            ]),
            h('button', {
              type: 'button',
              className: 'btn btn-primary',
              disabled: ps.loading,
              dataset: { uiCmd: 'pin-preview' },
              text: ps.loading ? '回测中…' : (ps.result ? '重新回测' : '翻译并回测'),
            }),
          ]),
        ]),
        h('div', { className: 'composer-quick-links' }, [
          h('button', { type: 'button', className: 'card-link-btn', dataset: { uiCmd: 'go', view: 'compose:agents' }, text: '从 AGENTS.md 选择' }),
          h('button', { type: 'button', className: 'card-link-btn', dataset: { uiCmd: 'go', view: 'home:scars' }, text: '从历史纠偏选择' }),
        ]),
        resultNode,
      ]),
    ];
  }

  function renderAgentsSubView(s) {
    const rows = s.agents_md_rows || [];
    return [
      h('div', { className: 'ws-topbar' }, [
        h('h1', { className: 'ws-title is-compact', text: 'AGENTS.md 规则' }),
      ]),
      h('section', { className: 'surface' }, [
        rows.length
          ? h('div', { className: 'table-scroll' }, [
              h('table', { className: 'data-table' }, [
                h('thead', null, h('tr', null, [
                  h('th', { text: '关联状态' }),
                  h('th', { text: '章节' }),
                  h('th', { text: '规则内容' }),
                  h('th', { className: 'num', text: '' }),
                ])),
                h('tbody', null, rows.map(function (r) {
                  const linked = Boolean(r.gate_id);
                  const stText = r.status === 'green' ? '已关联 · 启用' : (linked ? '已关联 · 观察' : '未关联');
                  const stCls = r.status === 'green' ? 'text-ok' : (linked ? 'text-warn' : 'text-danger');
                  return h('tr', null, [
                    h('td', { className: stCls, text: stText }),
                    h('td', { text: String(r.section || 'General') }),
                    h('td', { text: String(r.text || '') }),
                    h('td', { className: 'num' }, [
                      linked
                        ? h('button', { type: 'button', className: 'btn btn-quiet btn-sm mono', dataset: { uiCmd: 'jump-gate-id', gateId: r.gate_id }, text: r.gate_id })
                        : h('button', { type: 'button', className: 'btn btn-sm', dataset: { uiCmd: 'prefill-compose', ruleText: r.text || '' }, text: '去立规矩' }),
                    ]),
                  ]);
                })),
              ]),
            ])
          : h('div', { className: 'empty-card', text: '启动 scar ui --agents-md AGENTS.md 后可在此核对规则关联情况。' }),
      ]),
    ];
  }

  function renderSoftSubView(s) {
    const soft = s.soft_preferences || [];
    return [
      h('div', { className: 'ws-topbar' }, [
        h('h1', { className: 'ws-title is-compact', text: '个人偏好' }),
      ]),
      h('section', { className: 'surface' }, [
        soft.length
          ? h('div', { className: 'table-scroll' }, [
              h('table', { className: 'data-table' }, [
                h('thead', null, h('tr', null, [h('th', { text: '偏好描述' }), h('th', { className: 'num', text: '性质' })])),
                h('tbody', null, soft.map(function (p) {
                  return h('tr', null, [h('td', { text: String(p) }), h('td', { className: 'num text-muted', text: '未强制' })]);
                })),
              ]),
            ])
          : h('div', { className: 'empty-card', text: '暂无个人偏好记录。' }),
      ]),
    ];
  }

  /* ---------- View 4: Tailscale-Style Expandable Clients + Diagnostics ---------- */

  function renderClients(s) {
    const clients = s.clients || [];
    const clientModes = s.client_modes || {};
    return [
      h('div', { className: 'ws-topbar' }, [
        h('h1', { className: 'ws-title is-compact', text: '客户端' }),
        h('div', { className: 'ws-actions' }, [
          h('button', { type: 'button', className: 'btn', dataset: { uiCmd: 'refresh' } }, [iconSvg('refresh'), h('span', { text: '重新检测' })]),
        ]),
      ]),
      h('div', { className: 'client-stack' }, clients.map(function (c) {
        const isOpen = Boolean(STATE.expandedClients[c.client]);
        const ownMode = clientModes[c.client];
        const effMode = ownMode || s.mode || 'shadow';
        const mountStatus = c.mounted ? '已挂载' : (c.installed ? '未挂载' : '未发现');
        const mountCmd = 'scar init --client ' + c.client + ' --shadow';
        const unmountCmd = 'scar uninstall --client ' + c.client;

        return h('section', { className: 'client-row-card' }, [
          h('button', {
            type: 'button',
            className: 'client-row-head',
            dataset: { uiCmd: 'toggle-client-row', client: c.client },
          }, [
            h('span', { className: 'bus-client-l' }, [
              h('span', { className: 'status-dot' + (c.mounted ? ' is-mounted' : '') }),
              h('span', { text: clientDisplayName(c.client) }),
            ]),
            h('span', { className: c.mounted ? 'text-ok' : 'text-muted', text: mountStatus }),
            h('span', { className: 'text-muted', text: c.mounted ? clientModeZh(effMode) : '—' }),
            iconSvg(isOpen ? 'chevDown' : 'chevRight'),
          ]),
          isOpen ? h('div', { className: 'client-row-body' }, [
            h('div', { className: 'kv-line' }, [
              h('span', { className: 'kv-k', text: '模式来源' }),
              h('span', { text: ownMode ? '客户端单独设置' : '继承全局默认 (' + clientModeZh(s.mode) + ')' }),
            ]),
            h('div', { className: 'kv-line' }, [
              h('span', { className: 'kv-k', text: '支持级别' }),
              h('span', { text: c.support_level === 'verified' ? '已实测验证' : (c.support_level === 'experimental' ? '实验支持' : String(c.support_level || '')) }),
            ]),
            h('div', { className: 'kv-line' }, [
              h('span', { className: 'kv-k', text: '配置文件' }),
              h('div', { className: 'copy-inline' }, [
                h('code', { title: String(c.config_path || ''), text: String(c.config_path || '—') }),
                c.config_path ? h('button', { type: 'button', className: 'btn-icon', dataset: { uiCmd: 'copy-inline', copyValue: c.config_path }, 'aria-label': '复制配置路径' }, iconSvg('copy')) : null,
              ]),
            ]),
            h('div', { className: 'kv-line' }, [
              h('span', { className: 'kv-k', text: '挂载命令' }),
              h('div', { className: 'copy-inline' }, [
                h('code', { text: mountCmd }),
                h('button', { type: 'button', className: 'btn-icon', dataset: { uiCmd: 'copy-inline', copyValue: mountCmd }, 'aria-label': '复制挂载命令' }, iconSvg('copy')),
              ]),
            ]),
            h('div', { className: 'kv-line' }, [
              h('span', { className: 'kv-k', text: '卸载命令' }),
              h('div', { className: 'copy-inline' }, [
                h('code', { text: unmountCmd }),
                h('button', { type: 'button', className: 'btn-icon', dataset: { uiCmd: 'copy-inline', copyValue: unmountCmd }, 'aria-label': '复制卸载命令' }, iconSvg('copy')),
              ]),
            ]),
          ]) : null,
        ]);
      })),
    ];
  }

  function renderHealthSubView(s) {
    const bt = s.backtest_summary || {};
    const rate = (Number(bt.unparsed_shell_rate || 0) * 100).toFixed(2) + '%';
    return [
      h('div', { className: 'ws-topbar' }, [
        h('h1', { className: 'ws-title is-compact', text: '运行诊断' }),
      ]),
      h('section', { className: 'surface home-stats-expand' }, [
        ['钩子异常放行', s.hook_errors || 0],
        ['Shell 未解析率', rate],
        ['回测时间切分点', String(bt.cutoff || 'N/A').slice(0, 10)],
        ['扫描会话总数', (s.funnel && s.funnel.sessions_scanned) || 0],
        ['训练会话数', bt.train_sessions || 0],
        ['留出会话数', bt.holdout_sessions || 0],
        ['默认运行模式', clientModeZh(s.mode)],
        ['活跃强制上限', s.max_enforce_budget || 15],
      ].map(function (pair) {
        return h('div', null, [
          h('div', { className: 'stat-k', text: pair[0] }),
          h('div', { className: 'stat-v', text: String(pair[1]) }),
        ]);
      })),
    ];
  }

  /* ---------- Floating 540px Evidence Timeline Drawer ---------- */

  function renderDrawer() {
    const dr = STATE.drawer;
    const panel = document.getElementById('explain-drawer');
    const vEl = document.getElementById('drawer-verdict');
    const tEl = document.getElementById('drawer-title');
    const sEl = document.getElementById('drawer-sub');
    const body = document.getElementById('drawer-body');
    const foot = document.getElementById('drawer-foot');

    if (!dr.open) {
      closeModalDialog(panel);
      return;
    }
    openModalDialog(panel);

    if (dr.loading) {
      vEl.className = 'drawer-verdict text-muted';
      vEl.textContent = '查询中';
      tEl.textContent = '正在回放本地证据链…';
      setChildren(sEl, []);
      setChildren(body, h('div', { className: 'empty-card', text: '正在只读核验本地账本与会话事件…' }));
      foot.hidden = true;
      return;
    }

    if (dr.error) {
      vEl.className = 'drawer-verdict text-danger';
      vEl.textContent = '未找到匹配记录';
      tEl.textContent = '证据查询';
      setChildren(sEl, []);
      setChildren(body, h('div', { className: 'notice-box is-danger', text: dr.error }));
      foot.hidden = true;
      return;
    }

    if (dr.status === 'ambiguous') {
      vEl.className = 'drawer-verdict text-warn';
      vEl.textContent = '存在多个匹配事件';
      tEl.textContent = '请选择具体记录';
      setChildren(sEl, []);
      setChildren(body, (dr.candidates || []).map(function (c) {
        return h('button', {
          type: 'button',
          className: 'cmdk-item',
          dataset: { uiCmd: 'open-explain', eventId: c.event_id, gateId: c.gate_id },
        }, [
          h('span', { className: 'mono', text: String(c.event_id || '') + ' · ' + String(c.gate_id || '') }),
          h('span', { className: 'cmdk-meta', text: verdictInfo(c.verdict)[0] }),
        ]);
      }));
      foot.hidden = true;
      return;
    }

    const rec = dr.record;
    if (!rec) return;
    const vi = verdictInfo(rec.verdict);
    vEl.className = 'drawer-verdict ' + vi[1];
    vEl.textContent = vi[0] + (rec.user_confirmed ? ' · 已人工确认' : '');

    const matchingGate = ((STATE.data && STATE.data.gates) || []).find(function (g) {
      return (g.runtime_id || g.id) === rec.gate_id;
    });
    tEl.textContent = matchingGate ? gateTitle(matchingGate) : String(rec.gate_id || '');
    setChildren(sEl, [
      h('span', { text: clientDisplayName(rec.client) }),
      h('span', { className: 'copy-inline' }, [
        h('span', { className: 'mono', text: String(rec.event_id || '') }),
        h('button', { type: 'button', className: 'btn-icon', dataset: { uiCmd: 'copy-inline', copyValue: String(rec.event_id || '') }, 'aria-label': '复制事件 ID' }, iconSvg('copy')),
      ]),
    ]);

    const evMap = rec.events || {};
    const stepDefs = [
      ['prior', '前序动作', ''],
      ['intervention', rec.decision === 'deny' ? '门禁拦截' : (rec.decision === 'ask' ? '请求人工确认' : (rec.decision === 'hint' ? '发送提醒' : '影子命中')), rec.decision === 'deny' ? 'is-danger' : 'is-accent'],
      ['prerequisite', '满足前置条件', 'is-accent'],
      ['approval', '人工批准放行', 'is-accent'],
      ['bypass', '同轮检测到绕过', 'is-danger'],
      ['recovery', '合规恢复执行成功', 'is-ok'],
      ['stop', '本轮收尾', rec.verdict === 'verified_save' ? 'is-ok' : ''],
    ];

    const steps = [];
    stepDefs.forEach(function (sd) {
      const ev = evMap[sd[0]];
      if (!ev) return;
      steps.push(h('div', { className: 'ev-step' }, [
        h('div', { className: 'ev-time', text: shortTs(ev.ts) }),
        h('div', { className: 'ev-dot' + (sd[2] ? ' ' + sd[2] : '') }),
        h('div', null, [
          h('div', { className: 'ev-cmd', text: String(ev.preview || ev.tool || ev.kind || sd[1]) }),
          h('div', { className: 'ev-desc' + (sd[2] === 'is-danger' ? ' text-danger' : (sd[2] === 'is-ok' ? ' text-ok' : '')), text: sd[1] }),
        ]),
      ]));
    });

    const checks = rec.checks || [];
    const passedCount = checks.filter(function (c) { return c.passed === true; }).length;
    const allPassed = passedCount === checks.length && checks.length > 0;

    setChildren(body, [
      rec.gate_source === 'snapshot'
        ? h('div', { className: 'text-muted', title: rec.gate_sha256, text: '决策时规则快照 · ' + rec.gate_sha256.slice(0, 12) })
        : h('div', { className: 'notice-box is-warn', text: rec.gate_source === 'invalid_snapshot' ? '快照校验失败，无法核验恢复。' : '旧记录没有快照，按当前规则重算。' }),
      rec.playbook_id ? h('div', { className: 'text-muted', title: rec.playbook_sha256 || '',
        text: '恢复手册 · ' + rec.playbook_id + (rec.playbook_source === 'snapshot' ? ' · 已核验快照' : ' · 无有效快照') }) : null,
      steps.length ? h('div', { className: 'ev-timeline' }, steps) : null,
      h('details', { className: 'fold-details', open: !allPassed }, [
        h('summary', { text: '核验依据 · ' + passedCount + '/' + checks.length + ' 项通过' }),
        h('ul', { className: 'check-list' }, checks.map(function (c) {
          const sym = c.passed === true ? '✓' : (c.passed === false ? '×' : '○');
          const cls = c.passed === true ? 'text-ok' : (c.passed === false ? 'text-danger' : 'text-muted');
          return h('li', { className: 'check-row' }, [
            h('span', { className: 'check-row-l' }, [
              h('span', { className: cls, text: sym }),
              h('span', { text: String(c.detail || '') + (c.passed === null ? '（证据不足）' : '') }),
            ]),
            c.event_id ? h('button', { type: 'button', className: 'btn btn-quiet btn-sm mono', dataset: { uiCmd: 'open-explain', eventId: c.event_id }, text: String(c.event_id).slice(0, 10) }) : null,
          ]);
        })),
      ]),
      dr.markedFpGateId === rec.gate_id ? h('div', { className: 'notice-box is-ok' }, [
        h('div', { className: 'review-foot' }, [
          h('span', { text: '已记录误拦反馈' }),
          h('button', { type: 'button', className: 'btn btn-primary btn-sm', dataset: { uiCmd: 'jump-refine-from-drawer', gateId: rec.gate_id } }, [
            h('span', { text: '查看缩窄方案' }),
            iconSvg('arrowRight'),
          ]),
        ]),
      ]) : null,
    ]);

    foot.hidden = false;
    setChildren(foot, [
      dr.showMore ? h('input', { id: 'drawer-fb-note', className: 'text-input', type: 'text', placeholder: '可选备注（例如：docs 目录临时脚本）', autocomplete: 'off' }) : null,
      h('div', { className: 'drawer-foot-row' }, [
        h('div', { className: 'ws-actions' }, [
          h('button', { type: 'button', className: 'btn btn-danger-soft btn-sm', dataset: { uiCmd: 'mark-feedback', label: 'false_positive', eventId: rec.event_id, gateId: rec.gate_id }, text: '标记误拦' }),
          h('button', { type: 'button', className: 'btn btn-sm', dataset: { uiCmd: 'mark-feedback', label: 'true_save', eventId: rec.event_id, gateId: rec.gate_id }, text: '确认有效' }),
          dr.showMore && rec.playbook_id ? h('button', { type: 'button', className: 'btn btn-quiet btn-sm', dataset: { uiCmd: 'mark-feedback', label: 'unhelpful', eventId: rec.event_id, gateId: rec.gate_id }, text: '手册无帮助' }) : null,
          dr.showMore ? h('button', { type: 'button', className: 'btn btn-quiet btn-sm', dataset: { uiCmd: 'mark-feedback', label: 'mute', eventId: rec.event_id, gateId: rec.gate_id }, text: '静音' }) : null,
        ]),
        h('button', { type: 'button', className: 'btn btn-quiet btn-sm', dataset: { uiCmd: 'toggle-drawer-more' }, text: dr.showMore ? '收起备注' : '更多' }),
      ]),
    ]);
  }

  /* ---------- Global Ctrl+K Command Palette & About Modal ---------- */

  function renderCmdk() {
    const modal = document.getElementById('cmdk-modal');
    const listEl = document.getElementById('cmdk-list');
    const c = STATE.cmdk;
    if (!c.open) {
      closeModalDialog(modal);
      return;
    }
    openModalDialog(modal);

    const nodes = [];
    if (c.loading) {
      nodes.push(h('div', { className: 'empty-card', text: '正在检索事件…' }));
      setChildren(listEl, nodes);
      return;
    }

    if (c.lookupError) {
      nodes.push(h('div', { className: 'notice-box is-danger', text: c.lookupError }));
    }

    if (c.ambiguous && c.ambiguous.length) {
      nodes.push(h('div', { className: 'cmdk-group', text: '匹配到多条事件，点击选择' }));
      c.ambiguous.forEach(function (item) {
        nodes.push(h('button', {
          type: 'button',
          className: 'cmdk-item',
          dataset: { uiCmd: 'cmdk-pick-explain', eventId: item.event_id, gateId: item.gate_id },
        }, [
          h('span', { className: 'mono', text: String(item.event_id || '') + ' · ' + String(item.gate_id || '') }),
          h('span', { className: 'cmdk-meta', text: clientDisplayName(item.client) + ' · ' + verdictInfo(item.verdict)[0] }),
        ]));
      });
      setChildren(listEl, nodes);
      return;
    }

    const q = c.query.trim();
    if (q) {
      nodes.push(h('div', { className: 'cmdk-group', text: '按事件 ID 核验' }));
      nodes.push(h('button', {
        type: 'button',
        className: 'cmdk-item is-active',
        dataset: { uiCmd: 'cmdk-lookup-event', eventId: q },
      }, [
        h('span', null, ['查找事件 ', h('code', { text: q })]),
        h('span', { className: 'cmdk-meta', text: 'Enter' }),
      ]));
    }

    const ql = q.toLowerCase();
    const gates = ((STATE.data && STATE.data.gates) || []).filter(function (g) {
      if (!ql) return true;
      return (String(g.id || '') + ' ' + String(g.title || '')).toLowerCase().includes(ql);
    }).slice(0, 6);

    if (gates.length) {
      nodes.push(h('div', { className: 'cmdk-group', text: '门禁' }));
      gates.forEach(function (g) {
        nodes.push(h('button', {
          type: 'button',
          className: 'cmdk-item',
          dataset: { uiCmd: 'cmdk-open-gate', gateKey: gateKey(g) },
        }, [
          h('span', { text: gateTitle(g) }),
          h('span', { className: 'cmdk-meta', text: modeZh(g.state, g.action) }),
        ]));
      });
    }

    const actions = [
      { label: '立一条新规矩', view: 'compose', meta: '立规矩' },
      { label: '查看客户端挂载状态', view: 'clients', meta: '客户端' },
      { label: '查看核验样例', view: 'home:evidence', meta: '总览' },
      { label: '检查全局降级建议', view: 'gates', meta: '门禁' },
    ].filter(function (a) { return !ql || a.label.toLowerCase().includes(ql); });

    if (actions.length) {
      nodes.push(h('div', { className: 'cmdk-group', text: '工作区操作' }));
      actions.forEach(function (a) {
        nodes.push(h('button', {
          type: 'button',
          className: 'cmdk-item',
          dataset: { uiCmd: 'cmdk-go', view: a.view },
        }, [
          h('span', { text: a.label }),
          h('span', { className: 'cmdk-meta', text: a.meta }),
        ]));
      });
    }

    setChildren(listEl, nodes);
  }

  function renderAbout() {
    const modal = document.getElementById('about-modal');
    if (!STATE.aboutOpen) {
      closeModalDialog(modal);
      return;
    }
    openModalDialog(modal);
    const s = STATE.data || {};
    const sub = document.getElementById('about-sub');
    if (sub) sub.textContent = 'v' + String(s.version || '1.4.0') + ' · 本地按需控制台 · 零常驻进程';
    setChildren(document.getElementById('about-body'), [
      h('p', { text: 'Scargate 将历史纠偏与红线转为可回测的本地确定性门禁，并在拦截时附带经过核验的恢复手册。匹配与回测零模型调用。' }),
      h('div', { className: 'shortcut-grid' }, [
        ['全局搜索 / 查事件', 'Ctrl K'],
        ['门禁详情切换', '↑ / ↓'],
        ['返回列表 / 关闭浮层', 'Esc'],
        ['立规矩提交回测', 'Ctrl Enter'],
      ].map(function (p) {
        return h('div', { className: 'shortcut-row' }, [h('span', { text: p[0] }), h('span', { className: 'kbd', text: p[1] })]);
      })),
    ]);
  }

  /* ---------- Master Render & Async Flows ---------- */

  function renderAll() {
    if (!STATE.data) return;
    const s = STATE.data;
    const warnEl = document.getElementById('warnings');
    if (warnEl) {
      const ws = s.warnings || [];
      warnEl.textContent = ws.join('\n');
      warnEl.hidden = ws.length === 0;
    }

    renderSidebar(s);

    const ws = document.getElementById('workspace');
    if (ws) ws.classList.toggle('is-compact', STATE.view !== 'home');

    const root = document.getElementById('view-root');
    if (STATE.view === 'home') setChildren(root, renderHome(s));
    else if (STATE.view === 'home:evidence') setChildren(root, renderEvidenceSubView(s));
    else if (STATE.view === 'home:scars') setChildren(root, renderScarsSubView(s));
    else if (STATE.view === 'gates') setChildren(root, renderGates(s));
    else if (STATE.view === 'compose') setChildren(root, renderCompose(s));
    else if (STATE.view === 'compose:agents') setChildren(root, renderAgentsSubView(s));
    else if (STATE.view === 'compose:soft') setChildren(root, renderSoftSubView(s));
    else if (STATE.view === 'clients') setChildren(root, renderClients(s));
    else if (STATE.view === 'clients:health') setChildren(root, renderHealthSubView(s));

    renderDrawer();
    renderCmdk();
    renderAbout();
  }

  async function refresh() {
    try {
      const res = await apiGet('/api/state');
      if (!res.ok) throw new Error((res.data && res.data.error) || ('加载失败 (' + res.status + ')'));
      STATE.data = res.data;
      renderAll();
    } catch (e) {
      showToast(e.message, 'error');
    }
  }

  async function openExplain(eventId, gateId) {
    const eid = String(eventId || '').trim();
    const seq = ++STATE.drawer.reqSeq;
    STATE.drawer.open = true;
    STATE.drawer.loading = true;
    STATE.drawer.error = '';
    STATE.drawer.record = null;
    STATE.drawer.candidates = [];
    STATE.drawer.showMore = false;
    STATE.drawer.markedFpGateId = '';
    renderDrawer();

    if (!eid) {
      STATE.drawer.loading = false;
      STATE.drawer.error = '请输入事件 ID 或前缀。';
      renderDrawer();
      return;
    }

    try {
      let url = '/api/explain?event_id=' + encodeURIComponent(eid);
      if (gateId) url += '&gate_id=' + encodeURIComponent(gateId);
      const res = await apiGet(url);
      if (seq !== STATE.drawer.reqSeq) return;
      STATE.drawer.loading = false;
      if (res.status === 200 && res.data && res.data.status === 'ok') {
        STATE.drawer.status = 'ok';
        STATE.drawer.record = res.data.record;
      } else if (res.status === 409 && res.data && res.data.status === 'ambiguous') {
        STATE.drawer.status = 'ambiguous';
        STATE.drawer.candidates = res.data.candidates || [];
      } else if (res.status === 404) {
        STATE.drawer.status = 'not_found';
        STATE.drawer.error = '未在本地账本中找到匹配事件：' + eid;
      } else {
        STATE.drawer.status = 'error';
        STATE.drawer.error = (res.data && res.data.error) || ('查询失败 (' + res.status + ')');
      }
    } catch (e) {
      if (seq !== STATE.drawer.reqSeq) return;
      STATE.drawer.loading = false;
      STATE.drawer.error = e.message;
    }
    renderDrawer();
  }

  async function runCmdkEventLookup(eid) {
    STATE.cmdk.loading = true;
    STATE.cmdk.lookupError = '';
    STATE.cmdk.ambiguous = null;
    renderCmdk();
    try {
      const res = await apiGet('/api/explain?event_id=' + encodeURIComponent(eid));
      STATE.cmdk.loading = false;
      if (res.status === 200 && res.data && res.data.status === 'ok') {
        STATE.cmdk.open = false;
        renderCmdk();
        STATE.drawer.open = true;
        STATE.drawer.loading = false;
        STATE.drawer.status = 'ok';
        STATE.drawer.record = res.data.record;
        STATE.drawer.error = '';
        STATE.drawer.markedFpGateId = '';
        renderDrawer();
        return;
      }
      if (res.status === 409 && res.data && res.data.status === 'ambiguous') {
        STATE.cmdk.ambiguous = res.data.candidates || [];
      } else {
        STATE.cmdk.lookupError = (res.data && res.data.error) || ('未找到事件：' + eid);
      }
    } catch (e) {
      STATE.cmdk.loading = false;
      STATE.cmdk.lookupError = e.message;
    }
    renderCmdk();
  }

  async function runRefinePreview(gid, scope) {
    const key = scope + '::' + gid;
    STATE.pendingConfirm = null;
    STATE.refineState = { gateKey: key, loading: true, error: '', previewId: null, result: null, pickIndex: 0, showRawDiff: false, receipt: null };
    renderAll();
    try {
      const res = await apiPost({ action: 'refine_preview', gate_id: gid, scope: scope });
      STATE.refineState = { gateKey: key, loading: false, error: '', previewId: res.preview_id, result: res.result, pickIndex: 0, showRawDiff: false, receipt: null };
    } catch (err) {
      STATE.refineState = { gateKey: key, loading: false, error: err.message, previewId: null, result: null, pickIndex: 0, showRawDiff: false, receipt: null };
    }
    renderAll();
  }

  async function runPinPreview() {
    const rule = STATE.pinState.rule.trim();
    if (!rule) {
      showToast('请先输入一条自然语言规矩。', 'warn');
      return;
    }
    STATE.pendingConfirm = null;
    STATE.pinState.loading = true;
    STATE.pinState.error = '';
    STATE.pinState.receipt = null;
    renderAll();
    try {
      const res = await apiPost({
        action: 'pin_preview',
        rule: rule,
        scope: STATE.pinState.scope,
        provider: STATE.pinState.provider,
      });
      STATE.pinState.loading = false;
      STATE.pinState.previewId = res.preview_id;
      STATE.pinState.result = res.result;
      STATE.pinState.stale = false;
    } catch (err) {
      STATE.pinState.loading = false;
      STATE.pinState.error = err.message;
    }
    renderAll();
  }

  /* ---------- Event Delegation & Keyboard Shortcuts ---------- */

  document.addEventListener('input', function (ev) {
    const t = ev.target;
    if (!t) return;
    if (t.id === 'gates-search-input') {
      STATE.gateQuery = t.value;
      renderAll();
      const el = document.getElementById('gates-search-input');
      if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }
    } else if (t.id === 'pin-input') {
      STATE.pinState.rule = t.value;
      if (STATE.pinState.result && !STATE.pinState.stale) {
        STATE.pinState.stale = true;
        STATE.pendingConfirm = null;
        renderAll();
        const el = document.getElementById('pin-input');
        if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }
      }
    } else if (t.id === 'cmdk-input') {
      STATE.cmdk.query = t.value;
      STATE.cmdk.ambiguous = null;
      STATE.cmdk.lookupError = '';
      renderCmdk();
    }
  });

  document.addEventListener('change', async function (ev) {
    const t = ev.target;
    if (!t) return;
    if (t.id === 'pin-provider') {
      STATE.pinState.provider = t.value;
      if (STATE.pinState.result) STATE.pinState.stale = true;
      STATE.pendingConfirm = null;
      renderAll();
    } else if (t.id === 'pin-scope') {
      STATE.pinState.scope = t.value;
      if (STATE.pinState.result) STATE.pinState.stale = true;
      STATE.pendingConfirm = null;
      renderAll();
    } else if (t.id === 'refine-pick-select') {
      STATE.refineState.pickIndex = Number(t.value || 0);
      STATE.pendingConfirm = null;
      renderAll();
    } else if (t.id === 'gate-mode-select') {
      const nextMode = t.value;
      const curMode = t.dataset.currentMode;
      const gid = t.dataset.gateId;
      const scope = t.dataset.scope || 'global';
      if (nextMode === curMode) return;
      if (nextMode === 'enforce' || nextMode === 'retired') {
        STATE.pendingConfirm = { type: 'mode', gateKey: scope + '::' + gid, mode: nextMode };
        renderAll();
      } else {
        try {
          await apiPost({ action: 'set_mode', gate_id: gid, scope: scope, new_mode: nextMode });
          STATE.pendingConfirm = null;
          showToast('已切换门禁模式为 ' + modeZh(nextMode));
          await refresh();
        } catch (err) {
          showToast(err.message, 'error');
          renderAll();
        }
      }
    }
  });

  document.addEventListener('keydown', function (ev) {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') {
      ev.preventDefault();
      STATE.cmdk.open = !STATE.cmdk.open;
      STATE.cmdk.query = '';
      STATE.cmdk.ambiguous = null;
      STATE.cmdk.lookupError = '';
      renderCmdk();
      if (STATE.cmdk.open) {
        const inp = document.getElementById('cmdk-input');
        if (inp) { inp.value = ''; inp.focus(); }
      }
      return;
    }

    if (ev.key === 'Escape') {
      if (STATE.cmdk.open || STATE.aboutOpen || STATE.drawer.open) return;
      if (STATE.view === 'gates' && STATE.gateViewMode === 'detail') {
        STATE.gateViewMode = 'list';
        renderAll();
        return;
      }
    }

    if (STATE.cmdk.open && ev.key === 'Enter' && ev.target && ev.target.id === 'cmdk-input') {
      if (ev.isComposing || ev.keyCode === 229) return;
      const q = STATE.cmdk.query.trim();
      if (q) {
        ev.preventDefault();
        runCmdkEventLookup(q);
      }
      return;
    }

    if (ev.target && ev.target.id === 'pin-input' && (ev.ctrlKey || ev.metaKey) && ev.key === 'Enter') {
      if (ev.isComposing || ev.keyCode === 229) return;
      ev.preventDefault();
      runPinPreview();
      return;
    }

    const inInput = ev.target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(ev.target.tagName);
    if (!inInput && STATE.view === 'gates' && STATE.gateViewMode === 'detail' && (ev.key === 'ArrowDown' || ev.key === 'ArrowUp')) {
      const sibs = filteredGates(STATE.data || {});
      const idx = sibs.findIndex(function (g) { return gateKey(g) === STATE.selectedGateKey; });
      if (idx >= 0) {
        const nextIdx = ev.key === 'ArrowDown' ? Math.min(sibs.length - 1, idx + 1) : Math.max(0, idx - 1);
        if (nextIdx !== idx) {
          ev.preventDefault();
          STATE.selectedGateKey = gateKey(sibs[nextIdx]);
          STATE.pendingConfirm = null;
          renderAll();
        }
      }
    }
  });

  document.addEventListener('click', async function (ev) {
    const target = ev.target.closest('[data-ui-cmd]');
    if (!target) return;
    const cmd = target.dataset.uiCmd;

    try {
      if (cmd === 'dismiss-toast') {
        dismissToast();
      } else if (cmd === 'toggle-sidebar') {
        STATE.sidebarCollapsed = !STATE.sidebarCollapsed;
        renderSidebar(STATE.data || {});
      } else if (cmd === 'cycle-theme') {
        const order = ['auto', 'light', 'dark'];
        applyTheme(order[(order.indexOf(STATE.theme) + 1) % order.length], true);
      } else if (cmd === 'open-about') {
        STATE.aboutOpen = true;
        renderAbout();
      } else if (cmd === 'close-about') {
        STATE.aboutOpen = false;
        renderAbout();
      } else if (cmd === 'close-cmdk') {
        STATE.cmdk.open = false;
        renderCmdk();
      } else if (cmd === 'open-cmdk') {
        STATE.cmdk.open = true;
        STATE.cmdk.query = '';
        STATE.cmdk.ambiguous = null;
        STATE.cmdk.lookupError = '';
        renderCmdk();
        const inp = document.getElementById('cmdk-input');
        if (inp) { inp.value = ''; inp.focus(); }
      } else if (cmd === 'cmdk-lookup-event') {
        await runCmdkEventLookup(target.dataset.eventId);
      } else if (cmd === 'cmdk-pick-explain') {
        STATE.cmdk.open = false;
        renderCmdk();
        await openExplain(target.dataset.eventId, target.dataset.gateId);
      } else if (cmd === 'cmdk-open-gate') {
        STATE.cmdk.open = false;
        STATE.view = 'gates';
        STATE.gateFilter = 'all';
        STATE.selectedGateKey = target.dataset.gateKey;
        STATE.gateViewMode = 'detail';
        renderAll();
      } else if (cmd === 'cmdk-go') {
        STATE.cmdk.open = false;
        STATE.view = target.dataset.view || 'home';
        renderAll();
      } else if (cmd === 'go') {
        STATE.view = target.dataset.view || 'home';
        if (STATE.view === 'gates') {
          if (target.dataset.filter) STATE.gateFilter = target.dataset.filter;
          STATE.gateViewMode = 'list';
        }
        STATE.pendingConfirm = null;
        renderAll();
      } else if (cmd === 'toggle-home-stats') {
        STATE.homeStatsOpen = !STATE.homeStatsOpen;
        renderAll();
      } else if (cmd === 'refresh') {
        await refresh();
        showToast('已刷新本地账本');
      } else if (cmd === 'open-gate') {
        STATE.view = 'gates';
        STATE.selectedGateKey = target.dataset.gateKey;
        STATE.gateViewMode = 'detail';
        STATE.pendingConfirm = null;
        renderAll();
      } else if (cmd === 'jump-gate-id') {
        const gid = target.dataset.gateId;
        const match = ((STATE.data && STATE.data.gates) || []).find(function (g) {
          return g.id === gid || ('project:' + g.id) === gid;
        });
        STATE.view = 'gates';
        STATE.gateFilter = 'all';
        if (match) {
          STATE.selectedGateKey = gateKey(match);
          STATE.gateViewMode = 'detail';
        } else {
          STATE.gateViewMode = 'list';
        }
        renderAll();
      } else if (cmd === 'back-to-gates') {
        STATE.gateViewMode = 'list';
        STATE.pendingConfirm = null;
        renderAll();
      } else if (cmd === 'toggle-reconcile') {
        STATE.reconcileOpen = !STATE.reconcileOpen;
        renderAll();
      } else if (cmd === 'run-reconcile') {
        const res = await apiPost({ action: 'reconcile' });
        const n = (res.transitions || []).length;
        STATE.reconcileOpen = false;
        showToast(n ? ('已应用降级建议：共 ' + n + ' 条') : '当前无需降级');
        await refresh();
      } else if (cmd === 'cancel-confirm') {
        STATE.pendingConfirm = null;
        renderAll();
      } else if (cmd === 'confirm-mode') {
        await apiPost({ action: 'set_mode', gate_id: target.dataset.gateId, scope: target.dataset.scope, new_mode: target.dataset.mode });
        STATE.pendingConfirm = null;
        showToast('门禁模式已更新');
        await refresh();
      } else if (cmd === 'refine-preview') {
        await runRefinePreview(target.dataset.gateId, target.dataset.scope || 'global');
      } else if (cmd === 'request-refine-apply') {
        STATE.pendingConfirm = { type: 'refine', previewId: target.dataset.previewId, pick: Number(target.dataset.pick) };
        renderAll();
      } else if (cmd === 'confirm-refine-apply') {
        const applied = await apiPost({
          action: 'refine_apply',
          preview_id: target.dataset.previewId,
          pick: Number(target.dataset.pick),
        });
        STATE.pendingConfirm = null;
        STATE.refineState = {
          gateKey: STATE.refineState.gateKey,
          loading: false,
          error: '',
          previewId: null,
          result: null,
          pickIndex: 0,
          showRawDiff: false,
          receipt: applied,
        };
        showToast('已应用缩窄并备份原规则');
        await refresh();
      } else if (cmd === 'prefill-compose') {
        STATE.pinState = {
          rule: target.dataset.ruleText || '',
          scope: STATE.pinState.scope,
          provider: STATE.pinState.provider,
          previewId: null,
          result: null,
          stale: false,
          loading: false,
          error: '',
          receipt: null,
        };
        STATE.view = 'compose';
        renderAll();
        const inp = document.getElementById('pin-input');
        if (inp) inp.focus();
      } else if (cmd === 'pin-preview') {
        await runPinPreview();
      } else if (cmd === 'request-pin-enforce') {
        STATE.pendingConfirm = { type: 'pin-enforce' };
        renderAll();
      } else if (cmd === 'pin-save') {
        if (!STATE.pinState.previewId || STATE.pinState.stale) return;
        const saved = await apiPost({
          action: 'pin_save',
          preview_id: STATE.pinState.previewId,
          state: target.dataset.saveState || 'shadow',
        });
        STATE.pendingConfirm = null;
        STATE.pinState.previewId = null;
        STATE.pinState.result = null;
        STATE.pinState.receipt = saved;
        showToast(saved.archived_soft ? '已归档到个人偏好' : '门禁已保存并编译');
        await refresh();
      } else if (cmd === 'open-client') {
        STATE.view = 'clients';
        STATE.expandedClients[target.dataset.client] = true;
        renderAll();
      } else if (cmd === 'toggle-client-row') {
        const c = target.dataset.client;
        STATE.expandedClients[c] = !STATE.expandedClients[c];
        renderAll();
      } else if (cmd === 'open-explain') {
        await openExplain(target.dataset.eventId, target.dataset.gateId);
      } else if (cmd === 'close-drawer') {
        STATE.drawer.open = false;
        renderDrawer();
      } else if (cmd === 'toggle-drawer-more') {
        STATE.drawer.showMore = !STATE.drawer.showMore;
        renderDrawer();
      } else if (cmd === 'mark-feedback') {
        const noteEl = document.getElementById('drawer-fb-note');
        const note = noteEl ? noteEl.value.trim() : '';
        const lbl = target.dataset.label;
        const gid = target.dataset.gateId;
        const eid = target.dataset.eventId;
        await apiPost({ action: 'mark_feedback', gate_id: gid, event_id: eid, label: lbl, note: note });
        await refresh();
        await openExplain(eid, gid);
        if (lbl === 'false_positive') {
          STATE.drawer.markedFpGateId = gid;
          renderDrawer();
        }
        showToast('已记录人工反馈');
      } else if (cmd === 'jump-refine-from-drawer') {
        const rawGid = target.dataset.gateId || '';
        const isProj = rawGid.startsWith('project:');
        const bareId = isProj ? rawGid.slice(8) : rawGid;
        const scope = isProj ? 'project' : 'global';
        STATE.drawer.open = false;
        STATE.view = 'gates';
        STATE.gateFilter = 'all';
        STATE.selectedGateKey = scope + '::' + bareId;
        STATE.gateViewMode = 'detail';
        renderAll();
        await runRefinePreview(bareId, scope);
      } else if (cmd === 'copy-inline') {
        await copyInPlace(target.dataset.copyValue || '', target);
      }
    } catch (err) {
      showToast(err.message || '操作失败', 'error');
    }
  });

  /* ---------- Native Dialog Lifecycle, Fallbacks & Cross-Tab Theme Sync ---------- */

  (function wireNativeOverlays() {
    const dialogBindings = [
      ['explain-drawer', function () { STATE.drawer.open = false; }],
      ['cmdk-modal', function () { STATE.cmdk.open = false; }],
      ['about-modal', function () { STATE.aboutOpen = false; }],
    ];

    dialogBindings.forEach(function (pair) {
      const dlg = document.getElementById(pair[0]);
      if (!dlg) return;
      dlg.addEventListener('close', function () {
        dlg.returnValue = '';
        dlg.removeAttribute('data-closing');
        pair[1]();
      });
      dlg.addEventListener('cancel', function (ev) {
        if (!supportsTopLayerExit() && typeof dlg.getAnimations === 'function') {
          ev.preventDefault();
          closeModalDialog(dlg);
        }
      });
    });

    // Progressive enhancement light-dismiss fallback for browsers without <dialog closedby="any">
    if (!('closedBy' in HTMLDialogElement.prototype)) {
      const outside = function (e, dlg) {
        const r = dlg.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      document.querySelectorAll('dialog[closedby="any"]').forEach(function (dlg) {
        let pressedOutside = false;
        dlg.addEventListener('pointerdown', function (e) { pressedOutside = outside(e, dlg); });
        dlg.addEventListener('pointerup', function (e) {
          if (pressedOutside && outside(e, dlg)) closeModalDialog(dlg);
        });
      });
    }

    // Pause toast auto-dismiss while focused or hovered
    const toastBar = document.getElementById('toast-bar');
    if (toastBar) {
      const pause = function () {
        STATE.toastPaused = true;
        if (STATE.toastTimer) { clearTimeout(STATE.toastTimer); STATE.toastTimer = null; }
      };
      const resume = function () {
        STATE.toastPaused = false;
        scheduleToastDismiss();
      };
      toastBar.addEventListener('mouseenter', pause);
      toastBar.addEventListener('mouseleave', resume);
      toastBar.addEventListener('focusin', pause);
      toastBar.addEventListener('focusout', function (ev) {
        if (!toastBar.contains(ev.relatedTarget)) resume();
      });
    }

    window.addEventListener('storage', function (ev) {
      if (ev.key === THEME_STORAGE_KEY) {
        applyTheme(ev.newValue || 'auto', false);
      }
    });
  })();

  var initialTheme = 'auto';
  try { initialTheme = localStorage.getItem(THEME_STORAGE_KEY) || 'auto'; } catch (_e) { initialTheme = 'auto'; }
  applyTheme(initialTheme, false);
  refresh();
})();
