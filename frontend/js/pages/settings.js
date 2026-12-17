/* Settings — non-sensitive runtime configuration and operational guidance. */
import { api } from '../api.js';
import { icon } from '../icons.js';
import { escapeHtml, badge, toast } from '../components.js';

export function render(ctx) {
  const settings = ctx.state.settings || {};
  const rows = [
    ['LLM provider URL', settings.llm_base_url || 'Not configured'],
    ['Configured model', settings.llm_model || 'Not configured'],
    ['API key present', settings.api_key_configured ? badge('Configured', 'green') : badge('Missing', 'red')],
    ['Connect timeout', `${settings.connect_timeout ?? '—'} s`],
    ['Read timeout', `${settings.read_timeout ?? '—'} s`],
    ['Write timeout', `${settings.write_timeout ?? '—'} s`],
    ['Pool timeout', `${settings.pool_timeout ?? '—'} s`],
    ['Transient retries', settings.max_retries ?? '—'],
    ['Upload storage', escapeHtml(settings.storage_directory || '—')],
  ];

  return `
    <div class="page-head"><div class="grow"><h1>Settings</h1><p>Runtime configuration, connection health and operating notes.</p></div>
      <button class="btn" id="settings-refresh">${icon('refresh', 15)} Refresh status</button></div>
    <div class="grid grid-2">
      <div class="card">
        <div class="card-header"><div><h2>Analysis engine</h2><div class="sub">Loaded from the project .env file</div></div></div>
        <div class="card-body">
          ${rows.map(([key, value]) => `<div class="setting-row"><span class="setting-key">${key}</span><span class="setting-val">${value}</span></div>`).join('')}
          <p class="cell-sub" style="margin-top:12px">The API key is never displayed or sent to the browser. Change configuration by editing .env and restarting the backend.</p>
        </div>
      </div>
      <div class="stack">
        <div class="card">
          <div class="card-header"><div><h2>Service health</h2><div class="sub">Live backend status</div></div></div>
          <div class="card-body">
            <div class="setting-row"><span class="setting-key">Backend</span><span>${badge(ctx.state.health?.status === 'ok' ? 'Online' : 'Offline', ctx.state.health?.status === 'ok' ? 'green' : 'red')}</span></div>
            <div class="setting-row"><span class="setting-key">Datasets in storage</span><span class="setting-val">${ctx.state.health?.dataset_count ?? '—'}</span></div>
            <div class="setting-row"><span class="setting-key">Frontend</span><span>${badge('Served by FastAPI', 'blue')}</span></div>
          </div>
        </div>
        <div class="card">
          <div class="card-header"><div><h2>Commands</h2><div class="sub">Run from the vouch-agent folder</div></div></div>
          <div class="card-body"><pre class="code-block"># Start backend + dashboard
python -m uvicorn main:app --port 8100 --reload

# Open in browser
http://localhost:8100/

# Offline automated tests
python -m unittest -v test_offline test_dashboard</pre></div>
        </div>
        <div class="card">
          <div class="card-header"><div><h2>How answers are verified</h2><div class="sub">Safety pipeline</div></div></div>
          <div class="card-body"><p class="cell-sub">Gemini converts your question into a structured plan that references real columns. Python and Pandas execute a controlled set of operations and produce every number. A numeric guard rejects any answer containing figures that were not verified. The agent never approves or pays invoices.</p></div>
        </div>
      </div>
    </div>`;
}

export async function mount(ctx) {
  document.getElementById('settings-refresh')?.addEventListener('click', async () => {
    await ctx.refresh();
    toast('Status refreshed.', 'success');
  });
}
