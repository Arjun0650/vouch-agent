/* Overview dashboard — every figure comes from GET /stats. */
import { api } from '../api.js';
import { icon } from '../icons.js';
import { escapeHtml, formatNumber, formatDate, formatBytes, emptyState, confirmDialog, toast, badge } from '../components.js';
import { openUploadModal } from '../upload.js';

function metric(label, value, foot, iconName, tone = '') {
  return `<div class="card metric">
    <div class="metric-top"><span class="metric-label">${label}</span><span class="metric-icon ${tone}">${icon(iconName, 17)}</span></div>
    <div class="metric-value">${formatNumber(value)}</div>
    <div class="metric-foot">${foot}</div>
  </div>`;
}

export function render(ctx) {
  const stats = ctx.state.stats || {};
  const datasets = stats.recent_datasets || [];
  const typeCounts = {};
  datasets.forEach((dataset) => (dataset.columns_json || []).forEach((column) => {
    typeCounts[column.dtype] = (typeCounts[column.dtype] || 0) + 1;
  }));
  const typeChips = Object.entries(typeCounts).map(([type, count]) =>
    `<span class="type-chip">${escapeHtml(type)} · ${count}</span>`).join('') || '<span class="cell-sub">No columns yet</span>';

  const rows = datasets.length ? datasets.map((dataset) => `
    <tr>
      <td><div class="cell-primary">${escapeHtml(dataset.name)}</div><div class="cell-sub">${escapeHtml(dataset.original_filename)} · ${formatBytes(dataset.file_size)}</div></td>
      <td>${formatDate(dataset.created_at)}</td>
      <td>${formatNumber(dataset.row_count)}</td>
      <td>${formatNumber(dataset.column_count)}</td>
      <td>${badge(dataset.status, dataset.status === 'ready' ? 'green' : 'amber')}</td>
      <td><div class="actions">
        <button class="btn btn-sm btn-ghost" data-view="${dataset.id}" title="View dataset">${icon('eye', 15)}</button>
        <button class="btn btn-sm btn-ghost btn-danger" data-delete="${dataset.id}" title="Delete dataset">${icon('trash', 15)}</button>
      </div></td>
    </tr>`).join('') : `<tr><td colspan="6">${emptyState('No datasets yet', 'Upload a CSV file to start exploring your data.')}</td></tr>`;

  return `
    <div class="page-head">
      <div class="grow">
        <h1>Welcome to your workspace</h1>
        <p>Upload a dataset, inspect its structure, and ask grounded questions with the AI assistant.</p>
      </div>
      <div class="row">
        <button class="btn" id="overview-about">${icon('info', 16)} About Agent</button>
        <button class="btn btn-primary" id="overview-upload">${icon('upload', 16)} Upload dataset</button>
      </div>
    </div>

    <div class="grid grid-4">
      ${metric('Total datasets', stats.total_datasets || 0, 'In this workspace', 'database')}
      ${metric('Total records', stats.total_records || 0, 'Across all datasets', 'rows', 'green')}
      ${metric('Total columns', stats.total_columns || 0, 'Distinct fields indexed', 'columns')}
      ${metric('Missing values', stats.missing_values || 0, 'Flagged during profiling', 'alert', 'amber')}
    </div>

    <div class="grid grid-2" style="margin-top:16px;grid-template-columns:minmax(0,1.7fr) minmax(0,1fr)">
      <div class="card">
        <div class="card-header">
          <div><h2>Recently uploaded datasets</h2><div class="sub">Live from your workspace storage</div></div>
          <div class="spacer"></div>
          <button class="btn btn-sm" data-nav="datasets">View all ${icon('chevron', 14)}</button>
        </div>
        <div class="table-wrap">
          <table><thead><tr><th>Dataset</th><th>Uploaded</th><th>Rows</th><th>Cols</th><th>Status</th><th></th></tr></thead>
          <tbody>${rows}</tbody></table>
        </div>
      </div>

      <div class="card">
        <div class="card-header"><div><h2>Data quality</h2><div class="sub">Aggregated across datasets</div></div></div>
        <div class="card-body stack">
          <div>
            <div class="quality-row"><span class="quality-label">Dataset completeness</span><span class="quality-value">${formatNumber(stats.average_completeness ?? 100)}%</span></div>
            <div class="progress"><span style="width:${Math.min(100, Math.max(0, stats.average_completeness ?? 100))}%"></span></div>
          </div>
          <div class="quality-row"><span class="quality-label">Duplicate rows</span><span class="quality-value">${formatNumber(stats.duplicate_rows || 0)}</span></div>
          <div class="quality-row"><span class="quality-label">Missing values</span><span class="quality-value">${formatNumber(stats.missing_values || 0)}</span></div>
          <div class="quality-row"><span class="quality-label">Vendors on record</span><span class="quality-value">${formatNumber(stats.vendor_count || 0)}</span></div>
          <div><div class="quality-label" style="margin-bottom:6px">Column types detected</div><div>${typeChips}</div></div>
        </div>
      </div>
    </div>`;
}

export async function mount(ctx) {
  document.getElementById('overview-upload')?.addEventListener('click', () => openUploadModal(ctx));
  document.getElementById('overview-about')?.addEventListener('click', () => ctx.navigate('about'));
  document.querySelectorAll('[data-view]').forEach((button) => button.addEventListener('click', () => {
    ctx.state.selectedDatasetId = Number(button.dataset.view);
    ctx.navigate('datasets');
  }));
  document.querySelectorAll('[data-delete]').forEach((button) => button.addEventListener('click', () => {
    const id = Number(button.dataset.delete);
    const dataset = (ctx.state.stats?.recent_datasets || []).find((item) => item.id === id);
    confirmDialog('Delete dataset', `Remove "${dataset?.name || id}" and its stored CSV? Chat history is kept.`, async () => {
      try {
        await api.deleteDataset(id);
        toast('Dataset deleted.', 'success');
        await ctx.refresh();
      } catch (error) { toast(error.message, 'error'); }
    });
  }));
  document.querySelectorAll('[data-nav]').forEach((button) => button.addEventListener('click', () => ctx.navigate(button.dataset.nav)));
}
