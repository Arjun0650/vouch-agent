/* Memory Centre — read-only list of stored memories from GET /memories. */
import { icon } from '../icons.js';
import { escapeHtml, formatDate, badge, emptyState } from '../components.js';

const TONES = {
  Correction: 'red',
  Preference: 'cyan',
  Finding: 'blue',
  Dataset: 'gray',
};

export function render(ctx) {
  const memories = [...(ctx.state.memories || [])].sort((a, b) => {
    const left = String(a?.time || '');
    const right = String(b?.time || '');
    return right.localeCompare(left);
  });

  const items = memories.length ? memories.map((item) => `
    <div class="mem-card">
      <div class="mem-card-top">
        ${badge(item.type || 'Finding', TONES[item.type] || 'gray')}
        <span>${escapeHtml(formatDate(item.time))}</span>
      </div>
      <div class="mem-card-text">${escapeHtml(item.text || '')}</div>
    </div>`).join('') : emptyState(
    'No stored memories yet',
    'Memories are saved automatically as you work with datasets and teach the agent corrections.'
  );

  return `
    <div class="page-head">
      <div class="grow"><h1>Memory Centre</h1><p>Stored memories for this workspace, newest first.</p></div>
      ${badge(`${memories.length} stored`, 'cyan')}
    </div>
    <div class="card mem-centre">
      <div class="card-header"><div><h2>Stored memories</h2><div class="sub">Read-only · from the memory bank</div></div></div>
      <div class="mem-list" id="mem-list" aria-label="Stored memories">${items}</div>
    </div>`;
}

export async function mount() {
  // Data is loaded by the shared refresh() in app.js; no extra endpoint needed.
}
