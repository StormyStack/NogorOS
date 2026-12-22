const state = {
  token: localStorage.getItem('babel_admin_token') || '',
  agents: [],
  agentsById: {},
  channels: [],
  selectedChannelId: 'commons',
  messagesByChannel: {},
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

function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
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

  document.getElementById('dbBadge').textContent =
    data.db_backend === 'postgresql_19' ? 'DB: PostgreSQL 19.0' : 'DB: Local Mirror';
  document.getElementById('stageBadge').textContent = data.stage?.name || 'Phase I';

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
    state.counts.messages += 1;

    const ch = state.channels.find((c) => c.id === msg.channel_id);
    if (ch) ch.message_count = (ch.message_count || 0) + 1;

    document.getElementById('typingIndicator').classList.add('hidden');
    renderHeaderCounts();
    renderChannels();
    if (state.selectedChannelId === msg.channel_id) {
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
    pill.textContent = `${d.agent_name} (${d.os.toUpperCase()}) typing in ${d.channel_id}...`;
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
    const dot = document.getElementById('hamzaStatusDot');
    dot.className = `status-dot ${d.working ? 'working' : 'idle'}`;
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
  document.getElementById('countsBadge').textContent =
    `${state.counts.messages} msgs • ${state.counts.lexicon} codes • ${state.counts.os_actions} OS cmds`;
}

function renderEngineControls() {
  const btn = document.getElementById('toggleEngineBtn');
  btn.textContent = state.engine.running ? '⏸ Pause 24/7' : '▶ Start 24/7';
  if (state.engine.current_spark) {
    document.getElementById('activeSceneSpark').textContent = state.engine.current_spark;
  }
}

function renderChannels() {
  document.getElementById('channelCount').textContent = state.channels.length;
  const el = document.getElementById('channelList');
  el.innerHTML = state.channels
    .map(
      (ch) => `
      <div class="channel-item ${ch.id === state.selectedChannelId ? 'active' : ''}" data-channel="${esc(ch.id)}">
        <span>${ch.type === 'group' ? '🌐' : '🔒'} ${esc(ch.name)}</span>
        <span class="ch-badge">${ch.message_count || 0}</span>
      </div>`
    )
    .join('');

  el.querySelectorAll('.channel-item').forEach((node) => {
    node.addEventListener('click', () => selectChannel(node.dataset.channel));
  });
}

async function selectChannel(channelId) {
  state.selectedChannelId = channelId;
  const ch = state.channels.find((c) => c.id === channelId);
  document.getElementById('activeChannelTitle').textContent = ch ? ch.name : channelId;
  renderChannels();

  if (!state.messagesByChannel[channelId]) {
    const res = await apiFetch(`/api/channels/${encodeURIComponent(channelId)}/messages`);
    state.messagesByChannel[channelId] = res.messages || [];
  }
  renderMessages();
}

function renderAgents() {
  const el = document.getElementById('agentList');
  el.innerHTML = state.agents
    .map(
      (a) => `
      <div class="agent-card" data-agent="${esc(a.id)}" title="Click to inspect or open DM">
        <div class="agent-top">
          <span class="agent-name" style="color:${esc(a.color)}">
            ${esc(a.avatar)} ${esc(a.name)} <small style="color:#94a3b8">(${a.age}${a.gender[0].toUpperCase()})</small>
          </span>
          <span class="os-tag ${a.os === 'linux' ? 'os-linux' : 'os-windows'}">${esc(a.os)} • 30GB</span>
        </div>
        <div class="agent-sub">${esc(a.archetype)}</div>
        <div class="agent-sub" style="color:#64748b">${esc(a.iq_tier)}</div>
      </div>`
    )
    .join('');
}

function renderMessages() {
  const feed = document.getElementById('messageFeed');
  const list = state.messagesByChannel[state.selectedChannelId] || [];
  if (list.length === 0) {
    feed.innerHTML = `<div style="color:#64748b;text-align:center;margin-top:40px">No messages in this channel yet — click <b>⚡ Step Turn</b> or wait for the 24/7 loop.</div>`;
    return;
  }

  feed.innerHTML = list
    .map((m) => {
      const ag = state.agentsById[m.sender_id];
      const color = ag ? ag.color : '#38bdf8';
      const avatar = ag ? ag.avatar : '📡';
      const osBadge = ag ? `<span class="os-tag ${ag.os === 'linux' ? 'os-linux' : 'os-windows'}">${ag.os}</span>` : '';
      const coinedHtml = m.coined_token
        ? `<div class="coined-pill">🧬 Coined: ${esc(m.coined_token)}</div>`
        : '';
      const glossHtml =
        state.showGloss && (m.bangla_gloss || m.english_gloss)
          ? `<div class="msg-gloss">
               <div><strong>🦅 Hamza Decode (BN):</strong> ${esc(m.bangla_gloss || '—')}</div>
               <div style="color:#94a3b8;font-size:11.5px"><strong>EN:</strong> ${esc(m.english_gloss || '—')}</div>
               ${m.subtext ? `<div class="msg-subtext">Subtext: ${esc(m.subtext)}</div>` : ''}
             </div>`
          : '';

      return `
        <div class="msg-card" style="border-left-color:${esc(color)}">
          <div class="msg-meta">
            <span class="msg-author" style="color:${esc(color)}">
              ${avatar} ${esc(m.sender_name)} ${osBadge}
            </span>
            <span class="msg-provider">${esc(m.provider_used)} • stage ${m.evolution_stage}</span>
          </div>
          <div class="msg-content">${esc(m.content)}</div>
          ${coinedHtml}
          ${glossHtml}
        </div>`;
    })
    .join('');
  feed.scrollTop = feed.scrollHeight;
}

function renderDrivesAndOs() {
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
      .map(
        (d) => `
        <div class="drive-card">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <strong>${esc(d.agent_name)}</strong>
            <span class="os-tag ${d.os === 'linux' ? 'os-linux' : 'os-windows'}">${esc(d.os)}</span>
          </div>
          <div class="quota-bar"><div class="quota-fill" style="width:${Math.max(1, d.percent_used)}%"></div></div>
          <div style="font-size:11px;color:#94a3b8">${d.used_mb} MB / ${d.quota_gb} GB (Thin-Provisioned)</div>
          <div style="font-size:11px;color:#64748b;margin-top:4px">
            Files: ${(d.recent_files || []).length ? d.recent_files.map((f) => `<code>${esc(f.path)}</code>`).join(', ') : 'workspace clean'}
          </div>
        </div>`
      )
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
              [${esc(l.os_type.toUpperCase())}] <strong>${esc(l.agent_name)}</strong> — ${esc(l.purpose || 'terminal action')} (exit=${l.exit_code})
            </div>
            <div style="color:#fbbf24">$ ${esc(l.command)}</div>
            ${l.stdout_snippet ? `<pre style="color:#cbd5e1;margin-top:5px;white-space:pre-wrap">${esc(l.stdout_snippet)}</pre>` : ''}
            ${l.stderr_snippet ? `<pre style="color:#f43f5e;margin-top:5px;white-space:pre-wrap">${esc(l.stderr_snippet)}</pre>` : ''}
          </div>`
        )
        .join('')
    : `<div style="color:#64748b">Waiting for agents to execute commands on their personal Linux/Windows machines...</div>`;
}

function renderPoolAndBonds() {
  const bCard = document.getElementById('backupStatusCard');
  if (bCard && state.backup) {
    const b = state.backup;
    const fullTxt = b.active_full ? `${b.active_full.archive_name} (${Math.round(b.active_full.size_bytes/1024)} KB)` : 'None yet';
    const diffTxt = b.latest_diff ? `${b.latest_diff.archive_name} (${Math.round(b.latest_diff.size_bytes/1024)} KB)` : 'None yet';
    bCard.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
        <div>
          <strong>☁️ 6-Hour Differential Backup & Cloudflare R2 (${esc(b.r2_bucket || 'local')})</strong>
          <div style="font-size:11.5px;color:#cbd5e1;margin-top:4px">
            R2 Storage: <b>${b.r2_used_mb} MB</b> / ${b.r2_cap_gb} GB Free Cap (${b.r2_object_count} archives) • Every ${b.diff_interval_hours}h Diff + Weekly Full
          </div>
          <div style="font-size:11px;color:#94a3b8;margin-top:2px">
            Active Full: <code>${esc(fullTxt)}</code> • Latest Diff: <code>${esc(diffTxt)}</code>
          </div>
        </div>
        <div style="display:flex;gap:6px">
          <button class="btn btn-sm btn-primary" onclick="runManualBackup('diff')">💾 Run Diff Now</button>
          <button class="btn btn-sm btn-ghost" onclick="runManualBackup('full')">📦 New Full Base</button>
        </div>
      </div>`;
  }

  const poolEl = document.getElementById('llmPoolGrid');
  poolEl.innerHTML = Object.entries(state.llmPool)
    .map(
      ([name, p]) => `
      <div class="pool-card">
        <div style="display:flex;justify-content:space-between">
          <strong>${esc(name.toUpperCase())}</strong>
          <span style="color:${p.healthy ? '#10b981' : '#f59e0b'}">${p.healthy ? '● HEALTHY' : `⏳ ${p.cooldown_remaining_sec}s`}</span>
        </div>
        <div style="font-size:11.5px;color:#94a3b8;margin-top:5px">
          Calls today: <strong>${p.calls_today}</strong> / ${p.daily_budget}
        </div>
        <div style="font-size:11px;color:#64748b;margin-top:2px">
          OK: ${p.success_count} • Failovers: ${p.error_count} • Latency: ${p.last_latency_ms}ms
        </div>
      </div>`
    )
    .join('');

  document.getElementById('bondsList').innerHTML = state.relationships
    .slice(0, 16)
    .map(
      (r) => `
      <div class="pool-card">
        <div style="display:flex;justify-content:space-between">
          <strong>${esc(r.agent_a)} ❤️ ${esc(r.agent_b)}</strong>
          <span style="color:#38bdf8">${r.affinity}/100</span>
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
    el.innerHTML = `<div style="color:#64748b;font-size:12.5px">হামজা চুপচাপ সব চ্যানেল মনিটর করছে। প্রথম রিপোর্ট দেখতে <b>🔍 এখনই রিপোর্ট নাও</b> বাটনে ক্লিক করুন।</div>`;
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
        <div style="font-size:10.5px;color:#94a3b8;margin-top:7px">
          Language Drift: ${r.language_drift_percent}% • Analyzed: ${r.messages_analyzed} msgs
        </div>
      </div>`
    )
    .join('');
}

function renderHamzaChats() {
  const el = document.getElementById('hamzaChatFeed');
  if (!state.hamzaChats.length) {
    el.innerHTML = `<div style="color:#64748b;font-size:12.5px">হামজা আলি মাজারি প্রস্তুত। যেকোনো এজেন্টের গোপন চ্যাট, কোড, বাইনারি বিট বা তাদের পিসির ফাইল নিয়ে বাংলায় প্রশ্ন করুন!</div>`;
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
      (w.meaning_bn || '').toLowerCase().includes(q) ||
      (w.meaning_en || '').toLowerCase().includes(q)
  );
  const el = document.getElementById('lexiconList');
  if (!filtered.length) {
    el.innerHTML = `<div style="color:#64748b;font-size:12.5px">এখনো কোনো নতুন গোপন শব্দ, বিট বা সিম্বল তালিকাভুক্ত হয়নি।</div>`;
    return;
  }
  el.innerHTML = filtered
    .map(
      (w) => `
      <div class="lex-card">
        <div class="lex-head">
          <span class="lex-token">${esc(w.token)}</span>
          <span class="ch-badge">${esc(w.token_kind)} • ${(w.known_by || []).length}/12 জানে</span>
        </div>
        <div style="color:#e2e8f0;font-family:'Hind Siliguri',sans-serif">${esc(w.meaning_bn || w.meaning_en)}</div>
        <div style="color:#94a3b8;font-size:11px">${esc(w.meaning_en)}</div>
        <div style="color:#64748b;font-size:10.5px;margin-top:3px">
          Coined by <b>${esc(w.coined_by)}</b> in <code>${esc(w.origin_channel)}</code> (used ${w.usage_count}x)
        </div>
      </div>`
    )
    .join('');
}

// UI Event Listeners
document.querySelectorAll('.tab-btn').forEach((btn) => {
  btn.addEventListener('click', async () => {
    document.querySelectorAll('.tab-btn').forEach((b) => b.classList.remove('active'));
    document.querySelectorAll('.center-view').forEach((v) => v.classList.remove('active'));
    btn.classList.add('active');
    const target = btn.dataset.centerTab;
    document.getElementById(`centerTab-${target}`).classList.add('active');
    if (target === 'os' || target === 'pool') {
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

document.getElementById('toggleEngineBtn').addEventListener('click', async () => {
  const endpoint = state.engine.running ? '/api/engine/pause' : '/api/engine/start';
  state.engine = await apiFetch(endpoint, { method: 'POST' });
  renderEngineControls();
});

document.getElementById('stepBtn').addEventListener('click', async () => {
  const btn = document.getElementById('stepBtn');
  btn.disabled = true;
  btn.textContent = '⏳ Running...';
  try {
    await apiFetch('/api/engine/step', { method: 'POST' });
  } finally {
    btn.disabled = false;
    btn.textContent = '⚡ Step Turn';
  }
});

document.getElementById('stageSelect').addEventListener('change', async (e) => {
  const val = e.target.value ? Number(e.target.value) : null;
  const res = await apiFetch('/api/engine/stage', {
    method: 'POST',
    body: JSON.stringify({ stage: val })
  });
  document.getElementById('stageBadge').textContent = res.stage?.name || 'Auto';
});

document.getElementById('anomalyForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const inp = document.getElementById('anomalyInput');
  const txt = inp.value.trim();
  if (!txt) return;
  inp.value = '';
  await apiFetch('/api/engine/anomaly', {
    method: 'POST',
    body: JSON.stringify({ text: txt, channel_id: state.selectedChannelId })
  });
});

document.getElementById('forceSweepBtn').addEventListener('click', async () => {
  const btn = document.getElementById('forceSweepBtn');
  btn.disabled = true;
  btn.textContent = '⏳ বিশ্লেষণ চলছে...';
  try {
    await apiFetch('/api/hamza/sweep', { method: 'POST' });
  } finally {
    btn.disabled = false;
    btn.textContent = '🔍 এখনই রিপোর্ট নাও';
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

document.getElementById('tokenSubmitBtn').addEventListener('click', () => {
  const val = document.getElementById('tokenInput').value.trim();
  state.token = val;
  localStorage.setItem('babel_admin_token', val);
  async function runManualBackup(mode) {
  const res = await apiFetch('/api/backup/run', {
    method: 'POST',
    body: JSON.stringify({ mode })
  });
  state.backup = res.status;
  renderPoolAndBonds();
}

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
