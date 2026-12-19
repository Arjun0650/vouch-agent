/* Application shell: three-column layout, navigation and data refresh. */
import { api } from './api.js';
import { icon } from './icons.js';
import { toast } from './components.js';
import { state } from './state.js';
import * as overview from './pages/overview.js';
import * as datasets from './pages/datasets.js';
import * as assistant from './pages/assistant.js';
import * as history from './pages/history.js';
import * as memoryCentre from './pages/memory.js';
import * as settings from './pages/settings.js';
import * as about from './pages/about.js';

const routes = {
  dashboard: { label: 'Dashboard', icon: 'overview', page: overview },
  assistant: { label: 'AI Workspace', icon: 'assistant', page: assistant },
  datasets: { label: 'Datasets', icon: 'database', page: datasets },
  memory: { label: 'Memory Centre', icon: 'memory', page: memoryCentre },
  activity: { label: 'Activity', icon: 'activity', page: history },
  settings: { label: 'Settings', icon: 'settings', page: settings },
  about: { label: 'About Agent', icon: 'info', page: about },
};

const ctx = { state, navigate, render, refresh };

function currentRoute() {
  const name = (window.location.hash || '').replace(/^#\/?/, '').split('/')[0];
  if (name === 'overview') return 'dashboard';
  if (name === 'history') return 'activity';
  return routes[name] ? name : 'dashboard';
}

function navigate(route) {
  const hash = route === 'dashboard' ? '#/dashboard' : `#/${route}`;
  if (window.location.hash === hash) { state.route = route; render(); return; }
  window.location.hash = hash;
}

function renderSidebar() {
  const sidebar = document.getElementById('sidebar');
  const app = document.getElementById('app');
  app.classList.toggle('sidebar-collapsed', state.sidebarCollapsed);
  app.classList.toggle('sidebar-open', state.sidebarOpen);
  const items = Object.entries(routes).filter(([key]) => key !== 'settings' && key !== 'about').map(([key, route]) => `
    <button class="nav-item ${state.route === key ? 'active' : ''}" data-nav="${key}" title="${route.label}" aria-label="${route.label}">
      <span class="nav-icon">${icon(route.icon, 18)}</span>
      <span class="nav-label">${route.label}</span>
      ${key === 'datasets' && state.datasets?.length ? `<span class="nav-count">${state.datasets.length}</span>` : ''}
    </button>`).join('');
  const conversations = (state.conversations || []).slice(0, 12);
  sidebar.innerHTML = `
    <div class="brand">
      <div class="brand-mark">V</div>
      <div><div class="brand-name">Vouch AI</div><div class="brand-sub">Business copilot</div></div>
    </div>
    <nav class="nav" aria-label="Workspace">
      <div class="nav-group-label">Workspace</div>
      <div class="nav-items">${items}</div>
    </nav>
    <div class="history-scroll" aria-label="Recent conversations">
      <div class="history-label">Recent conversations</div>
      ${conversations.length ? conversations.map((conversation) => `
        <button class="conv-item" data-conversation="${conversation.id}" title="${escapeTitle(conversation.title)}">
          <div class="conv-title">${escapeTitle(conversation.title)}</div>
          <div class="conv-meta">${escapeTitle(conversation.dataset_name || 'No dataset')} · ${conversation.message_count} msg</div>
        </button>`).join('') : '<p class="conv-meta">No conversations yet.</p>'}
    </div>
    <div class="sidebar-footer">
      <div class="status-stack">
        <div class="status-line"><span class="status-dot"></span><span>Agent online</span></div>
        <div class="status-line"><span class="status-dot ${state.health?.memory_configured ? '' : 'neutral'}"></span><span>Memory: ${state.health?.memory_configured ? 'connected' : 'not configured'}</span></div>
      </div>
      <button class="collapse-btn" id="collapse-sidebar" title="Toggle sidebar" aria-label="Toggle sidebar">
        ${icon('chevronLeft', 15)}<span>Collapse sidebar</span>
      </button>
    </div>`;
  sidebar.querySelectorAll('[data-nav]').forEach((button) => button.addEventListener('click', () => {
    navigate(button.dataset.nav);
    state.sidebarOpen = false;
    renderSidebar();
  }));
  sidebar.querySelectorAll('[data-conversation]').forEach((button) => button.addEventListener('click', async () => {
    try {
      const conversation = await api.conversation(Number(button.dataset.conversation));
      state.openConversationRequest = {
        id: conversation.id,
        datasetId: conversation.dataset_id,
        messages: (conversation.messages || []).map((message) => ({
          ...message,
          follow_ups: message.supporting?.follow_ups || [],
          memories_used: message.supporting?.memories_used || [],
          memory_events: message.supporting?.memory_events || [],
          context_used: message.supporting?.context_used || [],
        })),
      };
      state.sidebarOpen = false;
      navigate('assistant');
    } catch (error) { toast(error.message, 'error'); }
  }));
  document.getElementById('collapse-sidebar')?.addEventListener('click', () => {
    state.sidebarCollapsed = !state.sidebarCollapsed;
    renderSidebar();
  });
}

function escapeTitle(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);
}

function renderTopbar() {
  const topbar = document.getElementById('topbar');
  const label = routes[state.route].label;
  const options = (state.datasets || []).map((dataset) => `
    <option value="${dataset.id}" ${dataset.id === state.selectedDatasetId ? 'selected' : ''}>${escapeTitle(dataset.name)}</option>`).join('');
  topbar.innerHTML = `
    <button class="icon-btn mobile-menu" id="mobile-menu" aria-label="Open navigation">${icon('menu', 17)}</button>
    <div><div class="topbar-crumb">Workspace /</div><div class="topbar-title">${label}</div></div>
    <div class="topbar-spacer"></div>
    <select class="select topbar-select" id="topbar-dataset" aria-label="Active dataset">
      <option value="">No dataset</option>${options}
    </select>
    <button class="btn btn-sm" id="new-chat">${icon('plus', 14)} New chat</button>
    <button class="icon-btn memory-toggle-btn" id="memory-drawer" aria-label="Open memory panel">${icon('memory', 17)}</button>`;
  document.getElementById('mobile-menu')?.addEventListener('click', () => {
    state.sidebarOpen = !state.sidebarOpen;
    renderSidebar();
  });
  document.getElementById('topbar-dataset')?.addEventListener('change', async (event) => {
    state.selectedDatasetId = Number(event.target.value) || null;
    state.activeConversationId = null;
    state.messages = [];
    localStorage.setItem('vouch.dataset', String(state.selectedDatasetId || ''));
    await refresh();
  });
  document.getElementById('new-chat')?.addEventListener('click', () => {
    state.activeConversationId = null;
    state.messages = [];
    navigate('assistant');
  });
  document.getElementById('memory-drawer')?.addEventListener('click', () => {
    state.memoryDrawerOpen = !state.memoryDrawerOpen;
    renderMemoryPanel();
  });
}

function renderMemoryPanel() {
  const app = document.getElementById('app');
  const panel = document.getElementById('memory-panel');
  const backdrop = document.getElementById('drawer-backdrop');
  app.classList.toggle('memory-drawer', state.memoryDrawerOpen);
  backdrop.hidden = !state.memoryDrawerOpen;
  backdrop.onclick = () => { state.memoryDrawerOpen = false; renderMemoryPanel(); };
  const events = (state.memoryEvents || []).slice(0, 30);
  panel.innerHTML = `
    <div class="mem-head">
      <div class="mem-title">${icon('memory', 17)} Agent Memory</div>
      <div class="mem-sub">Stored memories for this workspace</div>
    </div>
    <div class="mem-counters">
      <div class="mem-counter"><b>${state.memoryCounts.retain}</b><span>Retain</span><small>Stored memories</small></div>
      <div class="mem-counter"><b>${state.memoryCounts.recall}</b><span>Recall</span><small>Stored memories</small></div>
    </div>
    <div class="feed-scroll" aria-label="Memory activity">
      <div class="feed-label">Memory activity</div>
      ${events.length ? events.map((event) => `
        <div class="feed-item">
          <div class="feed-top"><span class="feed-tag">${escapeTitle(event.tag)}</span><span class="feed-time">${escapeTitle(event.time)}</span></div>
          <div class="feed-text">${escapeTitle(event.text)}</div>
        </div>`).join('') : '<div class="empty"><p>No memory activity yet.</p></div>'}
    </div>`;
}

function render() {
  state.route = currentRoute();
  // The workspace always opens as a new chat. Saved conversations are restored
  // only when one was explicitly opened from the sidebar or history page.
  if (state.route === 'assistant') {
    const pending = state.openConversationRequest;
    if (pending) {
      state.messages = pending.messages || [];
      state.activeConversationId = pending.id || null;
      if (pending.datasetId) state.selectedDatasetId = pending.datasetId;
      state.openConversationRequest = null;
    } else if (state.lastRoute !== 'assistant') {
      state.messages = [];
      state.activeConversationId = null;
    }
  }
  state.lastRoute = state.route;
  renderSidebar();
  renderTopbar();
  renderMemoryPanel();
  const page = routes[state.route].page;
  const view = document.getElementById('view');
  view.innerHTML = page.render(ctx);
  if (typeof page.mount === 'function') page.mount(ctx);
}

let refreshing = false;
async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    const [stats, allDatasets, conversations, settingsInfo, health] = await Promise.all([
      api.stats(), api.datasets(), api.history(), api.settings(), api.health(),
    ]);
    state.stats = stats;
    state.datasets = allDatasets;
    state.conversations = conversations;
    state.settings = settingsInfo;
    state.health = health;
    try { state.memories = await api.memories(); }
    catch (_) { state.memories = []; }
    if (state.selectedDatasetId && !allDatasets.some((item) => item.id === state.selectedDatasetId)) {
      state.selectedDatasetId = null;
    }
    if (!state.selectedDatasetId && allDatasets.length) {
      state.selectedDatasetId = allDatasets[0].id;
      localStorage.setItem('vouch.dataset', String(state.selectedDatasetId));
    }
    if (state.selectedDatasetId) {
      try { state.selectedProfile = await api.profile(state.selectedDatasetId); }
      catch (_) { state.selectedProfile = null; }
    } else {
      state.selectedProfile = null;
    }
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    refreshing = false;
    render();
  }
}

window.addEventListener('hashchange', render);
if (!window.location.hash) window.location.hash = '#/dashboard';
refresh();
