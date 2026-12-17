/* Dataset management — list, search, preview, profile and delete. */
import { api } from '../api.js';
import { icon } from '../icons.js';
import {
  escapeHtml, formatNumber, formatDate, formatBytes, emptyState,
  confirmDialog, toast, badge, modal,
} from '../components.js';
import { openUploadModal } from '../upload.js';

export function render(ctx) {
  const datasets = ctx.state.datasets || [];
  const rows = datasets.length ? datasets.map((dataset) => `
    <tr data-search="${escapeHtml((dataset.name + ' ' + dataset.original_filename).toLowerCase())}">
      <td><div class="cell-primary">${escapeHtml(dataset.name)}</div><div class="cell-sub">#${dataset.id} · ${escapeHtml(dataset.original_filename)}</div></td>
      <td>${formatDate(dataset.created_at)}</td>
      <td>${formatNumber(dataset.row_count)}</td>
      <td>${formatNumber(dataset.column_count)}</td>
      <td>${formatBytes(dataset.file_size)}</td>
      <td>${badge(dataset.status, dataset.status === 'ready' ? 'green' : 'amber')}</td>
      <td><div class="actions">
        <button class="btn btn-sm" data-preview="${dataset.id}">${icon('eye', 14)} Preview</button>
        <button class="btn btn-sm" data-profile="${dataset.id}">${icon('columns', 14)} Profile</button>
        <button class="btn btn-sm btn-ghost btn-danger" data-delete="${dataset.id}" title="Delete">${icon('trash', 15)}</button>
      </div></td>
    </tr>`).join('') : `<tr><td colspan="7">${emptyState('No datasets found', 'Upload a CSV to explore it here.', '<button class="btn btn-primary" id="empty-upload">Upload dataset</button>')}</td></tr>`;

  return `
    <div class="page-head">
      <div class="grow"><h1>Datasets</h1><p>Manage uploaded CSV files and inspect their structure and quality.</p></div>
      <button class="btn btn-primary" id="datasets-upload">${icon('upload', 16)} Upload dataset</button>
    </div>
    <div class="card">
      <div class="card-header">
        <div><h2>All datasets</h2><div class="sub">${datasets.length} dataset(s) in storage</div></div>
        <div class="spacer"></div>
        <div class="search"><span>${icon('search', 15)}</span><input class="input" id="dataset-search" placeholder="Search datasets…" style="width:230px" /></div>
      </div>
      <div class="table-wrap">
        <table><thead><tr><th>Dataset</th><th>Uploaded</th><th>Rows</th><th>Columns</th><th>Size</th><th>Status</th><th style="text-align:right">Actions</th></tr></thead>
        <tbody id="dataset-rows">${rows}</tbody></table>
      </div>
    </div>`;
}

export async function mount(ctx) {
  document.getElementById('datasets-upload')?.addEventListener('click', () => openUploadModal(ctx));
  document.getElementById('empty-upload')?.addEventListener('click', () => openUploadModal(ctx));
  document.getElementById('dataset-search')?.addEventListener('input', (event) => {
    const term = event.target.value.toLowerCase().trim();
    document.querySelectorAll('#dataset-rows tr[data-search]').forEach((row) => {
      row.style.display = row.dataset.search.includes(term) ? '' : 'none';
    });
  });

  document.querySelectorAll('[data-preview]').forEach((button) => button.addEventListener('click', async () => {
    const id = Number(button.dataset.preview);
    toast('Loading preview…');
    try {
      const preview = await api.preview(id, 100);
      const table = preview.rows.length ? `
        <div class="table-wrap" style="max-height:56vh;overflow:auto">
          <table class="data-table"><thead><tr>${preview.columns.map((c) => `<th>${escapeHtml(c)}</th>`).join('')}</tr></thead>
          <tbody>${preview.rows.map((row) => `<tr>${preview.columns.map((c) => `<td title="${escapeHtml(row[c] ?? '')}">${escapeHtml(row[c] ?? '—')}</td>`).join('')}</tr>`).join('')}</tbody></table>
        </div>` : emptyState('No rows', 'This dataset has headers but no records.');
      modal({
        title: `Preview · ${preview.dataset_name}`,
        wide: true,
        body: `<p class="cell-sub" style="margin-bottom:12px">Showing ${preview.returned} of ${preview.total_rows.toLocaleString()} rows${preview.truncated ? ' (first 100)' : ''} · ${preview.columns.length} columns</p>${table}`,
        footer: `<button class="btn" data-modal-dismiss>Close</button>`,
      });
      document.querySelector('[data-modal-dismiss]')?.addEventListener('click', () => document.getElementById('modal-root').innerHTML = '');
    } catch (error) { toast(error.message, 'error'); }
  }));

  document.querySelectorAll('[data-profile]').forEach((button) => button.addEventListener('click', async () => {
    const id = Number(button.dataset.profile);
    try {
      const profile = await api.profile(id);
      const columns = (profile.columns || []).map((column) => `
        <tr>
          <td class="cell-primary">${escapeHtml(column.name)}</td>
          <td>${badge(column.dtype, column.dtype === 'numeric' ? 'blue' : column.dtype === 'text' ? 'gray' : 'green')}</td>
          <td>${formatNumber(column.unique)}</td>
          <td>${formatNumber(column.missing)} <span class="cell-sub">(${column.missing_pct}%)</span></td>
          <td class="cell-sub">${escapeHtml((column.samples || []).join(', ').slice(0, 90) || '—')}</td>
        </tr>`).join('');
      modal({
        title: `Profile · ${profile.name}`,
        wide: true,
        body: `
          <div class="grid grid-4" style="margin-bottom:18px">
            <div class="card metric"><div class="metric-label">Rows</div><div class="metric-value">${formatNumber(profile.row_count)}</div></div>
            <div class="card metric"><div class="metric-label">Columns</div><div class="metric-value">${formatNumber(profile.column_count)}</div></div>
            <div class="card metric"><div class="metric-label">Missing values</div><div class="metric-value">${formatNumber(profile.total_missing)}</div></div>
            <div class="card metric"><div class="metric-label">Complete</div><div class="metric-value">${profile.completeness}%</div></div>
          </div>
          <div class="quality-row"><span class="quality-label">Duplicate rows</span><span class="quality-value">${formatNumber(profile.duplicate_rows)}</span></div>
          <h3 style="margin:18px 0 8px">Column profile</h3>
          <div class="table-wrap" style="max-height:40vh;overflow:auto">
            <table class="data-table"><thead><tr><th>Column</th><th>Type</th><th>Unique</th><th>Missing</th><th>Sample values</th></tr></thead><tbody>${columns}</tbody></table>
          </div>`,
        footer: `<button class="btn" data-modal-dismiss>Close</button>`,
      });
      document.querySelector('[data-modal-dismiss]')?.addEventListener('click', () => document.getElementById('modal-root').innerHTML = '');
    } catch (error) { toast(error.message, 'error'); }
  }));

  document.querySelectorAll('[data-delete]').forEach((button) => button.addEventListener('click', () => {
    const id = Number(button.dataset.delete);
    const dataset = (ctx.state.datasets || []).find((item) => item.id === id);
    confirmDialog('Delete dataset', `Remove "${dataset?.name || id}"? Its stored CSV will be deleted. Chat history remains available.`, async () => {
      try {
        await api.deleteDataset(id);
        toast('Dataset deleted.', 'success');
        await ctx.refresh();
      } catch (error) { toast(error.message, 'error'); }
    });
  }));
}
