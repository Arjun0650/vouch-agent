/* Application shell: state, hash router, navigation and data refresh. */
import { api } from './api.js';
import { icon } from './icons.js';
import { toast } from './components.js';
import * as overview from './pages/overview.js';
import * as datasets from './pages/datasets.js';
import * as assistant from './pages/assistant.js';
import * as history from './pages/history.js';
import * as settings from './pages/settings.js';

const routes = {
  overview: { label: 'Overview', icon: 'overview', page: overview },
  datasets: { label: 'Datasets', icon: 'database', page: datasets },
  assistant: { label: 'AI Assistant', icon: 'assistant', page: assistant },
  history: { label: 'Analysis History', icon: 'history', page: history },
  settings: { label: 'Settings', icon: 'settings', page: settings },
};

const state = {
  route: 'overview',
  sidebarCollapsed: localStorage.getItem('vouch.sidebar') === 'collapsed',
  stats: null,
  datasets: [],
  conversations: [],
  selectedDatasetId: Number(localStorage.getItem('vouch.dataset')) || null,
  selectedProfile: null,
  activeConversationId: null,
  messages: [],
  chatLoading: false,
  settings: null,
  health: null,
};

const ctx = { state, navigate, render, refresh };

function currentRoute() {
  const name = (window.location.hash || '').replace(/^#\/?/, '').split('/')[0];
  return routes[name] ? name : 'overview';
}

function navigate(route) {
  if (window.location.hash === `#/${route}`) { state.route = route; render(); return; }
  window.location.hash = `#/${route}`;
}

function renderSidebar() {
  const sidebar = document.getElementById('sidebar');
  sidebar.classList.toggle('collapsed', state.sidebarCollapsed);
  const items = Object.entries(routes).map(([key, route]) => `
    <button class="nav-item ${state.route === key ? 'active' : ''}" data-nav="${key}" title="${route.label}">
      <span class="nav-icon">${icon(route.icon, 18)}</span>
      <span class="nav-label">${route.label}</span>
      ${key === 'datasets' && state.datasets?.length ? `<span class="nav-count">${state.datasets.length}</span>` : ''}
    </button>`).join('');
  sidebar.innerHTML = `
    <div class="brand">
      <div class="brand-mark">V</div>
      <div><div class="brand-name">VOUCH AI</div><div class="brand-sub">Analytics workspace</div></div>
    </div>
    <nav class="nav">
      <div class="nav-group-label collapse-hint">Workspace</div>
      ${items}
    </nav>
    <div class="sidebar-footer">
      <div class="profile">
        <div class="avatar">AP</div>
        <div class="profile-meta"><div class="profile-name">Accounts Payable</div><div class="profile-role">Workspace user</div></div>
      </div>
      <button class="collapse-btn" id="collapse-sidebar" title="Toggle sidebar">
        ${icon('chevronLeft', 16)}<span class="collapse-hint">Collapse sidebar</span>
      </button>
    </div>`;
  sidebar.querySelectorAll('[data-nav]').forEach((button) => button.addEventListener('click', () => {
    navigate(button.dataset.nav);
    document.getElementById('sidebar')?.classList.remove('mobile-open');
  }));
  document.getElementById('collapse-sidebar')?.addEventListener('click', () => {
    state.sidebarCollapsed = !state.sidebarCollapsed;
    localStorage.setItem('vouch.sidebar', state.sidebarCollapsed ? 'collapsed' : 'expanded');
    renderSidebar();
  });
}

function renderTopbar() {
  const label = routes[state.route].label;
  const topbar = document.getElementById('topbar');
  topbar.innerHTML = `
    <button class="icon-btn mobile-menu" id="mobile-menu" aria-label="Menu">${icon('menu', 18)}</button>
    <div><div class="topbar-crumb">Workspace /</div><div class="topbar-title">${label}</div></div>
    <div class="topbar-spacer"></div>
    <div class="workspace-chip"><span class="workspace-dot"></span>${state.stats?.total_datasets ?? 0} dataset(s) loaded</div>
    <button class="icon-btn" id="topbar-refresh" title="Refresh data">${icon('refresh', 16)}</button>
    <button class="icon-btn" data-nav="settings" title="Settings">${icon('settings', 16)}</button>`;
  document.getElementById('mobile-menu')?.addEventListener('click', () => document.getElementById('sidebar')?.classList.toggle('mobile-open'));
  document.getElementById('topbar-refresh')?.addEventListener('click', async () => { await refresh(); toast('Data refreshed.', 'success'); });
  topbar.querySelectorAll('[data-nav]').forEach((button) => button.addEventListener('click', () => navigate(button.dataset.nav)));
}

function render() {
  state.route = currentRoute();
  renderSidebar();
  renderTopbar();
  const page = routes[state.route].page;
  const view = document.getElementById('view');
  view.innerHTML = page.render(ctx);
  view.scrollTop = 0;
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
    if (state.selectedDatasetId && !allDatasets.some((item) => item.id === state.selectedDatasetId)) {
      state.selectedDatasetId = null;
    }
    if (state.selectedDatasetId) {
      localStorage.setItem('vouch.dataset', String(state.selectedDatasetId));
      try { state.selectedProfile = await api.profile(state.selectedDatasetId); }
      catch (_) { state.selectedProfile = null; }
    } else {
      state.selectedProfile = null;
      localStorage.removeItem('vouch.dataset');
    }
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    refreshing = false;
    render();
  }
}

window.addEventListener('hashchange', render);
if (!window.location.hash) window.location.hash = '#/overview';
refresh();
