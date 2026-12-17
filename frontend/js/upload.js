/* Shared CSV upload dialog used by Overview and Datasets pages. */
import { api } from './api.js';
import { modal, toast, formatBytes } from './components.js';
import { icon } from './icons.js';

export function openUploadModal(ctx) {
  const close = modal({
    title: 'Upload dataset',
    body: `
      <form id="upload-form" class="stack">
        <div class="field">
          <label for="upload-name">Dataset name <span style="color:var(--muted-2);font-weight:400">(optional)</span></label>
          <input class="input" id="upload-name" name="name" placeholder="e.g. Q4 sales ledger" maxlength="120" />
        </div>
        <div class="dropzone" id="dropzone">
          ${icon('upload', 26)}
          <h3 style="margin-top:10px">Drop a CSV file here</h3>
          <p>or choose a file from your computer · maximum 25 MB</p>
          <input type="file" id="file-input" name="file" accept=".csv,text/csv" hidden />
          <button type="button" class="btn btn-primary" id="choose-file">${icon('upload', 15)} Choose CSV file</button>
          <div id="file-info" class="cell-sub" style="margin-top:10px"></div>
        </div>
        <p class="cell-sub">Files are parsed with Pandas and stored locally. Contents are never executed as code.</p>
      </form>`,
    footer: `<button class="btn" data-cancel>Cancel</button><button class="btn btn-primary" id="upload-submit" form="upload-form" type="submit">${icon('upload', 15)} Upload & analyze</button>`,
  });

  const form = document.getElementById('upload-form');
  const input = document.getElementById('file-input');
  const zone = document.getElementById('dropzone');
  const info = document.getElementById('file-info');
  document.querySelector('[data-cancel]')?.addEventListener('click', close);
  document.getElementById('choose-file')?.addEventListener('click', () => input.click());
  input?.addEventListener('change', () => showFile());
  ['dragenter', 'dragover'].forEach((event) => zone?.addEventListener(event, (e) => {
    e.preventDefault(); zone.classList.add('drag');
  }));
  ['dragleave', 'drop'].forEach((event) => zone?.addEventListener(event, (e) => {
    e.preventDefault(); zone.classList.remove('drag');
  }));
  zone?.addEventListener('drop', (e) => {
    if (e.dataTransfer?.files?.length) { input.files = e.dataTransfer.files; showFile(); }
  });

  function showFile() {
    const file = input.files?.[0];
    info.textContent = file ? `${file.name} · ${formatBytes(file.size)}` : '';
  }

  form?.addEventListener('submit', async (event) => {
    event.preventDefault();
    const file = input.files?.[0];
    if (!file) { toast('Please choose a CSV file.', 'error'); return; }
    if (!file.name.toLowerCase().endsWith('.csv')) { toast('Only .csv files are supported.', 'error'); return; }
    const submit = document.getElementById('upload-submit');
    submit.disabled = true;
    submit.textContent = 'Uploading…';
    try {
      const data = new FormData();
      data.append('file', file);
      const name = document.getElementById('upload-name').value.trim();
      if (name) data.append('name', name);
      const result = await api.upload(data);
      close();
      toast(`Uploaded ${result.name} — ${result.row_count.toLocaleString()} rows.`, 'success');
      ctx.state.selectedDatasetId = result.id;
      await ctx.refresh();
    } catch (error) {
      toast(error.message, 'error');
      submit.disabled = false;
      submit.innerHTML = `${icon('upload', 15)} Upload & analyze`;
    }
  });
}
