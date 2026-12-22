const state = {
  token: localStorage.getItem('babel_admin_token') || '',
  agents: [],
  agentsById: {},
  channels: [],
  selectedChannelId: '__all__',
  messagesByChannel: {},
  allMessages: [],
  lexicon: [],
  osLogs: [],
  drives: null,
  llmPool: {},
  relationships: [],
  hamzaReports: [],
  hamzaChats: [],
  backup: null,
  engine: { running: true },
  counts: { messages: 0, lexicon: 0, os_actions: 0 },
  showGloss: true,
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

function osBadgeHtml(agent) {
  if (!agent) return '';
  const lbl = (agent.os_label || '').toLowerCase();
  if (lbl.includes('kali')) return `<span class="os-tag os-kali">KALI</span>`;
  return `<span class="os-tag os-ubuntu">UBUNTU</span>`;
}

function channelDisplayName(channelId) {
  if (channelId === 'commons') return '#commons';
  const ch = state.channels.find((c) => c.id === channelId);
  if (ch) return ch.name.replace('(সবাই)', '(Public)').trim();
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
  state.lexicon = data.lexicon || [];
  state.osLogs = data.os_logs || [];
  state.drives = data.drives || null;
  state.llmPool = data.llm_pool || {};
  state.relationships = data.relationships || [];
  state.hamzaReports = data.hamza_reports || [];
  state.hamzaChats = data.hamza_chats || [];
  state.backup = data.backup || null;
  state.engine = data.engine || { running: true };
  state.counts = data.counts || { messages: 0, lexicon: 0, os_actions: 0 };

  // Always keep the world running 24/7
  if (!state.engine.running) {
    apiFetch('/api/engine/start', { method: 'POST' }).then((e) => (state.engine = e)).catch(() => {});
  }

  renderHeaderCounts();
  renderEngineControls();
  renderChannels();
  renderAgents();
  renderMessages();
  renderDrivesAndOs();
  renderPoolAndBonds();
  renderHamzaReports();
  renderHamzaChats();
  renderLexicon();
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
    renderHeaderCounts();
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
    pill.textContent = `${d.agent_name} is typing…`;
    pill.classList.remove('hidden');
  });

  es.addEventListener('os_command', (e) => {
    const log = JSON.parse(e.data);
    state.osLogs.unshift(log);
    state.counts.os_actions += 1;
    renderHeaderCounts();
    renderDrivesAndOs();
  });

  es.addEventListener('lexicon_update', (e) => {
    const word = JSON.parse(e.data);
    const idx = state.lexicon.findIndex((w) => w.normalized === word.normalized);
    if (idx >= 0) state.lexicon[idx] = word;
    else {
      state.lexicon.unshift(word);
      state.counts.lexicon += 1;
    }
    renderHeaderCounts();
    renderLexicon();
  });

  es.addEventListener('relationship_update', (e) => {
    const edge = JSON.parse(e.data);
    const idx = state.relationships.findIndex((r) => r.pair_key === edge.pair_key);
    if (idx >= 0) state.relationships[idx] = edge;
    else state.relationships.push(edge);
    state.relationships.sort((a, b) => b.affinity - a.affinity);
    renderPoolAndBonds();
  });

  es.addEventListener('hamza_status', (e) => {
    const d = JSON.parse(e.data);
    document.getElementById('hamzaStatusDot').className =
      `status-dot ${d.working ? 'working' : 'idle'}`;
    // keep header tidy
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

function renderHeaderCounts() {
}

function renderEngineControls() {
  if (state.engine.current_spark) {
    document.getElementById('activeSceneSpark').textContent = state.engine.current_spark;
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

function shortTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function channelAvatarHtml(ch) {
  if (ch.type === 'group') return `<div class="ch-avatar">👥</div>`;
  const ids = (ch.members || ch.member_ids || ch.id.replace(/^dm:/, '').split(/[:|_-]/))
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
  el.innerHTML = state.agents
    .map((a) => {
      const coupleTag = a.partner_id ? ' ❤️' : '';
      return `
        <div class="person-card" data-agent="${esc(a.id)}">
          <div class="avatar-circle">${esc(a.avatar)}</div>
          <div style="min-width:0">
            <div class="person-name" style="color:${esc(a.color)}">${esc(a.name)}${coupleTag}<small>${a.age}${(a.gender || ' ')[0].toUpperCase()}</small></div>
            <div class="person-sub">${esc(a.archetype)}</div>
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
        No messages here yet.<br/>
        The conversation will start in a moment.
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

      const coinedHtml = m.coined_token
        ? `<div class="coined-pill">New word: ${esc(m.coined_token)}</div>`
        : '';

      const decodeHtml =
        state.showGloss && (m.english_gloss || m.subtext)
          ? `<div class="msg-decode">
               ${m.english_gloss ? `<div>${esc(m.english_gloss)}</div>` : ''}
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
            <div class="msg-bubble" title="${esc(fmtTime(m.created_at))} · ${esc(m.provider_used)}">
              <span class="msg-content">${esc(m.content)}</span><span class="msg-time">${shortTime(m.created_at)}</span>
              ${coinedHtml}
              ${decodeHtml}
            </div>
          </div>
        </div>`;
    })
    .join('');

  if (nearBottom || forceScroll) feed.scrollTop = feed.scrollHeight;
  forceScroll = false;
}

function renderDrivesAndOs() {
  if (!document.getElementById('osLogsList')) return;
  if (state.drives?.shared_lan) {
    const sh = state.drives.shared_lan;
    const filesTxt = (sh.files || []).map((f) => f.path).join(', ') || 'No shared files yet';
    document.getElementById('sharedDriveCard').innerHTML = `
      <strong>🔗 Shared LAN Drive (${esc(sh.path)})</strong> —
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

  const logsEl = document.getElementById('osLogsList');
  logsEl.innerHTML = state.osLogs.length
    ? state.osLogs
        .slice(0, 25)
        .map(
          (l) => `
          <div class="os-log-card">
            <div style="color:#38bdf8;margin-bottom:4px">
              [${esc(l.os_type.toUpperCase())}] <strong>${esc(l.agent_name)}</strong> — ${esc(l.purpose || 'command')} (exit=${l.exit_code})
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
  if (!document.getElementById('llmPoolGrid')) return;
  const bCard = document.getElementById('backupStatusCard');
  if (bCard && state.backup) {
    const b = state.backup;
    const fullTxt = b.active_full
      ? `${b.active_full.archive_name} (${Math.round(b.active_full.size_bytes / 1024)} KB)`
      : 'None yet';
    const diffTxt = b.latest_diff
      ? `${b.latest_diff.archive_name} (${Math.round(b.latest_diff.size_bytes / 1024)} KB)`
      : 'None yet';
    bCard.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
        <div>
          <strong>☁️ 6-Hour Differential Backup · Cloudflare R2 (${esc(b.r2_bucket || 'local')})</strong>
          <div style="font-size:11.5px;color:#cbd5e1;margin-top:4px">
            R2 Used: <strong>${b.r2_used_mb} MB</strong> / ${b.r2_cap_gb} GB cap (${b.r2_object_count} archives) · Every ${b.diff_interval_hours}h Diff + Weekly Full
          </div>
          <div style="font-size:11px;color:#94a3b8;margin-top:2px">
            Full: <code>${esc(fullTxt)}</code> &nbsp;·&nbsp; Diff: <code>${esc(diffTxt)}</code>
          </div>
        </div>
        <div style="display:flex;gap:6px">
          <button class="btn btn-sm btn-primary" onclick="runManualBackup('diff')">💾 Diff Now</button>
          <button class="btn btn-sm btn-ghost" onclick="runManualBackup('full')">📦 Full Base</button>
        </div>
      </div>`;
  }

  document.getElementById('llmPoolGrid').innerHTML = Object.entries(state.llmPool)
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

  document.getElementById('bondsList').innerHTML = state.relationships
    .slice(0, 18)
    .map(
      (r) => `
      <div class="card-box">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <strong>${esc(r.agent_a)} ↔ ${esc(r.agent_b)}</strong>
          <span style="color:#38bdf8;font-weight:700">${r.affinity}/100</span>
        </div>
        <div style="font-size:11.5px;color:#cbd5e1;margin-top:4px">${esc(r.vibe)}</div>
        <div style="font-size:10.5px;color:#64748b;margin-top:2px">Private DMs: ${r.dm_count}</div>
      </div>`
    )
    .join('');
}

function renderHamzaReports() {
  const el = document.getElementById('hamzaReportsList');
  if (!state.hamzaReports.length) {
    el.innerHTML = `<div class="empty-state">Hamza is silently monitoring all channels.<br/>Click <strong>New report</strong> for a summary.</div>`;
    return;
  }
  el.innerHTML = state.hamzaReports
    .map(
      (r) => `
      <div class="report-card">
        <h4>🦅 ${esc(r.headline)}</h4>
        <p>${esc(r.summary)}</p>
        ${
          (r.decoded_highlights || []).length
            ? `<ul class="report-list">${r.decoded_highlights.map((h) => `<li>${esc(h)}</li>`).join('')}</ul>`
            : ''
        }
        <div class="report-foot">
          ${fmtTime(r.created_at)}
        </div>
      </div>`
    )
    .join('');
}

function renderHamzaChats() {
  const el = document.getElementById('hamzaChatFeed');
  if (!state.hamzaChats.length) {
    el.innerHTML = `<div class="empty-state">Hamza Ali Mazari is ready.<br/>Ask anything about private DMs, strangers meeting, coined ciphers, or OS files.</div>`;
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

function renderLexicon() {
  const q = (document.getElementById('lexiconSearch').value || '').toLowerCase();
  const filtered = state.lexicon.filter(
    (w) =>
      !q ||
      w.token.toLowerCase().includes(q) ||
      (w.meaning_en || '').toLowerCase().includes(q) ||
      (w.meaning_bn || '').toLowerCase().includes(q)
  );
  const el = document.getElementById('lexiconList');
  if (!filtered.length) {
    el.innerHTML = `<div class="empty-state">No coined words, symbols, or bit-codes discovered yet.</div>`;
    return;
  }
  el.innerHTML = filtered
    .map(
      (w) => `
      <div class="lex-card">
        <div class="lex-head">
          <span class="lex-token">${esc(w.token)}</span>
          <span class="ch-badge">${esc(w.token_kind)} · ${(w.known_by || []).length}/12 know</span>
        </div>
        <div style="color:#e2e8f0">${esc(w.meaning_en)}</div>
        <div style="color:#64748b;font-size:10.5px;margin-top:4px">
          By <b>${esc(w.coined_by)}</b> in <code>${esc(w.origin_channel)}</code> (${w.usage_count}x)
        </div>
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
    appEl.classList.toggle('in-people', target === 'people');
    document.getElementById(`centerTab-${target}`).classList.add('active');
    if (false) {
      const [fresh, bStatus] = await Promise.all([
        apiFetch('/api/habitat/drives'),
        apiFetch('/api/backup/status')
      ]);
      state.drives = fresh.drives;
      state.osLogs = fresh.os_logs;
      state.llmPool = fresh.llm_pool;
      state.backup = bStatus;
      renderDrivesAndOs();
      renderPoolAndBonds();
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

document.getElementById('showGlossToggle').addEventListener('change', (e) => {
  state.showGloss = e.target.checked;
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

document.getElementById('lexiconSearch').addEventListener('input', renderLexicon);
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

async function runManualBackup(mode) {
  const res = await apiFetch('/api/backup/run', {
    method: 'POST',
    body: JSON.stringify({ mode })
  });
  state.backup = res.status;
  renderPoolAndBonds();
}

initApp();
