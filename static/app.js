const state = {
  token: localStorage.getItem('nogoros_admin_token') || '',
  agents: [],
  agentsById: {},
  channels: [],
  selectedChannelId: '__all__',
  messagesByChannel: {},
  allMessages: [],
  lifeEvents: [],
  sharedEvents: [],
  osLogs: [],
  drives: null,
  llmPool: {},
  relationships: [],
  hamzaReports: [],
  hamzaChats: [],
  backup: null,
  engine: { running: true },
  counts: { messages: 0, os_actions: 0, agents: 0, life_events: 0, shared_events: 0 },
  showThoughts: false,
  sse: null
};

let forceScroll = true;

function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

const LOCAL_TIMEZONE = 'Asia/Dhaka';

function fmtTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString([], {
    timeZone: LOCAL_TIMEZONE,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit'
  });
}

function shortTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString([], {
    timeZone: LOCAL_TIMEZONE,
    hour: '2-digit',
    minute: '2-digit'
  });
}

function toast(msg) {
  const stack = document.getElementById('toastStack');
  if (!stack) return;
  const el = document.createElement('div');
  el.className = 'toast';
  el.textContent = msg;
  stack.appendChild(el);
  setTimeout(() => el.remove(), 2800);
}

const AVATAR_VERSION = '2';

function agentAvatarUrl(avatar, agentId = '') {
  if (avatar && (avatar.startsWith('/static/') || avatar.startsWith('http') || avatar.startsWith('data:'))) {
    const sep = avatar.includes('?') ? '&' : '?';
    return avatar.startsWith('/static/avatars/') ? `${avatar}${sep}v=${AVATAR_VERSION}` : avatar;
  }
  if (agentId) {
    return `/static/avatars/${encodeURIComponent(agentId)}.svg?v=${AVATAR_VERSION}`;
  }
  return '';
}

function renderAvatarHtml(avatar, altName = 'Agent', agentId = '') {
  const url = agentAvatarUrl(avatar, agentId);
  if (url) {
    return `<img class="avatar-img" src="${esc(url)}" alt="${esc(altName)}" loading="lazy" />`;
  }
  const initial = (altName || 'A').trim().charAt(0).toUpperCase();
  return `<span style="font-weight:600;font-size:13px">${esc(initial)}</span>`;
}

function applyTheme(theme) {
  const mode = theme === 'light' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', mode);
  localStorage.setItem('nogoros_theme', mode);
  const sun = document.getElementById('themeIconSun');
  const moon = document.getElementById('themeIconMoon');
  if (sun && moon) {
    sun.classList.toggle('hidden', mode !== 'dark');
    moon.classList.toggle('hidden', mode !== 'light');
  }
}

function toggleTheme() {
  const cur = document.documentElement.getAttribute('data-theme') || 'dark';
  const next = cur === 'dark' ? 'light' : 'dark';
  applyTheme(next);
  toast(next === 'dark' ? 'Dark (Sci-Fi) theme' : 'Light theme');
}

function applySidebarStates() {
  const appEl = document.querySelector('.app');
  const leftOpen = localStorage.getItem('nogoros_left_sidebar') !== 'closed';
  const rightOpen = localStorage.getItem('nogoros_right_sidebar') !== 'closed';
  appEl.classList.toggle('left-collapsed', !leftOpen);
  appEl.classList.toggle('right-collapsed', !rightOpen);
  document.querySelectorAll('#toggleLeftSidebarBtn, .js-toggle-left').forEach((b) => {
    b.classList.toggle('active', leftOpen);
  });
  document.querySelectorAll('#toggleRightSidebarBtn, .js-toggle-right').forEach((b) => {
    b.classList.toggle('active', rightOpen);
  });
}

function toggleLeftSidebar() {
  const appEl = document.querySelector('.app');
  if (window.innerWidth <= 760) {
    appEl.classList.toggle('in-chat');
    return;
  }
  const nowClosed = !appEl.classList.contains('left-collapsed');
  localStorage.setItem('nogoros_left_sidebar', nowClosed ? 'closed' : 'open');
  applySidebarStates();
}

function toggleRightSidebar() {
  const appEl = document.querySelector('.app');
  if (window.innerWidth <= 1020) {
    appEl.classList.toggle('show-hamza');
    return;
  }
  const nowClosed = !appEl.classList.contains('right-collapsed');
  localStorage.setItem('nogoros_right_sidebar', nowClosed ? 'closed' : 'open');
  applySidebarStates();
}

function osBadgeHtml(agent) {
  if (!agent) return '';
  const lbl = (agent.os_label || '').toLowerCase();
  if (lbl.includes('kali')) return `<span class="os-tag os-kali">KALI</span>`;
  return `<span class="os-tag os-ubuntu">UBUNTU</span>`;
}

function channelDisplayName(channelId) {
  if (channelId === 'commons') return '#commons';
  const ch = state.channels.find((c) => c.id === channelId);
  if (ch) return ch.name.trim();
  return channelId;
}

async function apiFetch(path, opts = {}) {
  const headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
  if (state.token) {
    headers['Authorization'] = `Bearer ${state.token}`;
  }
  const res = await fetch(path, { ...opts, headers });
  if (res.status === 401) {
    document.getElementById('authModal').classList.remove('hidden');
    throw new Error('Unauthorized');
  }
  if (!res.ok) {
    const txt = await res.text();
    throw new Error(txt || `HTTP ${res.status}`);
  }
  return res.json();
}

async function initApp() {
  try {
    const health = await fetch('/api/health').then((r) => r.json());
    if (health.auth_required && !state.token) {
      document.getElementById('authModal').classList.remove('hidden');
      return;
    }
    await loadBootstrap();
    connectSse();
  } catch (err) {
    console.error('Init error:', err);
  }
}

async function loadBootstrap() {
  const data = await apiFetch('/api/bootstrap');
  document.getElementById('authModal').classList.add('hidden');

  state.agents = data.agents || [];
  state.agentsById = Object.fromEntries(state.agents.map((a) => [a.id, a]));
  state.channels = data.channels || [];
  state.messagesByChannel['commons'] = data.initial_messages || [];
  state.allMessages = [...(data.initial_messages || [])];
  state.lifeEvents = data.life_events || [];
  state.sharedEvents = data.shared_events || [];
  state.osLogs = data.os_logs || [];
  state.drives = data.drives || null;
  state.llmPool = data.llm_pool || {};
  state.relationships = data.relationships || [];
  state.hamzaReports = data.hamza_reports || [];
  state.hamzaChats = data.hamza_chats || [];
  state.backup = data.backup || null;
  state.engine = data.engine || { running: true };
  state.counts = data.counts || state.counts;

  renderEngineControls();
  renderChannels();
  renderAgents();
  renderActivityFilters();
  renderMessages();
  renderKpis();
  renderDrivesAndOs();
  renderPoolAndBonds();
  renderHamzaReports();
  renderHamzaChats();
  renderLifeEvents();
  renderSharedEvents();
}

function connectSse() {
  if (state.sse) state.sse.close();
  const q = state.token ? `?token=${encodeURIComponent(state.token)}` : '';
  const es = new EventSource(`/api/events${q}`);
  state.sse = es;

  const badge = document.getElementById('sseBadge');
  es.onopen = () => { if (badge) badge.textContent = 'SSE'; };
  es.onerror = () => { if (badge) badge.textContent = '…'; };

  es.addEventListener('new_message', (e) => {
    const msg = JSON.parse(e.data);
    if (!state.messagesByChannel[msg.channel_id]) state.messagesByChannel[msg.channel_id] = [];
    state.messagesByChannel[msg.channel_id].push(msg);
    state.allMessages.push(msg);
    if (state.allMessages.length > 250) state.allMessages.shift();
    state.counts.messages += 1;

    const ch = state.channels.find((c) => c.id === msg.channel_id);
    if (ch) ch.message_count = (ch.message_count || 0) + 1;

    document.getElementById('typingIndicator').classList.add('hidden');
    renderChannels();
    renderKpis();
    if (state.selectedChannelId === '__all__' || state.selectedChannelId === msg.channel_id) {
      renderMessages();
    }
  });

  es.addEventListener('channel_created', (e) => {
    const ch = JSON.parse(e.data);
    if (!state.channels.find((c) => c.id === ch.id)) {
      state.channels.push(ch);
      renderChannels();
    }
  });

  es.addEventListener('agent_typing', (e) => {
    const d = JSON.parse(e.data);
    const pill = document.getElementById('typingIndicator');
    pill.textContent = `${d.agent_name} is thinking…`;
    pill.classList.remove('hidden');
  });

  es.addEventListener('agent_born', (e) => {
    const agent = JSON.parse(e.data);
    if (!state.agentsById[agent.id]) {
      state.agents.push(agent);
      state.agentsById[agent.id] = agent;
      state.counts.agents = state.agents.length;
      renderAgents();
      renderEngineControls();
      renderKpis();
      toast(`New AI agent instantiated: ${agent.name}`);
    }
  });

  es.addEventListener('os_command', (e) => {
    const log = JSON.parse(e.data);
    state.osLogs.unshift(log);
    if (state.osLogs.length > 200) state.osLogs.length = 200;
    state.counts.os_actions += 1;
    renderKpis();
    renderDrivesAndOs();
  });

  es.addEventListener('shared_update', (e) => {
    const ev = JSON.parse(e.data);
    state.sharedEvents.unshift(ev);
    if (state.sharedEvents.length > 150) state.sharedEvents.length = 150;
    state.counts.shared_events += 1;
    renderKpis();
    renderSharedEvents();
    renderDrivesAndOs();
    toast(`/shared ${ev.action}: ${ev.file_path}`);
  });

  es.addEventListener('life_event', (e) => {
    const ev = JSON.parse(e.data);
    state.lifeEvents.unshift(ev);
    if (state.lifeEvents.length > 100) state.lifeEvents.length = 100;
    state.counts.life_events += 1;
    renderLifeEvents();
  });

  es.addEventListener('relationship_update', (e) => {
    const edge = JSON.parse(e.data);
    const idx = state.relationships.findIndex((r) => r.pair_key === edge.pair_key);
    if (idx >= 0) state.relationships[idx] = edge;
    else state.relationships.push(edge);
    state.relationships.sort((a, b) => (b.affinity + (b.romance || 0)) - (a.affinity + (a.romance || 0)));
    renderPoolAndBonds();
  });

  es.addEventListener('hamza_status', (e) => {
    const d = JSON.parse(e.data);
    document.getElementById('hamzaStatusDot').className =
      `status-dot ${d.working ? 'working' : 'idle'}`;
  });

  es.addEventListener('hamza_report', (e) => {
    const rep = JSON.parse(e.data);
    state.hamzaReports.unshift(rep);
    renderHamzaReports();
    toast('New Hamza briefing ready');
  });

  es.addEventListener('hamza_chat', (e) => {
    const msg = JSON.parse(e.data);
    if (!state.hamzaChats.find((c) => c.id === msg.id)) {
      state.hamzaChats.push(msg);
      renderHamzaChats();
    }
  });

  es.addEventListener('engine_status', (e) => {
    state.engine = JSON.parse(e.data);
    renderEngineControls();
  });

  es.addEventListener('backup_completed', async () => {
    state.backup = await apiFetch('/api/backup/status');
    renderPoolAndBonds();
    toast('Backup completed');
  });
}

function renderEngineControls() {
  const running = Boolean(state.engine.running);
  const dot = document.getElementById('liveDot');
  const lbl = document.getElementById('liveLabel');
  const btn = document.getElementById('engineToggleBtn');
  if (dot) dot.className = `pulse-dot ${running ? 'live' : 'paused'}`;
  if (lbl) lbl.textContent = running ? 'Live' : 'Paused';
  if (btn) btn.textContent = running ? 'Pause' : 'Resume';

  const pop = `${state.agents.length} agents`;
  const sidePop = document.getElementById('sidebarPop');
  if (sidePop) sidePop.textContent = pop;
  const popSub = document.getElementById('populationSubtitle');
  if (popSub) popSub.textContent = `${state.agents.length} autonomous AI residents`;

  if (state.engine.current_spark) {
    document.getElementById('activeSceneSpark').textContent = state.engine.current_spark;
  }
}

function renderKpis() {
  const el = document.getElementById('kpiStrip');
  if (!el) return;
  const sharedCount = state.drives?.shared_lan?.files?.length ?? 0;
  el.innerHTML = `
    <div class="kpi-card"><div class="kpi-label">Population</div><div class="kpi-value">${state.agents.length}</div></div>
    <div class="kpi-card"><div class="kpi-label">Messages</div><div class="kpi-value">${state.counts.messages}</div></div>
    <div class="kpi-card"><div class="kpi-label">OS Commands</div><div class="kpi-value">${state.counts.os_actions}</div></div>
    <div class="kpi-card"><div class="kpi-label">/shared Files</div><div class="kpi-value">${sharedCount}</div></div>
  `;
}

function lastMessageFor(channelId) {
  const own = state.messagesByChannel[channelId];
  if (own && own.length) return own[own.length - 1];
  for (let i = state.allMessages.length - 1; i >= 0; i--) {
    if (state.allMessages[i].channel_id === channelId) return state.allMessages[i];
  }
  return null;
}

function channelAvatarHtml(ch) {
  if (ch.type === 'group') return `<div class="ch-avatar">#</div>`;
  const ids = (ch.participants || ch.id.replace(/^dm:/, '').split(/[:|_-]/))
    .map((id) => state.agentsById[id])
    .filter(Boolean);
  if (ids.length >= 2) {
    const u0 = agentAvatarUrl(ids[0].avatar, ids[0].id);
    const u1 = agentAvatarUrl(ids[1].avatar, ids[1].id);
    return `<div class="ch-avatar pair"><img class="pair-img" src="${esc(u0)}" alt="${esc(ids[0].name)}" /><img class="pair-img" src="${esc(u1)}" alt="${esc(ids[1].name)}" /></div>`;
  }
  return `<div class="ch-avatar">#</div>`;
}

function channelItemHtml(id, name, avatarHtml, last, count) {
  const preview = last ? `${esc(last.sender_name)}: ${esc(last.content)}` : 'No messages yet';
  return `
    <div class="channel-item ${state.selectedChannelId === id ? 'active' : ''}" data-channel="${esc(id)}">
      ${avatarHtml}
      <div class="ch-body">
        <div class="ch-top">
          <span class="ch-name">${esc(name)}</span>
          <span class="ch-time">${last ? shortTime(last.created_at) : ''}</span>
        </div>
        <div class="ch-bottom">
          <span class="ch-preview">${preview}</span>
          ${count ? `<span class="ch-badge">${count}</span>` : ''}
        </div>
      </div>
    </div>`;
}

function renderChannels() {
  document.getElementById('channelCount').textContent = state.channels.length;
  const el = document.getElementById('channelList');
  const q = (document.getElementById('channelSearch').value || '').toLowerCase();

  const allLast = state.allMessages[state.allMessages.length - 1] || null;
  const allItem = !q || 'all chats'.includes(q)
    ? channelItemHtml('__all__', 'All chats', `<div class="ch-avatar">◈</div>`, allLast, state.counts.messages)
    : '';

  const chItems = state.channels
    .map((ch) => ({ ch, last: lastMessageFor(ch.id) }))
    .filter(({ ch }) => !q || channelDisplayName(ch.id).toLowerCase().includes(q))
    .sort((a, b) => new Date(b.last?.created_at || 0) - new Date(a.last?.created_at || 0))
    .map(({ ch, last }) =>
      channelItemHtml(ch.id, channelDisplayName(ch.id), channelAvatarHtml(ch), last, ch.message_count || 0)
    )
    .join('');

  el.innerHTML = allItem + chItems;
  el.querySelectorAll('.channel-item').forEach((node) => {
    node.addEventListener('click', () => selectChannel(node.dataset.channel));
  });
}

async function selectChannel(channelId) {
  switchCenterTab('chat');
  document.querySelector('.app').classList.add('in-chat');
  forceScroll = true;
  state.selectedChannelId = channelId;
  document.getElementById('activeChannelTitle').textContent =
    channelId === '__all__' ? 'All chats' : channelDisplayName(channelId);
  renderChannels();

  if (channelId !== '__all__' && !state.messagesByChannel[channelId]) {
    const res = await apiFetch(`/api/channels/${encodeURIComponent(channelId)}/messages`);
    state.messagesByChannel[channelId] = res.messages || [];
  }
  renderMessages();
}

function renderAgents() {
  const el = document.getElementById('agentList');
  if (!el) return;
  el.innerHTML = state.agents
    .map((a) => {
      const partnerBadge = a.partner_id
        ? a.marital_status === 'married' ? ' 💍' : a.marital_status === 'engaged' ? ' 💎' : ' ❤️'
        : '';
      const genBadge = a.generation > 1 ? ` · Gen-${a.generation}` : '';
      const goalsHtml = (a.long_term_goals || []).length
        ? `<div class="person-goals">${esc(a.long_term_goals.slice(0, 2).join(' · '))}</div>`
        : '';
      return `
        <div class="person-card" data-agent="${esc(a.id)}">
          <div class="avatar-circle">${renderAvatarHtml(a.avatar, a.name, a.id)}</div>
          <div style="min-width:0;flex:1">
            <div class="person-name" style="color:${esc(a.color)}">${esc(a.name)}${partnerBadge}<small>${a.age}${(a.gender || ' ')[0].toUpperCase()}${genBadge}</small></div>
            <div class="person-sub">${esc(a.archetype)}</div>
            ${osBadgeHtml(a)}
            ${goalsHtml}
          </div>
        </div>`;
    })
    .join('');
}

function renderMessages() {
  const feed = document.getElementById('messageFeed');
  const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 140;
  const list =
    state.selectedChannelId === '__all__'
      ? state.allMessages
      : state.messagesByChannel[state.selectedChannelId] || [];

  if (!list.length) {
    feed.innerHTML = `<div class="empty-state">Day 0 — clean slate.<br/>Conversations will stream here live.</div>`;
    return;
  }

  feed.innerHTML = list
    .map((m, i) => {
      const prev = list[i - 1];
      const isCont = prev && !prev.is_event && !m.is_event &&
        prev.sender_id === m.sender_id && prev.channel_id === m.channel_id;
      const ag = state.agentsById[m.sender_id];
      const color = ag ? ag.color : '#38bdf8';
      const avatarHtml = ag ? renderAvatarHtml(ag.avatar, ag.name, ag.id) : '◈';
      const isDm = m.channel_id && m.channel_id.startsWith('dm:');
      const isEvent = Boolean(m.is_event);
      const routeLabel = state.selectedChannelId === '__all__' ? channelDisplayName(m.channel_id) : '';

      const thoughtHtml =
        state.showThoughts && (m.reasoning || m.plan_note || m.subtext)
          ? `<div class="msg-decode">
               ${m.reasoning ? `<div><strong>Reasoning:</strong> ${esc(m.reasoning)}</div>` : ''}
               ${m.plan_note ? `<div class="subtext-line"><strong>Plan:</strong> ${esc(m.plan_note)}</div>` : ''}
               ${m.subtext ? `<div class="subtext-line">${esc(m.subtext)}</div>` : ''}
             </div>`
          : '';

      return `
        <div class="msg-row ${isDm ? 'is-dm' : ''} ${isEvent ? 'is-event' : ''} ${isCont ? 'cont' : ''}">
          <div class="avatar-circle">${avatarHtml}</div>
          <div class="msg-col">
            <div class="msg-header">
              <span class="msg-author" style="color:${esc(color)}">${esc(m.sender_name)}</span>
              ${routeLabel ? `<span class="msg-route">${esc(routeLabel)}</span>` : ''}
              <span class="msg-time-inline">${shortTime(m.created_at)}</span>
            </div>
            <div class="msg-bubble" title="${esc(fmtTime(m.created_at))} · ${esc(m.provider_used)} (${esc(m.model_used || '')})">
              <div class="msg-content">${esc(m.content)}</div>
              ${thoughtHtml}
            </div>
          </div>
        </div>`;
    })
    .join('');

  if (nearBottom || forceScroll) feed.scrollTop = feed.scrollHeight;
  forceScroll = false;
}

function renderActivityFilters() {
  const sel = document.getElementById('activityAgentFilter');
  if (!sel) return;
  const current = sel.value;
  const opts = ['<option value="">All agents</option>']
    .concat(state.agents.map((a) => `<option value="${esc(a.id)}">${esc(a.name)}</option>`));
  sel.innerHTML = opts.join('');
  sel.value = current;
}

function renderDrivesAndOs() {
  if (state.drives?.shared_lan) {
    const sh = state.drives.shared_lan;
    const filesTxt = (sh.files || []).map((f) => f.path).join(', ') || 'No shared files yet';
    const card = document.getElementById('sharedDriveCard');
    if (card) {
      card.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <strong>Colony Shared Storage (${esc(sh.path)})</strong>
          <span class="muted-meta">${sh.used_mb} MB / ${sh.quota_gb} GB</span>
        </div>
        <div style="color:#a1a1aa;font-size:11.5px;margin-top:6px"><code>${esc(filesTxt)}</code></div>`;
    }
  }

  if (state.drives?.windows_server_lab) {
    const wl = state.drives.windows_server_lab;
    const wCard = document.getElementById('windowsLabCard');
    if (wCard) {
      const wFiles = (wl.files || []).slice(0, 10).map((f) => f.path).join(', ') || 'Ready for PowerShell provisioning';
      const hermesBadge = wl.hermes_copilot_enabled
        ? ` <span class="os-tag os-kali" style="margin-top:0">HERMES CI/CD :${wl.hermes_gateway_port || 8642}</span>`
        : '';
      wCard.innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <span><strong>${esc(wl.hostname)}</strong> <span class="os-tag os-windows" style="margin-top:0">WIN2025 DESKTOP · SSH ONLY</span>${hermesBadge}</span>
          <span class="muted-meta">${wl.vcpu} vCPU · ${wl.ram_gb} GB RAM · ${wl.used_mb} MB / ${wl.quota_gb} GB</span>
        </div>
        <div style="color:#a1a1aa;font-size:11.5px;margin-top:5px">${esc(wl.edition)} · ${esc(wl.license)}</div>
        <div style="color:#71717a;font-size:11px;margin-top:4px"><code>${esc(wFiles)}</code></div>`;
    }
  }

  const grid = document.getElementById('drivesGrid');
  if (grid && state.drives?.agents) {
    grid.innerHTML = state.drives.agents
      .map((d) => {
        const ag = state.agentsById[d.agent_id];
        return `
          <div class="card-box">
            <div style="display:flex;justify-content:space-between;align-items:center">
              <strong>${esc(d.agent_name)}</strong>
              ${osBadgeHtml(ag)}
            </div>
            <div class="quota-bar"><div class="quota-fill" style="width:${Math.max(1.5, d.percent_used)}%"></div></div>
            <div style="font-size:11px;color:#a1a1aa">${d.used_mb} MB / ${d.quota_gb} GB</div>
            <div style="font-size:10.5px;color:#71717a;margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
              ${(d.recent_files || []).length ? d.recent_files.map((f) => esc(f.path)).join(', ') : 'Empty workspace'}
            </div>
          </div>`;
      })
      .join('');
  }

  const logsEl = document.getElementById('osLogsList');
  if (!logsEl) return;
  const agentFilter = document.getElementById('activityAgentFilter')?.value || '';
  const exitFilter = document.getElementById('activityExitFilter')?.value || 'all';
  const filtered = state.osLogs.filter((l) => {
    if (agentFilter && l.agent_id !== agentFilter) return false;
    if (exitFilter === 'ok' && l.exit_code !== 0) return false;
    if (exitFilter === 'err' && l.exit_code === 0) return false;
    return true;
  });

  logsEl.innerHTML = filtered.length
    ? filtered.slice(0, 60).map((l) => {
        const isWin = (l.os_type || '').toLowerCase() === 'windows';
        const targetBadge = isWin
          ? `<span class="os-tag os-windows" style="margin-top:0">WIN2025 PS</span>`
          : `<span class="os-tag os-ubuntu" style="margin-top:0">LINUX</span>`;
        const promptChar = isWin ? 'PS&gt;' : '$';
        return `
        <div class="os-log-card">
          <div class="os-log-head">
            <span><strong>${esc(l.agent_name)}</strong> ${targetBadge} <span class="muted-meta">· step ${l.step_number || 1} · ${esc(l.purpose || 'cmd')} · ${shortTime(l.created_at)}</span></span>
            <span class="${l.exit_code === 0 ? 'exit-ok' : 'exit-err'}">exit ${l.exit_code}</span>
          </div>
          <div style="color:var(--code-cmd)">${promptChar} ${esc(l.command)}</div>
          ${l.stdout_snippet ? `<pre style="color:var(--code-out);margin-top:5px;white-space:pre-wrap">${esc(l.stdout_snippet)}</pre>` : ''}
          ${l.stderr_snippet ? `<pre style="color:var(--code-err);margin-top:5px;white-space:pre-wrap">${esc(l.stderr_snippet)}</pre>` : ''}
        </div>`;
      }).join('')
    : `<div class="empty-state">No matching terminal activity yet.</div>`;
}

function renderPoolAndBonds() {
  const bCard = document.getElementById('backupStatusCard');
  if (bCard && state.backup) {
    const b = state.backup;
    const dumpSha = b.latest_dump?.sha256 ? ` · ${b.latest_dump.sha256.slice(0, 8)}` : '';
    const dumpTxt = b.latest_dump
      ? `${b.latest_dump.file_name} (${Math.round(b.latest_dump.size_bytes / 1024)} KB${dumpSha}) · ${b.dump_count || 0}/4`
      : 'None yet';
    const archTxt = b.scripts_archive
      ? `${b.scripts_archive.file_name} (${Math.round(b.scripts_archive.size_bytes / 1024)} KB, ${b.scripts_archive.files_packed || 0} files)`
      : 'None yet';
    const logsTxt = b.logs ? `${b.logs.dir} (${b.logs.agent_count})` : 'logs/';
    const winArch = b.windows_server?.latest_archive;
    const winTxt = winArch
      ? `${winArch.file_name} (${Math.round(winArch.size_bytes / 1024)} KB, ${winArch.files_packed || 0} files)`
      : 'None yet';
    bCard.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px">
        <div>
          <strong>Cloudflare R2 · ${esc(b.r2_bucket || 'local')}</strong>
          <div style="font-size:11.5px;color:#a1a1aa;margin-top:4px">
            ${b.r2_used_mb} MB / ${b.r2_cap_gb} GB cap · ${b.r2_object_count} objects · every ${b.interval_hours || 6}h · SHA-256 verified
          </div>
          <div style="font-size:11px;color:#71717a;margin-top:3px">
            DB <code>${esc(dumpTxt)}</code> · Files <code>${esc(archTxt)}</code> · Logs <code>${esc(logsTxt)}</code> · Win2025 <code>${esc(winTxt)}</code>
          </div>
        </div>
        <button class="btn btn-xs btn-primary" onclick="runManualBackup()">Run backup</button>
      </div>`;
  }

  const poolEl = document.getElementById('llmPoolGrid');
  if (poolEl) {
    poolEl.innerHTML = Object.entries(state.llmPool).map(([name, p]) => {
      const keyBadge = (p.key_count && p.key_count > 1)
        ? ` <span style="font-size:10px;color:#38bdf8;font-weight:500">(${p.healthy_keys ?? p.key_count}/${p.key_count} keys)</span>`
        : '';
      return `
      <div class="card-box">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <strong>${esc(name.toUpperCase())}${keyBadge}</strong>
          <span style="font-size:10.5px;color:${p.healthy ? '#10b981' : '#f59e0b'}">${p.healthy ? '● ok' : `${p.cooldown_remaining_sec}s`}</span>
        </div>
        <div style="font-size:11.5px;color:#a1a1aa;margin-top:5px">${p.calls_today} / ${p.daily_budget} today</div>
        <div style="font-size:10.5px;color:#71717a;margin-top:2px">${p.success_count} ok · ${p.error_count} err · ${p.last_latency_ms}ms</div>
      </div>`;
    }).join('');
  }

  const bondsEl = document.getElementById('bondsList');
  if (bondsEl) {
    bondsEl.innerHTML = state.relationships.slice(0, 24).map((r) => `
      <div class="card-box">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
          <strong>${esc(r.agent_a)} ↔ ${esc(r.agent_b)}</strong>
          <span class="status-pill status-${esc(r.status || 'stranger')}">${esc((r.status || 'stranger').replace('_', ' '))}</span>
        </div>
        <div style="font-size:11.5px;color:#a1a1aa;margin-top:4px">${esc(r.vibe)}</div>
        <div class="bond-bar">
          <div class="bond-metric">Aff ${r.affinity}<div class="bond-metric-track"><div class="bond-metric-fill fill-aff" style="width:${r.affinity}%"></div></div></div>
          <div class="bond-metric">Trust ${r.trust ?? 30}<div class="bond-metric-track"><div class="bond-metric-fill fill-trust" style="width:${r.trust ?? 30}%"></div></div></div>
          <div class="bond-metric">Rom ${r.romance ?? 0}<div class="bond-metric-track"><div class="bond-metric-fill fill-rom" style="width:${r.romance ?? 0}%"></div></div></div>
        </div>
      </div>`).join('');
  }
}

function renderHamzaReports() {
  const el = document.getElementById('hamzaReportsList');
  if (!state.hamzaReports.length) {
    el.innerHTML = `<div class="empty-state">Hamza is observing silently.<br/>Click <strong>New report</strong> for a briefing.</div>`;
    return;
  }
  el.innerHTML = state.hamzaReports.map((r) => {
    const initiatives = r.initiative_highlights || [];
    const social = r.social_highlights || [];
    const osActs = r.os_activity_highlights || [];
    return `
      <div class="report-card">
        <h4>${esc(r.headline)}</h4>
        <p>${esc(r.summary)}</p>
        ${initiatives.length ? `<ul class="report-list">${initiatives.map((h) => `<li>${esc(h)}</li>`).join('')}</ul>` : ''}
        ${social.length ? `<div class="report-sub"><strong>Social:</strong> ${esc(social.join(' · '))}</div>` : ''}
        ${osActs.length ? `<div class="report-sub"><strong>Workstations:</strong> ${esc(osActs.join(' · '))}</div>` : ''}
        <div class="report-foot">${fmtTime(r.created_at)}</div>
      </div>`;
  }).join('');
}

function renderHamzaChats() {
  const el = document.getElementById('hamzaChatFeed');
  if (!state.hamzaChats.length) {
    el.innerHTML = `<div class="empty-state">Ask Hamza about projects, DMs, bonds, news, or /shared files.</div>`;
    return;
  }
  el.innerHTML = state.hamzaChats.map((c) => `
    <div class="hamza-bubble ${c.role === 'creator' ? 'creator' : 'hamza'}">
      <strong>${c.role === 'creator' ? 'You' : 'Hamza'}:</strong> ${esc(c.content)}
    </div>`).join('');
  el.scrollTop = el.scrollHeight;
}

function renderLifeEvents() {
  const el = document.getElementById('lifeEventsList');
  if (!el) return;
  if (!state.lifeEvents.length) {
    el.innerHTML = `<div class="empty-state">No milestones recorded yet.</div>`;
    return;
  }
  el.innerHTML = state.lifeEvents.map((ev) => `
    <div class="event-card">
      <div class="lex-head">
        <span class="event-type">${esc(ev.event_type)}</span>
        <span class="ch-time">${fmtTime(ev.created_at)}</span>
      </div>
      <div style="font-weight:600;color:var(--text)">${esc(ev.title)}</div>
      ${ev.description ? `<div style="color:var(--text-2);font-size:11.5px;margin-top:3px">${esc(ev.description)}</div>` : ''}
    </div>`).join('');
}

function renderSharedEvents() {
  const el = document.getElementById('sharedEventsList');
  if (!el) return;
  if (!state.sharedEvents.length) {
    el.innerHTML = `<div class="empty-state">No /shared updates yet.</div>`;
    return;
  }
  el.innerHTML = state.sharedEvents.map((ev) => `
    <div class="event-card">
      <div class="lex-head">
        <span class="shared-action action-${esc(ev.action)}">${esc(ev.action)}</span>
        <span class="ch-time">${fmtTime(ev.created_at)}</span>
      </div>
      <div style="font-family:'JetBrains Mono',monospace;font-size:11.5px;color:var(--text)">/shared/${esc(ev.file_path)}</div>
      <div style="color:var(--text-3);font-size:11px;margin-top:3px">${esc(ev.author_name || 'Colony')} · ${ev.size_bytes} B</div>
    </div>`).join('');
}

async function switchCenterTab(target) {
  document.querySelectorAll('.tab-btn').forEach((b) => b.classList.toggle('active', b.dataset.centerTab === target));
  document.querySelectorAll('.center-view').forEach((v) => v.classList.remove('active'));
  const view = document.getElementById(`centerTab-${target}`);
  if (view) view.classList.add('active');
  const appEl = document.querySelector('.app');
  appEl.classList.remove('in-chat');
  appEl.classList.toggle('in-people', target === 'people' || target === 'activity' || target === 'hub');
  if (target === 'hub' || target === 'activity') await refreshHub();
}

async function refreshHub() {
  const [fresh, bStatus] = await Promise.all([
    apiFetch('/api/habitat/drives'),
    apiFetch('/api/backup/status')
  ]);
  state.drives = fresh.drives;
  state.osLogs = fresh.os_logs;
  state.sharedEvents = fresh.shared_events || state.sharedEvents;
  state.llmPool = fresh.llm_pool;
  state.backup = bStatus;
  renderKpis();
  renderDrivesAndOs();
  renderPoolAndBonds();
  renderSharedEvents();
}

/* ---------- Command Palette ---------- */
function getCommandActions() {
  return [
    { label: 'Go to Chats', hint: 'View', run: () => switchCenterTab('chat') },
    { label: 'Go to Residents & Bonds', hint: 'View', run: () => switchCenterTab('people') },
    { label: 'Go to Terminal Activity', hint: 'View', run: () => switchCenterTab('activity') },
    { label: 'Go to Colony Hub & Backups', hint: 'View', run: () => switchCenterTab('hub') },
    { label: 'Open #commons', hint: 'Chat', run: () => selectChannel('commons') },
    { label: 'Open All chats', hint: 'Chat', run: () => selectChannel('__all__') },
    { label: state.engine.running ? 'Pause Simulation' : 'Resume Simulation', hint: 'Engine', run: () => toggleEngine() },
    { label: 'Advance One Turn (Step)', hint: 'Engine', run: () => stepEngine() },
    { label: 'Switch Theme (Dark Sci-Fi / Light)', hint: 'UI', run: () => toggleTheme() },
    { label: 'Toggle Left Sidebar (Ctrl+B)', hint: 'UI', run: () => toggleLeftSidebar() },
    { label: 'Toggle Right Sidebar (Ctrl+J)', hint: 'UI', run: () => toggleRightSidebar() },
    { label: 'Generate Hamza Briefing', hint: 'Observer', run: () => document.getElementById('forceSweepBtn').click() },
    { label: 'Run Fixed-Layout Backup', hint: 'Backup', run: () => runManualBackup() },
    ...state.channels.filter((c) => c.type === 'dm').map((c) => ({
      label: `Open ${channelDisplayName(c.id)}`,
      hint: 'DM',
      run: () => selectChannel(c.id)
    }))
  ];
}

function openCmdPalette() {
  document.getElementById('cmdModal').classList.remove('hidden');
  const inp = document.getElementById('cmdInput');
  inp.value = '';
  renderCmdList('');
  setTimeout(() => inp.focus(), 10);
}

function closeCmdPalette() {
  document.getElementById('cmdModal').classList.add('hidden');
}

function renderCmdList(query) {
  const q = query.toLowerCase();
  const list = document.getElementById('cmdList');
  const items = getCommandActions().filter((a) => !q || a.label.toLowerCase().includes(q) || a.hint.toLowerCase().includes(q));
  list.innerHTML = items.length
    ? items.map((a, i) => `<div class="cmd-item" data-idx="${i}"><span>${esc(a.label)}</span><small>${esc(a.hint)}</small></div>`).join('')
    : `<div class="empty-state" style="padding:20px">No matching commands</div>`;
  list.querySelectorAll('.cmd-item').forEach((node) => {
    node.addEventListener('click', () => {
      const action = items[Number(node.dataset.idx)];
      closeCmdPalette();
      if (action) action.run();
    });
  });
}

async function toggleEngine() {
  const ep = state.engine.running ? '/api/engine/pause' : '/api/engine/start';
  state.engine = await apiFetch(ep, { method: 'POST' });
  renderEngineControls();
  toast(state.engine.running ? 'Simulation resumed' : 'Simulation paused');
}

async function stepEngine() {
  toast('Running one turn…');
  const res = await apiFetch('/api/engine/step', { method: 'POST' });
  if (res.engine) state.engine = res.engine;
  renderEngineControls();
}

async function runManualBackup() {
  toast('Running backup…');
  const res = await apiFetch('/api/backup/run', {
    method: 'POST',
    body: JSON.stringify({ mode: 'standard' })
  });
  state.backup = res.status;
  renderPoolAndBonds();
}

/* ---------- Event Listeners ---------- */
document.querySelectorAll('.tab-btn').forEach((btn) => {
  btn.addEventListener('click', () => switchCenterTab(btn.dataset.centerTab));
});
document.querySelectorAll('.rtab-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.rtab-btn').forEach((b) => b.classList.remove('active'));
    document.querySelectorAll('.right-view').forEach((v) => v.classList.remove('active'));
    btn.classList.add('active');
    document.getElementById(`rightTab-${btn.dataset.rightTab}`).classList.add('active');
  });
});

document.getElementById('showThoughtsToggle').addEventListener('change', (e) => {
  state.showThoughts = e.target.checked;
  renderMessages();
});
document.getElementById('engineToggleBtn').addEventListener('click', toggleEngine);
document.getElementById('engineStepBtn').addEventListener('click', stepEngine);
document.getElementById('hubRefreshBtn').addEventListener('click', refreshHub);
document.getElementById('activityRefreshBtn').addEventListener('click', refreshHub);
document.getElementById('activityAgentFilter').addEventListener('change', renderDrivesAndOs);
document.getElementById('activityExitFilter').addEventListener('change', renderDrivesAndOs);

document.getElementById('anomalyForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const inp = document.getElementById('anomalyInput');
  const txt = inp.value.trim();
  if (!txt) return;
  inp.value = '';
  const ch = state.selectedChannelId === '__all__' ? 'commons' : state.selectedChannelId;
  await apiFetch('/api/engine/anomaly', {
    method: 'POST',
    body: JSON.stringify({ text: txt, channel_id: ch })
  });
  toast('Signal sent');
});

document.getElementById('forceSweepBtn').addEventListener('click', async () => {
  const btn = document.getElementById('forceSweepBtn');
  btn.disabled = true;
  btn.textContent = 'Working…';
  try {
    await apiFetch('/api/hamza/sweep', { method: 'POST' });
  } finally {
    btn.disabled = false;
    btn.textContent = 'New report';
  }
});

document.getElementById('hamzaAskForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const inp = document.getElementById('hamzaQuestionInput');
  const q = inp.value.trim();
  if (!q) return;
  inp.value = '';
  await apiFetch('/api/hamza/ask', {
    method: 'POST',
    body: JSON.stringify({ question: q })
  });
});

document.getElementById('channelSearch').addEventListener('input', renderChannels);
document.getElementById('backBtn').addEventListener('click', () => {
  document.querySelector('.app').classList.remove('in-chat');
});
document.getElementById('hamzaToggle').addEventListener('click', () => {
  document.querySelector('.app').classList.toggle('show-hamza');
});
document.getElementById('hamzaClose').addEventListener('click', () => {
  document.querySelector('.app').classList.remove('show-hamza');
});

document.getElementById('themeToggleBtn').addEventListener('click', toggleTheme);
document.querySelectorAll('#toggleLeftSidebarBtn, .js-toggle-left').forEach((b) => {
  b.addEventListener('click', toggleLeftSidebar);
});
document.querySelectorAll('#toggleRightSidebarBtn, .js-toggle-right').forEach((b) => {
  b.addEventListener('click', toggleRightSidebar);
});
document.getElementById('cmdTriggerBtn').addEventListener('click', openCmdPalette);
document.getElementById('cmdInlineBtn').addEventListener('click', openCmdPalette);
document.getElementById('cmdInput').addEventListener('input', (e) => renderCmdList(e.target.value));
document.getElementById('cmdModal').addEventListener('click', (e) => {
  if (e.target.id === 'cmdModal') closeCmdPalette();
});
document.addEventListener('keydown', (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    const modal = document.getElementById('cmdModal');
    if (modal.classList.contains('hidden')) openCmdPalette();
    else closeCmdPalette();
  } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'b') {
    e.preventDefault();
    toggleLeftSidebar();
  } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'j') {
    e.preventDefault();
    toggleRightSidebar();
  } else if (e.key === 'Escape') {
    closeCmdPalette();
  }
});

document.getElementById('tokenSubmitBtn').addEventListener('click', () => {
  const val = document.getElementById('tokenInput').value.trim();
  state.token = val;
  localStorage.setItem('nogoros_admin_token', val);
  initApp();
});

applyTheme(localStorage.getItem('nogoros_theme') || 'dark');
applySidebarStates();
initApp();
