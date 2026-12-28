/* 云翼 SkyRoute 前端：会话、SSE、航线可视化、模型设置 */
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const state = {
    convId: null,
    route: null,
    routeId: null,
    routeSaved: false,
    routeTarget: null,
    health: null,
    settings: null,
    isSending: false,
    isSaving: false,
    isRecording: false,
    recorder: null,
    chunks: [],
    recognition: null,
    heroShape: 'circle',
    heroRoute: null,
    adminPassword: '',
  };

  const HERO_CONFIG = {
    circle: { shape: 'circle', radius: 200, altitude: 60, count: 8 },
    rect: { shape: 'rect', width: 300, height: 400, altitude: 80, count: 4 },
    line: { shape: 'line', altitude: 100, count: 5 },
  };

  // ============================================================
  // 基础工具
  // ============================================================
  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function inlineMd(text) {
    return text
      .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      .replace(/`([^`]+)`/g, '<code>$1</code>');
  }

  function md(text) {
    const lines = esc(text == null ? '' : text).split(/\r?\n/);
    let html = '';
    let listOpen = false;
    const closeList = () => { if (listOpen) { html += '</ul>'; listOpen = false; } };
    for (const raw of lines) {
      const trimmed = raw.trim();
      if (!trimmed) { closeList(); continue; }
      let match;
      if ((match = trimmed.match(/^#{2,4}\s+(.*)$/))) {
        closeList();
        html += `<h4>${inlineMd(match[1])}</h4>`;
        continue;
      }
      if ((match = raw.match(/^(\s*)[-*]\s+(.*)$/))) {
        if (!listOpen) { html += '<ul>'; listOpen = true; }
        const cls = match[1].length >= 2 ? ' class="sub"' : '';
        html += `<li${cls}>${inlineMd(match[2])}</li>`;
        continue;
      }
      closeList();
      html += `<p>${inlineMd(trimmed)}</p>`;
    }
    closeList();
    return html || '<p></p>';
  }

  function fmtDistance(m) {
    const num = Number(m);
    if (!Number.isFinite(num)) return '--';
    return num >= 1000 ? `${(num / 1000).toFixed(2)} km` : `${Math.round(num)} m`;
  }

  function fmtDuration(seconds) {
    const num = Number(seconds);
    if (!Number.isFinite(num)) return '--';
    const total = Math.round(num);
    if (total < 60) return `${total} 秒`;
    return `${Math.floor(total / 60)} 分 ${total % 60} 秒`;
  }

  function toast(message, kind = '') {
    const wrap = $('toastWrap');
    if (!wrap) return;
    const el = document.createElement('div');
    el.className = 'toast' + (kind ? ' ' + kind : '');
    el.textContent = message;
    wrap.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transition = 'opacity .25s';
      setTimeout(() => el.remove(), 280);
    }, 3200);
  }

  async function api(url, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (state.adminPassword) headers['X-Admin-Password'] = state.adminPassword;
    const init = { ...options, headers };
    if (typeof init.body === 'string' && !init.headers['Content-Type']) {
      init.headers['Content-Type'] = 'application/json';
    }
    const res = await fetch(url, init);
    const text = await res.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (err) { data = { raw: text }; }
    if (!res.ok) {
      throw new Error(data.message || data.error || data.detail || `请求失败（HTTP ${res.status}）`);
    }
    return data;
  }

  const scrollMsgs = () => {
    const box = $('msgs');
    if (box) box.scrollTop = box.scrollHeight;
  };

  // ============================================================
  // 地图绘制（本地米制坐标 → SVG，不依赖外部地图库）
  // ============================================================
  let mapSeq = 0;

  function drawMap(svg, route, options = {}) {
    if (!svg) return;
    const W = options.width || 440;
    const H = options.height || 260;
    const waypoints = (route && route.waypoints) || [];
    if (!waypoints.length) {
      svg.innerHTML = `<text class="map-empty-note" x="${W / 2}" y="${H / 2}" text-anchor="middle">暂无航线</text>`;
      return;
    }
    const center = route.center || { lng: waypoints[0].lng, lat: waypoints[0].lat };
    const cos = Math.cos((Number(center.lat) * Math.PI) / 180);
    const allZones = (route.zones_checked || []).map((z) => ({
      x: (Number(z.lng) - Number(center.lng)) * 111320 * cos,
      y: (Number(z.lat) - Number(center.lat)) * 111320,
      r: Math.max(1, Number(z.radius_m) || 0),
    }));
    const pts = waypoints.map((wp) => ({
      x: (Number(wp.lng) - Number(center.lng)) * 111320 * cos,
      y: (Number(wp.lat) - Number(center.lat)) * 111320,
    }));

    let minX = 0, maxX = 0, minY = 0, maxY = 0;
    for (const p of pts) {
      minX = Math.min(minX, p.x); maxX = Math.max(maxX, p.x);
      minY = Math.min(minY, p.y); maxY = Math.max(maxY, p.y);
    }
    // 把几千公里外的示例禁飞区排除在地图视野之外，避免把本地航线压缩成一个点
    const routeExtent = Math.max(maxX - minX, maxY - minY, Math.abs(minX), Math.abs(maxX), Math.abs(minY), Math.abs(maxY));
    const zoneReach = Math.max(1500, routeExtent * 2.5);
    const zones = allZones.filter((z) => Math.hypot(z.x, z.y) - z.r <= zoneReach);
    for (const z of zones) {
      minX = Math.min(minX, z.x - z.r); maxX = Math.max(maxX, z.x + z.r);
      minY = Math.min(minY, z.y - z.r); maxY = Math.max(maxY, z.y + z.r);
    }
    const pad = 30;
    const spanX = Math.max(maxX - minX, 140);
    const spanY = Math.max(maxY - minY, 140);
    const scale = Math.min((W - 2 * pad) / spanX, (H - 2 * pad) / spanY);
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    const X = (m) => W / 2 + (m - cx) * scale;
    const Y = (m) => H / 2 - (m - cy) * scale;
    const id = `map-${++mapSeq}`;

    let out = `<defs><marker id="arrow-${id}" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" fill="var(--brand)"/></marker></defs>`;
    out += '<g class="map-grid">';
    for (let gx = 20; gx < W; gx += 40) out += `<line x1="${gx}" y1="0" x2="${gx}" y2="${H}"/>`;
    for (let gy = 20; gy < H; gy += 40) out += `<line x1="0" y1="${gy}" x2="${W}" y2="${gy}"/>`;
    out += '</g>';

    zones.forEach((z, index) => {
      const zx = X(z.x), zy = Y(z.y), zr = Math.max(7, z.r * scale);
      out += `<circle class="map-zone" cx="${zx.toFixed(1)}" cy="${zy.toFixed(1)}" r="${zr.toFixed(1)}"/>`;
      if (zr > 18) {
        out += `<text class="map-zone-label" x="${zx.toFixed(1)}" y="${(zy - zr - 4).toFixed(1)}" text-anchor="middle">禁飞区 ${index + 1}</text>`;
      }
    });

    const cxp = X(0), cyp = Y(0);
    out += `<g class="map-center">`
      + `<line x1="${(cxp - 7).toFixed(1)}" y1="${cyp.toFixed(1)}" x2="${(cxp + 7).toFixed(1)}" y2="${cyp.toFixed(1)}"/>`
      + `<line x1="${cxp.toFixed(1)}" y1="${(cyp - 7).toFixed(1)}" x2="${cxp.toFixed(1)}" y2="${(cyp + 7).toFixed(1)}"/>`
      + `<circle class="map-center-dot" cx="${cxp.toFixed(1)}" cy="${cyp.toFixed(1)}" r="3"/>`
      + `</g>`;

    const displayPts = pts.slice();
    if (route.shape !== 'line' && pts.length > 2) displayPts.push(pts[0]);
    const poly = displayPts.map((p) => `${X(p.x).toFixed(1)},${Y(p.y).toFixed(1)}`).join(' ');
    const bad = route.safety_passed === false;
    const lineClass = 'map-route-line' + (options.animate ? ' animated' : '') + (bad ? ' bad' : '');
    const arrow = route.shape === 'line' ? ` marker-end="url(#arrow-${id})"` : '';
    out += `<polyline class="map-route-halo" points="${poly}"/>`;
    out += `<polyline class="${lineClass}" points="${poly}"${arrow}/>`;

    // 矩形最后一个航点与第一个重合，只画一次编号；圆形航点全部唯一
    const markerPts = pts.filter((p, index) => !(
      index === pts.length - 1 && index > 0 && Math.hypot(p.x - pts[0].x, p.y - pts[0].y) < 0.5
    ));
    markerPts.forEach((p, index) => {
      const inZone = zones.some((z) => Math.hypot(p.x - z.x, p.y - z.y) < z.r);
      const px = X(p.x), py = Y(p.y);
      out += `<circle class="map-wp${inZone ? ' bad' : ''}" cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="${options.small ? 3.2 : 4.2}"/>`;
      out += `<text class="map-wp-text" x="${(px + 5.5).toFixed(1)}" y="${(py - 5.5).toFixed(1)}">${index + 1}</text>`;
    });

    out += `<text class="map-compass" x="${W - 16}" y="20" text-anchor="middle">N ↑</text>`;
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    svg.innerHTML = out;
  }

  // ============================================================
  // Hero 实时预览
  // ============================================================
  async function loadHero(shape) {
    state.heroShape = shape;
    document.querySelectorAll('#heroShapes button').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.shape === shape);
    });
    const badge = $('heroBadge');
    badge.textContent = '计算中…';
    badge.className = 'hc-badge';
    const params = new URLSearchParams(HERO_CONFIG[shape] || HERO_CONFIG.circle);
    try {
      const route = await api(`/api/preview?${params.toString()}`);
      state.heroRoute = route;
      drawMap($('heroMap'), route, { width: 440, height: 260, animate: true });
      updateHero(route);
    } catch (err) {
      badge.textContent = '预览暂不可用';
      badge.className = 'hc-badge warn';
      $('heroFoot').textContent = err.message || '预览加载失败';
    }
  }

  function updateHero(route) {
    const params = route.parameters || {};
    const stats = route.stats || {};
    const shape = route.shape;
    const count = (route.waypoints || []).length;
    $('hcWp').textContent = `${count} 个`;
    $('hcAlt').textContent = `${params.altitude} m`;
    $('hcSize').textContent = shape === 'circle'
      ? `半径 ${params.radius} m`
      : shape === 'rect' ? `${params.width}×${params.height} m` : `直线 ${count} 点`;
    $('hcDist').textContent = fmtDistance(stats.distance_m);
    const badge = $('heroBadge');
    if (route.safety_passed) {
      badge.textContent = '安全校验通过';
      badge.className = 'hc-badge';
    } else {
      badge.textContent = `需避让 · ${(route.issues || []).length} 项`;
      badge.className = 'hc-badge warn';
    }
    const zoneCount = (route.zones_checked || []).length;
    $('heroFoot').textContent = `禁飞区 ${zoneCount} 处 · ${route.zones_source || '示例数据'}`;
  }

  // ============================================================
  // 对话消息与日志
  // ============================================================
  function welcomeHtml() {
    return [
      '<h4>👋 你好，我是云翼航线规划 Agent</h4>',
      '<p>直接告诉我飞行需求，我会先查禁飞区与气象，再生成航点并做安全校验。试试：</p>',
      '<ul>',
      '<li>「在办公区上空 60 米绕一圈，半径 200 米」</li>',
      '<li>「从北京飞到上海，高度 100 米，5 个航点」</li>',
      '<li>「查一下禁飞区和天气」</li>',
      '</ul>',
      '<p>当前未配置模型时使用演示模式；右上角「模型设置」可接入任意大模型。</p>',
    ].join('');
  }

  function addBubble(role, html, extraClass = '') {
    const msg = document.createElement('div');
    msg.className = 'msg ' + role;
    const bubble = document.createElement('div');
    bubble.className = 'bubble' + (extraClass ? ' ' + extraClass : '');
    bubble.innerHTML = html;
    msg.appendChild(bubble);
    $('msgs').appendChild(msg);
    scrollMsgs();
    return bubble;
  }

  function showTyping(text = '正在思考并调度工具…') {
    removeTyping();
    const el = document.createElement('div');
    el.id = 'typingIndicator';
    el.className = 'typing';
    el.innerHTML = `<span class="dots"><i></i><i></i><i></i></span><span>${esc(text)}</span>`;
    $('msgs').appendChild(el);
    scrollMsgs();
  }

  function removeTyping() {
    const el = $('typingIndicator');
    if (el) el.remove();
  }

  function appendToMsgs(node) {
    const typing = $('typingIndicator');
    if (typing && typing.parentNode === $('msgs')) $('msgs').insertBefore(node, typing);
    else $('msgs').appendChild(node);
    scrollMsgs();
  }

  function addLog(log) {
    const el = document.createElement('details');
    el.className = 'log';
    const ok = log.ok !== false;
    const label = log.label || log.tool || '工具';
    const args = log.arguments == null ? {} : log.arguments;
    const result = log.result == null ? {} : log.result;
    el.innerHTML = `<summary>
        <span class="dot ${ok ? 'ok' : 'err'}"></span>
        <span>${esc(label)} · <code>${esc(log.tool || 'tool')}</code></span>
        <span class="muted">#${esc(log.step == null ? '-' : log.step)} · ${esc(log.elapsed_ms == null ? '-' : log.elapsed_ms)}ms</span>
        <span class="chev">▶</span>
      </summary>
      <div class="body">
        <div class="label">模型传入参数</div>
        <pre>${esc(JSON.stringify(args, null, 2))}</pre>
        <div class="label">工具真实返回</div>
        <pre>${esc(JSON.stringify(result, null, 2))}</pre>
      </div>`;
    appendToMsgs(el);
    return el;
  }

  function renderRouteCard(log) {
    const route = log && log.result;
    if (!route || !Array.isArray(route.waypoints) || !route.waypoints.length) return;
    const params = route.parameters || {};
    const stats = route.stats || {};
    const passed = route.safety_passed !== false;
    const shape = route.shape;
    const sizeLabel = shape === 'circle'
      ? `半径 ${params.radius} m`
      : shape === 'rect' ? `${params.width}×${params.height} m`
        : `直线 ${(stats.waypoint_count || route.waypoints.length)} 点`;

    const card = document.createElement('div');
    card.className = 'route-card';
    card.innerHTML = `<div class="route-card-head">
        <div class="route-card-title">🗺️ 航线预览 · ${esc(route.route_name || 'Agent 航线')}</div>
        <span class="badge ${passed ? 'ok' : 'bad'}">${passed ? '安全校验通过' : '未通过 · ' + (route.issues || []).length + ' 项'}</span>
      </div>
      <div class="route-card-map">
        <svg class="map-svg" viewBox="0 0 760 250" role="img" aria-label="航线预览图"></svg>
      </div>
      <div class="route-card-stats">
        <span class="route-pill">形状 <b>${esc(route.shape_label || shape)}</b></span>
        <span class="route-pill">航点 <b>${(stats.waypoint_count || route.waypoints.length)} 个</b></span>
        <span class="route-pill">高度 <b>${esc(params.altitude)} m</b></span>
        <span class="route-pill">${shape === 'circle' ? '半径' : '尺寸'} <b>${esc(sizeLabel)}</b></span>
        <span class="route-pill">航程 <b>${fmtDistance(stats.distance_m)}</b></span>
        <span class="route-pill">预计 <b>${fmtDuration(stats.duration_s)}</b></span>
      </div>
      ${passed
        ? '<div class="route-ok-note">✅ 未发现高度 / 半径 / 禁飞区违规；结果已同步到右侧航线工作台。</div>'
        : `<div class="route-issues"><b>未通过原因：</b>${(route.issues || []).map((item) => `<div>• ${esc(item)}</div>`).join('')}<div style="margin-top:4px">本次未保存，可查看上方调用日志了解重试参数。</div></div>`}`;
    appendToMsgs(card);
    drawMap(card.querySelector('svg'), route, { width: 760, height: 250 });
  }

  // ============================================================
  // 右侧航线工作台
  // ============================================================
  function resetWorkbench() {
    state.route = null;
    state.routeId = null;
    state.routeSaved = false;
    state.routeTarget = null;
    $('wbBadge').textContent = '等待规划';
    $('wbBadge').className = 'badge';
    $('map').innerHTML = '';
    $('mapEmpty').style.display = 'flex';
    $('wbSummary').innerHTML = '规划结果会显示在这里：航线参数、安全校验、航点数与预计航程。';
    $('saveRouteBtn').disabled = true;
    $('saveRouteBtn').textContent = '保存到平台';
    $('downloadBtn').disabled = true;
    $('wpCount').textContent = '0 个航点';
    $('wpTable').innerHTML = '<div style="padding:12px;color:var(--muted);font-size:11px">暂无航点</div>';
  }

  function markSaved(result) {
    if (!result || !result.ok) return;
    state.routeSaved = true;
    state.routeTarget = result.target || state.routeTarget;
    const btn = $('saveRouteBtn');
    btn.disabled = true;
    btn.title = result.message || '已保存';
    if (state.routeTarget === 'platform') btn.textContent = '已写入平台 ✓';
    else if (state.routeTarget === 'local') btn.textContent = '已保存到本地 ✓';
    else btn.textContent = '已保存 ✓';
  }

  function handleSaveLog(result) {
    if (!result) return;
    if (!result.ok) {
      toast(result.message || '保存失败', 'err');
      return;
    }
    if (state.routeId && result.route_id === state.routeId) {
      markSaved(result);
      return;
    }
    if (!state.routeId && result.route_id) {
      loadRouteIntoWorkbench(result.route_id).then(() => {
        if (state.routeId === result.route_id) markSaved(result);
      }).catch(() => {});
    }
  }

  function showRoute(route, options = {}) {
    if (!route || !Array.isArray(route.waypoints) || !route.waypoints.length) return;
    state.route = route;
    state.routeId = route.route_id || null;
    state.routeSaved = !!options.saved;
    state.routeTarget = options.target || null;

    $('mapEmpty').style.display = 'none';
    drawMap($('map'), route, { width: 360, height: 250, small: true });

    const passed = route.safety_passed !== false;
    const params = route.parameters || {};
    const stats = route.stats || {};
    const center = route.center || {};
    const shape = route.shape;
    const shapeLabel = route.shape_label || ({ circle: '圆形', rect: '矩形', line: '直线' }[shape] || shape);
    const sizeText = shape === 'circle'
      ? `半径 ${params.radius} m`
      : shape === 'rect' ? `宽 ${params.width} m × 长 ${params.height} m`
        : `终点 (${params.end ? params.end.lng : '—'}, ${params.end ? params.end.lat : '—'})`;

    const badge = $('wbBadge');
    badge.textContent = passed ? '安全通过' : `未通过 · ${(route.issues || []).length} 项`;
    badge.className = 'badge ' + (passed ? 'ok' : 'bad');

    const metrics = [
      ['航点', `${stats.waypoint_count || route.waypoints.length} 个`],
      ['高度', `${params.altitude == null ? '—' : params.altitude} m`],
      ['航程', fmtDistance(stats.distance_m)],
    ];
    let html = `<div class="wb-title">${esc(route.route_name || 'Agent 航线')}</div>`
      + `<div>${esc(shapeLabel)} · ${esc(sizeText)} · 中心 (${esc(center.lng)}, ${esc(center.lat)})</div>`
      + `<div class="wb-metrics">${metrics.map(([k, v]) => `<div class="wb-metric"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`).join('')}</div>`;
    if (!passed) {
      html += `<div class="wb-issues">${(route.issues || []).map((item) => `<div>⚠️ ${esc(item)}</div>`).join('') || '<div>⚠️ 安全校验未通过</div>'}</div>`;
    } else if (route.zones_checked) {
      html += `<div style="margin-top:7px;font-size:10.5px">已检查禁飞区 ${route.zones_checked.length} 处 · ${esc(route.zones_source || '示例数据')}</div>`;
    }
    $('wbSummary').innerHTML = html;

    const saveBtn = $('saveRouteBtn');
    saveBtn.title = passed && route.route_id ? '写入低空平台；未配置平台时保存到本地' : '未通过安全校验或没有可保存的航线';
    if (passed && route.route_id) {
      saveBtn.disabled = false;
      saveBtn.textContent = '保存到平台';
      saveBtn.title = '写入低空平台；未配置平台时保存到本地';
      if (state.routeSaved) markSaved({ ok: true, target: state.routeTarget });
    } else {
      saveBtn.disabled = true;
      saveBtn.textContent = '保存到平台';
    }
    $('downloadBtn').disabled = false;

    const zones = route.zones_checked || [];
    const cos = Math.cos((Number(center.lat) * Math.PI) / 180);
    const rows = route.waypoints.map((wp, index) => {
      const inZone = zones.some((z) => {
        const dx = (Number(wp.lng) - Number(z.lng)) * 111320 * cos;
        const dy = (Number(wp.lat) - Number(z.lat)) * 111320;
        return Math.hypot(dx, dy) < Number(z.radius_m || 0);
      });
      return `<tr>
          <td style="${inZone ? 'color:var(--err);font-weight:800' : ''}">${index + 1}${inZone ? ' ⚠' : ''}</td>
          <td>${Number(wp.lng).toFixed(5)}</td>
          <td>${Number(wp.lat).toFixed(5)}</td>
          <td>${esc(wp.alt)}</td>
          <td>${esc(wp.speed)}</td>
        </tr>`;
    }).join('');
    $('wpCount').textContent = `${route.waypoints.length} 个航点`;
    $('wpTable').innerHTML = route.waypoints.length
      ? `<table class="wb-table"><thead><tr><th>#</th><th>经度</th><th>纬度</th><th>高度</th><th>速度</th></tr></thead><tbody>${rows}</tbody></table>`
      : '<div style="padding:12px;color:var(--muted);font-size:11px">暂无航点</div>';
  }

  async function refreshRouteState(routeId) {
    if (!routeId) return;
    try {
      const record = await api('/api/routes/' + encodeURIComponent(routeId));
      if (!record || !state.route || state.routeId !== routeId) return;
      if (record.saved && record.save_result) {
        markSaved({ ...record.save_result, ok: true, route_id: routeId });
      }
    } catch (err) { /* 历史记录中的旧航线可能已被清理，不影响展示 */ }
  }

  async function loadRouteIntoWorkbench(routeId) {
    const record = await api('/api/routes/' + encodeURIComponent(routeId));
    if (record && record.route) {
      showRoute(record.route, {
        saved: !!record.saved,
        target: record.save_result ? record.save_result.target : null,
      });
    }
  }

  async function saveCurrentRoute() {
    if (state.isSaving || !state.route || !state.routeId || state.route.safety_passed === false) return;
    state.isSaving = true;
    const btn = $('saveRouteBtn');
    const oldText = btn.textContent;
    btn.disabled = true;
    btn.textContent = '保存中…';
    try {
      const result = await api(`/api/routes/${encodeURIComponent(state.routeId)}/save`, { method: 'POST' });
      if (result.ok) {
        markSaved(result);
        toast(result.message || '航线已保存', 'ok');
      } else {
        btn.disabled = false;
        btn.textContent = oldText;
        toast(result.message || '保存失败', 'err');
      }
    } catch (err) {
      btn.disabled = false;
      btn.textContent = oldText;
      toast('保存失败：' + err.message, 'err');
    } finally {
      state.isSaving = false;
    }
  }

  function downloadCurrentRoute() {
    if (!state.route) return;
    const name = `skyroute-${state.routeId || 'draft'}.json`;
    const blob = new Blob([JSON.stringify(state.route, null, 2)], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    toast('已导出 ' + name, 'ok');
  }

  // ============================================================
  // 会话管理
  // ============================================================
  async function loadConversations() {
    const data = await api('/api/conversations');
    const items = data.conversations || [];
    const list = $('convlist');
    list.innerHTML = '';
    if (!items.length) {
      list.innerHTML = '<div style="font-size:11px;color:var(--muted);padding:8px 4px">还没有历史会话</div>';
      return items;
    }
    for (const conv of items) {
      const el = document.createElement('div');
      el.className = 'conv' + (conv.id === state.convId ? ' active' : '');
      el.innerHTML = `<span class="t" title="${esc(conv.title || '新对话')}">${esc(conv.title || '新对话')}</span>
        <button class="del" type="button" title="删除会话" aria-label="删除会话">×</button>`;
      el.addEventListener('click', (event) => {
        if (event.target.closest('.del')) {
          deleteConv(conv.id);
          return;
        }
        openConv(conv.id).catch((err) => toast('打开会话失败：' + err.message, 'err'));
      });
      list.appendChild(el);
    }
    return items;
  }

  async function newConv() {
    const conv = await api('/api/conversations', { method: 'POST' });
    state.convId = conv.id;
    $('msgs').innerHTML = '';
    resetWorkbench();
    addBubble('assistant', welcomeHtml());
    await loadConversations();
    if ($('q')) $('q').focus();
    return conv;
  }

  async function openConv(convId) {
    if (state.isSending) {
      toast('当前回答还在生成中，请稍候再切换会话');
      return;
    }
    const conv = await api('/api/conversations/' + encodeURIComponent(convId));
    state.convId = convId;
    $('msgs').innerHTML = '';
    resetWorkbench();
    let pendingSave = null;

    for (const message of conv.messages || []) {
      if (message.role === 'user') {
        addBubble('user', esc(message.content).replace(/\n/g, '<br>'));
        continue;
      }
      for (const log of message.logs || []) {
        addLog(log);
        if (log.tool === 'plan_route' && log.result && Array.isArray(log.result.waypoints) && log.result.waypoints.length) {
          renderRouteCard(log);
          showRoute(log.result, { saved: false });
        }
        if (log.tool === 'save_route' && log.result && log.result.ok) pendingSave = log.result;
      }
      addBubble('assistant', md(message.content || ''));
    }
    if (!(conv.messages || []).length) addBubble('assistant', welcomeHtml());

    if (pendingSave) handleSaveLog(pendingSave);
    else if (state.routeId) refreshRouteState(state.routeId);
    await loadConversations();
    scrollMsgs();
  }

  async function deleteConv(convId) {
    if (!window.confirm('删除这个会话？已保存的航线不会被删除。')) return;
    try {
      await api('/api/conversations/' + encodeURIComponent(convId), { method: 'DELETE' });
      if (state.convId === convId) {
        state.convId = null;
        await newConv();
      } else {
        await loadConversations();
      }
      toast('会话已删除', 'ok');
    } catch (err) {
      toast('删除失败：' + err.message, 'err');
    }
  }

  // ============================================================
  // 发送消息（SSE 流式）
  // ============================================================
  async function send(rawText) {
    const text = String(rawText == null ? '' : rawText).trim();
    if (!text || state.isSending) return;
    if (!state.convId) {
      try { await newConv(); } catch (err) { toast('创建会话失败：' + err.message, 'err'); return; }
    }
    state.isSending = true;
    $('sendBtn').disabled = true;
    $('q').value = '';
    addBubble('user', esc(text).replace(/\n/g, '<br>'));
    showTyping('正在思考并调度工具…');

    let bubble = null;
    let fullText = '';
    let hasError = false;

    try {
      const res = await fetch(`/api/conversations/${encodeURIComponent(state.convId)}/chat/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: text }),
      });
      if (!res.ok) {
        let detail = `请求失败（HTTP ${res.status}）`;
        try { const data = await res.json(); detail = data.error || data.detail || detail; } catch (err) { /* ignore */ }
        throw new Error(detail);
      }
      if (!res.body) throw new Error('当前浏览器不支持流式响应');

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const chunks = buffer.split('\n\n');
        buffer = chunks.pop() || '';
        for (const chunk of chunks) {
          const eventName = (chunk.match(/^event: (.+)$/m) || [])[1];
          const dataLine = (chunk.match(/^data: (.+)$/m) || [])[1];
          if (!eventName || !dataLine) continue;
          let payload;
          try { payload = JSON.parse(dataLine); } catch (err) { continue; }

          if (eventName === 'log') {
            addLog(payload);
            if (payload.tool === 'plan_route' && payload.result && Array.isArray(payload.result.waypoints) && payload.result.waypoints.length) {
              renderRouteCard(payload);
              showRoute(payload.result, { saved: false });
            }
            if (payload.tool === 'save_route' && payload.result) handleSaveLog(payload.result);
          } else if (eventName === 'delta') {
            if (!bubble) {
              removeTyping();
              bubble = addBubble('assistant', '');
            }
            fullText += payload;
            bubble.innerHTML = md(fullText);
            scrollMsgs();
          } else if (eventName === 'done') {
            hasError = !!payload.error;
          }
        }
      }
      removeTyping();
      if (!bubble) bubble = addBubble('assistant', md(fullText || '（无回复）'));
      if (fullText) bubble.innerHTML = md(fullText);
      if (hasError) bubble.classList.add('error');
    } catch (err) {
      removeTyping();
      bubble = addBubble('assistant', md(`### ⚠️ 请求失败\n${err.message || String(err)}\n\n请检查服务是否正在运行，或稍后重试。`), 'error');
    }

    removeTyping();
    state.isSending = false;
    $('sendBtn').disabled = false;
    try { await loadConversations(); } catch (err) { /* 标题刷新失败不影响对话 */ }
    if ($('q')) $('q').focus();
  }

  // ============================================================
  // 模型设置弹窗
  // ============================================================
  function showTestResult(el, ok, message) {
    el.className = 'test-result show ' + (ok ? 'ok' : 'err');
    el.textContent = message;
  }

  function clearTestResult(el) {
    el.className = 'test-result';
    el.textContent = '';
  }

  function buildProviderOptions(providers) {
    const select = $('providerSelect');
    const current = select.value;
    select.innerHTML = '';
    for (const [key, preset] of Object.entries(providers || {})) {
      const opt = document.createElement('option');
      opt.value = key;
      opt.textContent = preset.label || key;
      select.appendChild(opt);
    }
    if (current) select.value = current;
  }

  function updateProviderHint() {
    const provider = $('providerSelect').value;
    const preset = (state.settings && state.settings.providers && state.settings.providers[provider]) || {};
    $('providerHint').textContent = preset.hint || '';
  }

  function fillSettingsForm(data) {
    state.settings = data;
    buildProviderOptions(data.providers);
    const llm = data.llm || {};
    const platform = data.platform || {};
    $('providerSelect').value = llm.provider || 'deepseek';
    updateProviderHint();
    $('llmBase').value = llm.base_url || '';
    $('llmModel').value = llm.model || '';
    $('llmKey').value = '';
    $('llmKey').placeholder = llm.has_api_key
      ? `已保存 ${llm.api_key_hint || '••••'}，留空不修改`
      : (llm.provider === 'ollama' ? 'Ollama 本地模型可留空' : 'sk-...');
    $('llmKeyHint').textContent = llm.has_api_key ? `已保存 ${llm.api_key_hint || '••••'}` : '未设置';
    $('llmTemp').value = Number(llm.temperature == null ? 0.2 : llm.temperature);
    $('tempVal').textContent = Number($('llmTemp').value).toFixed(2);

    $('platformBase').value = platform.base_url || '';
    $('platformUser').value = platform.username || '';
    $('platformPass').value = '';
    $('platformPass').placeholder = platform.has_password ? '已保存，留空不修改' : '留空则不修改';
    $('platformPassHint').textContent = platform.has_password ? '已保存密码' : '未设置';
    $('platformToken').value = '';
    $('platformToken').placeholder = platform.has_token ? '已保存 Token，留空不修改' : '已拿到 JWT 时可跳过账号密码登录';
    $('platformTokenHint').textContent = platform.has_token ? `已保存 ${platform.token_hint || '••••'}` : '可选';

    const status = data.status || {};
    const llmMode = status.mode === 'llm';
    $('settingsStatus').innerHTML = `当前模式：<b>${llmMode ? '大模型 · ' + esc(status.model || llm.model) : '演示模式（未配置或未启用 Key）'}</b>`
      + `<span>·</span>低空平台：<b>${platform.configured ? '已配置 ' + esc(platform.base_url) : '未配置（示例数据）'}</b>`;
  }

  async function openSettings() {
    const modal = $('settingsModal');
    modal.classList.add('open');
    document.body.style.overflow = 'hidden';
    clearTestResult($('llmTestResult'));
    clearTestResult($('platformTestResult'));
    $('settingsStatus').textContent = '正在读取当前配置…';
    try {
      const data = await api('/api/settings');
      fillSettingsForm(data);
    } catch (err) {
      $('settingsStatus').textContent = '读取配置失败：' + err.message;
    }
    $('providerSelect').focus();
  }

  function closeSettings() {
    $('settingsModal').classList.remove('open');
    document.body.style.overflow = '';
  }

  function settingsDraft() {
    return {
      provider: $('providerSelect').value,
      base_url: $('llmBase').value.trim(),
      model: $('llmModel').value.trim(),
      temperature: Number($('llmTemp').value),
      api_key: $('llmKey').value.trim(),
    };
  }

  function platformDraft() {
    return {
      base_url: $('platformBase').value.trim(),
      username: $('platformUser').value.trim(),
      password: $('platformPass').value.trim(),
      token: $('platformToken').value.trim(),
    };
  }

  async function saveSettings() {
    state.adminPassword = ($('adminPassword') ? $('adminPassword').value.trim() : '');
    const btn = $('saveSettingsBtn');
    const llmDraft = settingsDraft();
    const platformDraftValue = platformDraft();
    const payload = {
      llm: {
        provider: llmDraft.provider,
        base_url: llmDraft.base_url,
        model: llmDraft.model,
        temperature: llmDraft.temperature,
      },
      platform: {
        base_url: platformDraftValue.base_url,
        username: platformDraftValue.username,
      },
    };
    if (llmDraft.api_key) payload.llm.api_key = llmDraft.api_key;
    if (platformDraftValue.password) payload.platform.password = platformDraftValue.password;
    if (platformDraftValue.token) payload.platform.token = platformDraftValue.token;

    btn.disabled = true;
    const oldText = btn.textContent;
    btn.textContent = '保存中…';
    try {
      const res = await api('/api/settings', { method: 'POST', body: JSON.stringify(payload) });
      if (res.health) applyHealth(res.health);
      const fresh = await api('/api/settings');
      fillSettingsForm(fresh);
      toast(res.message || '设置已保存', 'ok');
      closeSettings();
    } catch (err) {
      toast('保存失败：' + err.message, 'err');
    } finally {
      btn.disabled = false;
      btn.textContent = oldText;
    }
  }

  async function useDemoMode() {
    state.adminPassword = ($('adminPassword') ? $('adminPassword').value.trim() : '');
    const btn = $('demoModeBtn');
    btn.disabled = true;
    try {
      const res = await api('/api/settings', { method: 'POST', body: JSON.stringify({ llm: { clear_api_key: true } }) });
      if (res.health) applyHealth(res.health);
      const fresh = await api('/api/settings');
      fillSettingsForm(fresh);
      toast(res.health && res.health.mode === 'demo'
        ? '已清空 Key，切换到演示模式'
        : '已清空 Key；当前仍由本地模型服务提供能力', 'ok');
    } catch (err) {
      toast('切换失败：' + err.message, 'err');
    } finally {
      btn.disabled = false;
    }
  }

  async function testLlmConnection() {
    state.adminPassword = ($('adminPassword') ? $('adminPassword').value.trim() : '');
    const btn = $('testLlmBtn');
    const box = $('llmTestResult');
    btn.disabled = true;
    const oldText = btn.textContent;
    btn.textContent = '测试中…';
    clearTestResult(box);
    try {
      const res = await api('/api/settings/test', { method: 'POST', body: JSON.stringify(settingsDraft()) });
      showTestResult(box, !!res.ok, (res.ok ? '✅ ' : '❌ ') + (res.message || '') + (res.latency_ms != null ? `（${res.latency_ms}ms）` : ''));
      toast(res.ok ? '模型连接成功' : '模型连接失败', res.ok ? 'ok' : 'err');
    } catch (err) {
      showTestResult(box, false, '❌ ' + err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = oldText;
    }
  }

  async function testPlatformConnection() {
    state.adminPassword = ($('adminPassword') ? $('adminPassword').value.trim() : '');
    const btn = $('testPlatformBtn');
    const box = $('platformTestResult');
    btn.disabled = true;
    const oldText = btn.textContent;
    btn.textContent = '测试中…';
    clearTestResult(box);
    try {
      const res = await api('/api/settings/test-platform', { method: 'POST', body: JSON.stringify(platformDraft()) });
      showTestResult(box, !!res.ok, (res.ok ? '✅ ' : '❌ ') + (res.message || '') + (res.latency_ms != null ? `（${res.latency_ms}ms）` : ''));
      toast(res.ok ? '平台连接成功' : '平台连接失败', res.ok ? 'ok' : 'err');
    } catch (err) {
      showTestResult(box, false, '❌ ' + err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = oldText;
    }
  }

  async function testCurrentConnection() {
    const btn = $('testCurrentBtn');
    const box = $('connectTestResult');
    btn.disabled = true;
    const oldText = btn.textContent;
    btn.textContent = '测试中…';
    box.className = 'test-result';
    try {
      const res = await api('/api/settings/test', { method: 'POST', body: '{}' });
      box.className = 'test-result show ' + (res.ok ? 'ok' : 'err');
      box.textContent = (res.ok ? '✅ ' : '❌ ') + (res.message || '')
        + (res.latency_ms != null ? `（${res.latency_ms}ms）` : '');
      toast(res.ok ? '当前模型连接正常' : '当前模型未就绪', res.ok ? 'ok' : 'err');
    } catch (err) {
      box.className = 'test-result show err';
      box.textContent = '❌ ' + err.message;
    } finally {
      btn.disabled = false;
      btn.textContent = oldText;
    }
  }

  // ============================================================
  // 状态与语音
  // ============================================================
  function applyHealth(health) {
    state.health = health;
    if (health.settings) state.settings = health.settings;
    const llmMode = health.mode === 'llm';
    const modeBadge = $('modeBadge');
    modeBadge.textContent = llmMode ? `大模型 · ${health.model}` : '演示模式 · 未配置模型';
    modeBadge.className = 'badge' + (llmMode ? '' : ' demo');
    const platformBadge = $('platformBadge');
    platformBadge.textContent = health.platform_connected ? '低空平台已配置' : '示例数据模式';
    platformBadge.className = 'badge' + (health.platform_connected ? ' ok' : '');
    $('modelInfo').textContent = llmMode ? (health.model || '--') : '演示规则引擎';
    updateMicTitle();
  }

  async function loadHealth() {
    try {
      const health = await api('/api/health');
      applyHealth(health);
    } catch (err) {
      $('modeBadge').textContent = '服务连接失败';
      $('modeBadge').className = 'badge bad';
      $('modelInfo').textContent = '--';
    }
  }

  function browserSpeechSupported() {
    return !!(window.SpeechRecognition || window.webkitSpeechRecognition);
  }

  function updateMicTitle() {
    const mic = $('micBtn');
    if (!mic) return;
    if (state.health && state.health.whisper_ready) mic.title = '语音输入（Whisper 微调模型）';
    else if (browserSpeechSupported()) mic.title = '语音输入（浏览器语音识别）';
    else mic.title = '未配置语音输入';
  }

  function setRecording(on) {
    state.isRecording = on;
    const mic = $('micBtn');
    mic.classList.toggle('rec', on);
    mic.textContent = on ? '⏹' : '🎤';
  }

  async function startWhisperRecorder() {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const recorder = new MediaRecorder(stream);
      state.chunks = [];
      state.recorder = recorder;
      recorder.ondataavailable = (event) => { if (event.data && event.data.size) state.chunks.push(event.data); };
      recorder.onstop = async () => {
        stream.getTracks().forEach((track) => track.stop());
        state.recorder = null;
        setRecording(false);
        const blob = new Blob(state.chunks, { type: recorder.mimeType || 'audio/webm' });
        if (!blob.size) { toast('没有录到声音，请再试一次', 'err'); return; }
        const form = new FormData();
        form.append('file', blob, 'voice.webm');
        try {
          const result = await api('/api/transcribe', { method: 'POST', body: form });
          if (result.text) {
            $('q').value = result.text;
            toast('语音识别完成', 'ok');
            send(result.text);
          } else {
            toast('语音识别失败：' + (result.error || '未识别到内容'), 'err');
          }
        } catch (err) {
          toast('语音上传失败：' + err.message, 'err');
        }
      };
      recorder.start();
      setRecording(true);
    } catch (err) {
      setRecording(false);
      toast('无法访问麦克风：' + err.message + '（浏览器需 HTTPS 或 localhost）', 'err');
    }
  }

  function startBrowserSpeech() {
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    const recognition = new Recognition();
    recognition.lang = 'zh-CN';
    recognition.interimResults = false;
    recognition.maxAlternatives = 1;
    state.recognition = recognition;
    setRecording(true);
    recognition.onresult = (event) => {
      const text = Array.from(event.results).map((item) => item[0].transcript).join('');
      if (text) {
        $('q').value = text;
        send(text);
      }
    };
    recognition.onerror = (event) => {
      if (event.error !== 'aborted' && event.error !== 'no-speech') {
        toast('语音识别失败：' + event.error, 'err');
      }
    };
    recognition.onend = () => {
      state.recognition = null;
      setRecording(false);
    };
    try {
      recognition.start();
    } catch (err) {
      state.recognition = null;
      setRecording(false);
      toast('无法启动语音识别：' + err.message, 'err');
    }
  }

  function toggleMic() {
    if (state.recorder) {
      state.recorder.stop();
      return;
    }
    if (state.recognition) {
      state.recognition.stop();
      return;
    }
    if (state.health && state.health.whisper_ready) {
      startWhisperRecorder();
    } else if (browserSpeechSupported()) {
      startBrowserSpeech();
    } else {
      toast('未配置语音输入：可在服务端设置 WHISPER_MODEL_PATH 后重启，或使用支持语音识别的 Chrome / Edge 浏览器。', 'err');
    }
  }

  // ============================================================
  // 滚动、主题、事件绑定
  // ============================================================
  function scrollTo(id) {
    const el = $(id);
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    $('themeBtn').textContent = theme === 'dark' ? '☀️' : '🌙';
    try { localStorage.setItem('skyroute-theme', theme); } catch (err) { /* ignore */ }
  }

  function bindEvents() {
    $('themeBtn').addEventListener('click', () => {
      applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark');
    });

    $('heroStart').addEventListener('click', () => { scrollTo('app'); setTimeout(() => $('q').focus(), 500); });
    $('heroStartTop').addEventListener('click', () => { scrollTo('app'); setTimeout(() => $('q').focus(), 500); });
    $('heroLearn').addEventListener('click', () => scrollTo('features'));
    $('heroEnter').addEventListener('click', () => scrollTo('app'));
    $('heroEnter').addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); scrollTo('app'); }
    });
    $('heroShapes').addEventListener('click', (event) => {
      const btn = event.target.closest('button[data-shape]');
      if (btn) loadHero(btn.dataset.shape);
    });

    $('newConv').addEventListener('click', () => { newConv().catch((err) => toast('新建会话失败：' + err.message, 'err')); });
    $('sendBtn').addEventListener('click', () => send($('q').value));
    $('q').addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && !event.isComposing) {
        event.preventDefault();
        send($('q').value);
      }
    });
    $('micBtn').addEventListener('click', toggleMic);
    $('examples').addEventListener('click', (event) => {
      const btn = event.target.closest('button');
      if (btn) send(btn.textContent);
    });

    document.querySelectorAll('.card').forEach((card) => {
      card.addEventListener('click', () => {
        if (card.dataset.settings) {
          openSettings();
          return;
        }
        const text = card.dataset.example;
        if (!text) return;
        scrollTo('app');
        send(text);
      });
    });

    $('saveRouteBtn').addEventListener('click', saveCurrentRoute);
    $('downloadBtn').addEventListener('click', downloadCurrentRoute);

    $('openSettingsTop').addEventListener('click', openSettings);
    $('openSettingsApp').addEventListener('click', openSettings);
    $('openSettingsConnect').addEventListener('click', openSettings);
    $('settingsClose').addEventListener('click', closeSettings);
    $('cancelSettingsBtn').addEventListener('click', closeSettings);
    $('saveSettingsBtn').addEventListener('click', saveSettings);
    $('demoModeBtn').addEventListener('click', useDemoMode);
    $('testLlmBtn').addEventListener('click', testLlmConnection);
    $('testPlatformBtn').addEventListener('click', testPlatformConnection);
    $('testCurrentBtn').addEventListener('click', testCurrentConnection);
    $('settingsModal').addEventListener('click', (event) => {
      if (event.target === $('settingsModal')) closeSettings();
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && $('settingsModal').classList.contains('open')) closeSettings();
    });

    $('providerSelect').addEventListener('change', () => {
      const provider = $('providerSelect').value;
      const preset = (state.settings && state.settings.providers && state.settings.providers[provider]) || {};
      updateProviderHint();
      if (preset.base_url) $('llmBase').value = preset.base_url;
      if (preset.model) $('llmModel').value = preset.model;
      const hint = $('llmKeyHint').textContent || '';
      $('llmKey').placeholder = preset.needs_key === false
        ? 'Ollama 本地模型可留空'
        : (hint.includes('已保存') ? `${hint}，留空不修改` : 'sk-...');
    });
    $('llmTemp').addEventListener('input', () => {
      $('tempVal').textContent = Number($('llmTemp').value).toFixed(2);
    });
  }

  async function init() {
    let savedTheme = 'light';
    try { savedTheme = localStorage.getItem('skyroute-theme') || 'light'; } catch (err) { /* ignore */ }
    applyTheme(savedTheme);
    bindEvents();

    const io = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add('show');
          io.unobserve(entry.target);
        }
      });
    }, { threshold: 0.08 });
    document.querySelectorAll('.reveal').forEach((el) => io.observe(el));
    $('year').textContent = new Date().getFullYear();

    loadHealth();
    loadHero('circle');

    try {
      const items = await loadConversations();
      if (items.length) await openConv(items[0].id);
      else await newConv();
    } catch (err) {
      addBubble('assistant', md(`### ⚠️ 无法连接后端\n${err.message}\n\n请确认已运行 \`python app.py\`，然后刷新页面。`), 'error');
    }
  }

  init();
})();
