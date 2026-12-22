const state = {
  token: localStorage.getItem('babel_admin_token') || '',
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

function fmtTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function shortTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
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

  if (!state.engine.running) {
    apiFetch('/api/engine/start', { method: 'POST' }).then((e) => (state.engine = e)).catch(() => {});
  }

  renderEngineControls();
  renderChannels();
  renderAgents();
  renderMessages();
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

  es.addEventListener('new_message', (e) => {
    const msg = JSON.parse(e.data);
    if (!state.messagesByChannel[msg.channel_id]) {
      state.messagesByChannel[msg.channel_id] = [];
    }
    state.messagesByChannel[msg.channel_id].push(msg);
    state.allMessages.push(msg);
    if (state.allMessages.length > 250) state.allMessages.shift();
    state.counts.messages += 1;

    const ch = state.channels.find((c) => c.id === msg.channel_id);
    if (ch) ch.message_count = (ch.message_count || 0) + 1;

    document.getElementById('typingIndicator').classList.add('hidden');
    renderChannels();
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
      renderAgents();
    }
  });

  es.addEventListener('os_command', (e) => {
    const log = JSON.parse(e.data);
    state.osLogs.unshift(log);
    state.counts.os_actions += 1;
    renderDrivesAndOs();
  });

  es.addEventListener('shared_update', (e) => {
    const ev = JSON.parse(e.data);
    state.sharedEvents.unshift(ev);
    state.counts.shared_events += 1;
    renderSharedEvents();
    renderDrivesAndOs();
  });

  es.addEventListener('life_event', (e) => {
    const ev = JSON.parse(e.data);
    state.lifeEvents.unshift(ev);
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
  });
}

function renderEngineControls() {
  if (state.engine.current_spark) {
    document.getElementById('activeSceneSpark').textContent = state.engine.current_spark;
  }
  const popEl = document.getElementById('populationSubtitle');
  if (popEl) {
    popEl.textContent = `${state.agents.length} autonomous AI residents`;
  }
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
  if (ch.type === 'group') return `<div class="ch-avatar">👥</div>`;
  const ids = (ch.participants || ch.id.replace(/^dm:/, '').split(/[:|_-]/))
    .map((id) => state.agentsById[id])
    .filter(Boolean);
  if (ids.length >= 2) {
    return `<div class="ch-avatar pair"><span>${esc(ids[0].avatar)}</span><span>${esc(ids[1].avatar)}</span></div>`;
  }
  return `<div class="ch-avatar">💬</div>`;
}

function channelItemHtml(id, name, avatarHtml, last, count) {
  const preview = last
    ? `${esc(last.sender_name)}: ${esc(last.content)}`
    : 'No messages yet';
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
    ? channelItemHtml('__all__', 'All chats', `<div class="ch-avatar">🏠</div>`, allLast, state.counts.messages)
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
  const popEl = document.getElementById('populationSubtitle');
  if (popEl) popEl.textContent = `${state.agents.length} autonomous AI residents`;

  el.innerHTML = state.agents
    .map((a) => {
      const partnerBadge = a.partner_id
        ? a.marital_status === 'married' ? ' 💍' : a.marital_status === 'engaged' ? ' 💎' : ' ❤️'
        : '';
      const genBadge = a.generation > 1 ? ` · Gen-${a.generation}` : '';
      const goalsHtml = (a.long_term_goals || []).length
        ? `<div class="person-goals">Goals: ${esc(a.long_term_goals.slice(0, 2).join(' • '))}</div>`
        : '';
      return `
        <div class="person-card" data-agent="${esc(a.id)}">
          <div class="avatar-circle">${esc(a.avatar)}</div>
          <div style="min-width:0">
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
  const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 120;
  const list =
    state.selectedChannelId === '__all__'
      ? state.allMessages
      : state.messagesByChannel[state.selectedChannelId] || [];

  if (!list.length) {
    feed.innerHTML = `
      <div class="empty-state">
        Day 0 — a clean slate.<br/>
        Conversations will begin shortly.
      </div>`;
    return;
  }

  feed.innerHTML = list
    .map((m, i) => {
      const prev = list[i - 1];
      const isCont = prev && !prev.is_event && !m.is_event &&
        prev.sender_id === m.sender_id && prev.channel_id === m.channel_id;
      const ag = state.agentsById[m.sender_id];
      const color = ag ? ag.color : '#22d3ee';
      const avatar = ag ? ag.avatar : '📡';
      const isDm = m.channel_id && m.channel_id.startsWith('dm:');
      const isEvent = Boolean(m.is_event);
      const routeLabel = state.selectedChannelId === '__all__'
        ? `in ${channelDisplayName(m.channel_id)}`
        : '';

      const thoughtHtml =
        state.showThoughts && (m.reasoning || m.plan_note || m.subtext)
          ? `<div class="msg-decode">
               ${m.reasoning ? `<div><strong>Thought:</strong> ${esc(m.reasoning)}</div>` : ''}
               ${m.plan_note ? `<div class="subtext-line"><strong>Plan:</strong> ${esc(m.plan_note)}</div>` : ''}
               ${m.subtext ? `<div class="subtext-line">${esc(m.subtext)}</div>` : ''}
             </div>`
          : '';

      return `
        <div class="msg-row ${isDm ? 'is-dm' : ''} ${isEvent ? 'is-event' : ''} ${isCont ? 'cont' : ''}">
          <div class="avatar-circle">${avatar}</div>
          <div class="msg-col">
            <div class="msg-header">
              <span class="msg-author" style="color:${esc(color)}">${esc(m.sender_name)}</span>
              ${routeLabel ? `<span class="msg-route">${esc(routeLabel)}</span>` : ''}
            </div>
            <div class="msg-bubble" title="${esc(fmtTime(m.created_at))} · ${esc(m.provider_used)} (${esc(m.model_used || '')})">
              <span class="msg-content">${esc(m.content)}</span><span class="msg-time">${shortTime(m.created_at)}</span>
              ${thoughtHtml}
            </div>
          </div>
        </div>`;
    })
    .join('');

  if (nearBottom || forceScroll) feed.scrollTop = feed.scrollHeight;
  forceScroll = false;
}

function renderDrivesAndOs() {
  const logsEl = document.getElementById('osLogsList');
  if (!logsEl) return;

  if (state.drives?.shared_lan) {
    const sh = state.drives.shared_lan;
    const filesTxt = (sh.files || []).map((f) => f.path).join(', ') || 'No shared files yet';
    document.getElementById('sharedDriveCard').innerHTML = `
      <strong>🔗 Colony Shared Storage Hub (${esc(sh.path)})</strong> —
      <span>${sh.used_mb} MB / ${sh.quota_gb} GB Quota</span>
      <div style="color:#94a3b8;font-size:11.5px;margin-top:4px">Files: <code>${esc(filesTxt)}</code></div>`;
  }

  if (state.drives?.agents) {
    document.getElementById('drivesGrid').innerHTML = state.drives.agents
      .map((d) => {
        const ag = state.agentsById[d.agent_id];
        return `
          <div class="card-box">
            <div style="display:flex;justify-content:space-between;align-items:center">
              <strong>${esc(d.agent_name)}</strong>
              ${osBadgeHtml(ag)}
            </div>
            <div class="quota-bar"><div class="quota-fill" style="width:${Math.max(2, d.percent_used)}%"></div></div>
            <div style="font-size:11px;color:#94a3b8">${d.used_mb} MB / ${d.quota_gb} GB used</div>
            <div style="font-size:10.5px;color:#64748b;margin-top:4px">
              ${(d.recent_files || []).length ? d.recent_files.map((f) => `<code>${esc(f.path)}</code>`).join(', ') : 'Workspace empty'}
            </div>
          </div>`;
      })
      .join('');
  }

  logsEl.innerHTML = state.osLogs.length
    ? state.osLogs
        .slice(0, 25)
        .map(
          (l) => `
          <div class="os-log-card">
            <div style="color:#38bdf8;margin-bottom:4px">
              [LINUX · step ${l.step_number || 1}] <strong>${esc(l.agent_name)}</strong> — ${esc(l.purpose || 'command')} (exit=${l.exit_code})
            </div>
            <div style="color:#fbbf24">$ ${esc(l.command)}</div>
            ${l.stdout_snippet ? `<pre style="color:#cbd5e1;margin-top:5px;white-space:pre-wrap">${esc(l.stdout_snippet)}</pre>` : ''}
            ${l.stderr_snippet ? `<pre style="color:#f43f5e;margin-top:5px;white-space:pre-wrap">${esc(l.stderr_snippet)}</pre>` : ''}
          </div>`
        )
        .join('')
    : `<div class="empty-state">No terminal commands executed yet.</div>`;
}

function renderPoolAndBonds() {
  const bCard = document.getElementById('backupStatusCard');
  if (bCard && state.backup) {
    const b = state.backup;
    const dumpTxt = b.latest_dump
      ? `${b.latest_dump.file_name} (${Math.round(b.latest_dump.size_bytes / 1024)} KB) · ${b.dump_count || 0}/4 kept`
      : 'None yet';
    const archTxt = b.scripts_archive
      ? `${b.scripts_archive.file_name} (${Math.round(b.scripts_archive.size_bytes / 1024)} KB, ${b.scripts_archive.files_packed} files)`
      : 'None yet';
    const logsTxt = b.logs ? `${b.logs.dir} (${b.logs.agent_count} agents)` : 'logs/ (none yet)';
    bCard.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
        <div>
          <strong>☁️ Fixed-Layout Backup · Cloudflare R2 (${esc(b.r2_bucket || 'local')})</strong>
          <div style="font-size:11.5px;color:#cbd5e1;margin-top:4px">
            R2 Used: <strong>${b.r2_used_mb} MB</strong> / ${b.r2_cap_gb} GB cap (${b.r2_object_count} objects) · Every ${b.interval_hours || 6}h
          </div>
          <div style="font-size:11px;color:#94a3b8;margin-top:2px">
            DB: <code>${esc(dumpTxt)}</code> · Files: <code>${esc(archTxt)}</code> · Logs: <code>${esc(logsTxt)}</code>
          </div>
        </div>
        <div style="display:flex;gap:6px">
          <button class="btn btn-sm btn-primary" onclick="runManualBackup()">💾 Run Backup</button>
        </div>
      </div>`;
  }

  const poolEl = document.getElementById('llmPoolGrid');
  if (poolEl) {
    poolEl.innerHTML = Object.entries(state.llmPool)
      .map(
        ([name, p]) => `
        <div class="card-box">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <strong>${esc(name.toUpperCase())}</strong>
            <span style="font-size:10.5px;color:${p.healthy ? '#10b981' : '#f59e0b'}">${p.healthy ? '● ONLINE' : `⏳ ${p.cooldown_remaining_sec}s`}</span>
          </div>
          <div style="font-size:11.5px;color:#94a3b8;margin-top:5px">
            Calls today: <strong>${p.calls_today}</strong> / ${p.daily_budget}
          </div>
          <div style="font-size:10.5px;color:#64748b;margin-top:2px">
            OK: ${p.success_count} · Failovers: ${p.error_count} · ${p.last_latency_ms}ms
          </div>
        </div>`
      )
      .join('');
  }

  const bondsEl = document.getElementById('bondsList');
  if (bondsEl) {
    bondsEl.innerHTML = state.relationships
      .slice(0, 24)
      .map(
        (r) => `
        <div class="card-box">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <strong>${esc(r.agent_a)} ↔ ${esc(r.agent_b)}</strong>
            <span class="status-pill status-${esc(r.status || 'stranger')}">${esc(r.status || 'stranger')}</span>
          </div>
          <div style="font-size:11.5px;color:#cbd5e1;margin-top:4px">${esc(r.vibe)}</div>
          <div style="font-size:10.5px;color:#64748b;margin-top:4px">
            Affinity ${r.affinity} · Trust ${r.trust ?? 30} · Romance ${r.romance ?? 0} · DMs ${r.dm_count}
          </div>
        </div>`
      )
      .join('');
  }
}

function renderHamzaReports() {
  const el = document.getElementById('hamzaReportsList');
  if (!state.hamzaReports.length) {
    el.innerHTML = `<div class="empty-state">Hamza is silently observing the colony.<br/>Click <strong>New report</strong> for a briefing.</div>`;
    return;
  }
  el.innerHTML = state.hamzaReports
    .map((r) => {
      const initiatives = r.initiative_highlights || [];
      const social = r.social_highlights || [];
      const osActs = r.os_activity_highlights || [];
      return `
        <div class="report-card">
          <h4>🦅 ${esc(r.headline)}</h4>
          <p>${esc(r.summary)}</p>
          ${initiatives.length ? `<ul class="report-list">${initiatives.map((h) => `<li>${esc(h)}</li>`).join('')}</ul>` : ''}
          ${social.length ? `<div class="report-sub"><strong>Social / Family:</strong> ${esc(social.join(' · '))}</div>` : ''}
          ${osActs.length ? `<div class="report-sub"><strong>Workstations:</strong> ${esc(osActs.join(' · '))}</div>` : ''}
          <div class="report-foot">${fmtTime(r.created_at)}</div>
        </div>`;
    })
    .join('');
}

function renderHamzaChats() {
  const el = document.getElementById('hamzaChatFeed');
  if (!state.hamzaChats.length) {
    el.innerHTML = `<div class="empty-state">Hamza Ali Mazari is ready.<br/>Ask anything about projects, private DMs, relationships, news discussions, or /shared files.</div>`;
    return;
  }
  el.innerHTML = state.hamzaChats
    .map(
      (c) => `
      <div class="hamza-bubble ${c.role === 'creator' ? 'creator' : 'hamza'}">
        <strong>${c.role === 'creator' ? 'You' : '🦅 Hamza'}:</strong>\n${esc(c.content)}
      </div>`
    )
    .join('');
  el.scrollTop = el.scrollHeight;
}

function renderLifeEvents() {
  const el = document.getElementById('lifeEventsList');
  if (!el) return;
  if (!state.lifeEvents.length) {
    el.innerHTML = `<div class="empty-state">No major life milestones yet.</div>`;
    return;
  }
  el.innerHTML = state.lifeEvents
    .map(
      (ev) => `
      <div class="event-card">
        <div class="lex-head">
          <span class="event-type">${esc(ev.event_type)}</span>
          <span class="ch-time">${fmtTime(ev.created_at)}</span>
        </div>
        <div style="font-weight:600;color:#e2e8f0">${esc(ev.title)}</div>
        ${ev.description ? `<div style="color:#94a3b8;font-size:12px;margin-top:3px">${esc(ev.description)}</div>` : ''}
      </div>`
    )
    .join('');
}

function renderSharedEvents() {
  const el = document.getElementById('sharedEventsList');
  if (!el) return;
  if (!state.sharedEvents.length) {
    el.innerHTML = `<div class="empty-state">No /shared file updates yet.</div>`;
    return;
  }
  el.innerHTML = state.sharedEvents
    .map(
      (ev) => `
      <div class="event-card">
        <div class="lex-head">
          <span class="shared-action action-${esc(ev.action)}">${esc(ev.action)}</span>
          <span class="ch-time">${fmtTime(ev.created_at)}</span>
        </div>
        <div style="font-family:'JetBrains Mono',monospace;font-size:12px;color:#e2e8f0">/shared/${esc(ev.file_path)}</div>
        <div style="color:#94a3b8;font-size:11.5px;margin-top:3px">By <b>${esc(ev.author_name || 'Colony')}</b> · ${ev.size_bytes} B</div>
      </div>`
    )
    .join('');
}

// Event Listeners
document.querySelectorAll('.tab-btn').forEach((btn) => {
  btn.addEventListener('click', async () => {
    document.querySelectorAll('.tab-btn').forEach((b) => b.classList.remove('active'));
    document.querySelectorAll('.center-view').forEach((v) => v.classList.remove('active'));
    btn.classList.add('active');
    const target = btn.dataset.centerTab;
    const appEl = document.querySelector('.app');
    appEl.classList.remove('in-chat');
    appEl.classList.toggle('in-people', target === 'people' || target === 'hub');
    document.getElementById(`centerTab-${target}`).classList.add('active');
    if (target === 'hub') {
      const [fresh, bStatus] = await Promise.all([
        apiFetch('/api/habitat/drives'),
        apiFetch('/api/backup/status')
      ]);
      state.drives = fresh.drives;
      state.osLogs = fresh.os_logs;
      state.sharedEvents = fresh.shared_events || state.sharedEvents;
      state.llmPool = fresh.llm_pool;
      state.backup = bStatus;
      renderDrivesAndOs();
      renderPoolAndBonds();
      renderSharedEvents();
    }
  });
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

document.getElementById('tokenSubmitBtn').addEventListener('click', () => {
  const val = document.getElementById('tokenInput').value.trim();
  state.token = val;
  localStorage.setItem('babel_admin_token', val);
  initApp();
});

async function runManualBackup() {
  const res = await apiFetch('/api/backup/run', {
    method: 'POST',
    body: JSON.stringify({ mode: 'standard' })
  });
  state.backup = res.status;
  renderPoolAndBonds();
}

initApp();
