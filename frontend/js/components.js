/* Shared UI helpers: formatting, badges, toasts and modal dialogs. */
import { icon } from './icons.js';

export function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

export function formatNumber(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return '0';
  return number.toLocaleString('en-US', { maximumFractionDigits: 2 });
}

export function formatBytes(bytes) {
  const size = Number(bytes) || 0;
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

export function formatDate(value) {
  if (!value) return '—';
  const date = new Date(String(value).replace(' ', 'T') + (String(value).includes('Z') ? '' : 'Z'));
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleDateString('en-US', { day: '2-digit', month: 'short', year: 'numeric' });
}

export function badge(text, tone = 'gray') {
  return `<span class="badge ${tone}">${escapeHtml(text)}</span>`;
}

export function emptyState(title, message, action = '') {
  return `<div class="empty">${icon('layers', 26)}<h3 style="margin-top:10px">${escapeHtml(title)}</h3><p>${escapeHtml(message)}</p>${action}</div>`;
}

export function toast(message, type = 'info') {
  const root = document.getElementById('toast-root');
  if (!root) return;
  const node = document.createElement('div');
  node.className = `toast ${type}`;
  node.innerHTML = `${icon(type === 'error' ? 'alert' : type === 'success' ? 'check' : 'info', 16)}<span>${escapeHtml(message)}</span>`;
  root.appendChild(node);
  setTimeout(() => node.remove(), 4200);
}

export function modal({ title, body, footer = '', wide = false }) {
  const root = document.getElementById('modal-root');
  root.innerHTML = `
    <div class="modal-backdrop" data-modal-backdrop>
      <div class="modal" style="${wide ? 'width:min(1100px,100%)' : ''}" role="dialog" aria-modal="true">
        <div class="modal-head">
          <h2 class="grow">${escapeHtml(title)}</h2>
          <button class="icon-btn" data-modal-close aria-label="Close">${icon('close', 16)}</button>
        </div>
        <div class="modal-body">${body}</div>
        ${footer ? `<div class="modal-foot">${footer}</div>` : ''}
      </div>
    </div>`;
  const close = () => { root.innerHTML = ''; };
  root.querySelector('[data-modal-close]')?.addEventListener('click', close);
  root.querySelector('[data-modal-backdrop]')?.addEventListener('click', (event) => {
    if (event.target.hasAttribute('data-modal-backdrop')) close();
  });
  return close;
}

export function confirmDialog(title, message, onConfirm) {
  const close = modal({
    title,
    body: `<p style="color:var(--muted)">${escapeHtml(message)}</p>`,
    footer: `<button class="btn" data-cancel>Cancel</button><button class="btn btn-danger" data-confirm>Confirm</button>`,
  });
  document.querySelector('[data-cancel]')?.addEventListener('click', close);
  document.querySelector('[data-confirm]')?.addEventListener('click', () => { close(); onConfirm(); });
}
