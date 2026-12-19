/* AI Workspace — focused new-chat experience. The dataset is selected from a
   menu in the composer; all data and actions use existing API helpers. */
import { api } from '../api.js';
import { icon } from '../icons.js';
import {
  escapeHtml, formatNumber, toast, badge, renderMarkdown, modal,
} from '../components.js';
import { recordMemoryEvents } from '../state.js';

function noticeHtml(message) {
  return `<div class="chat-notice">${icon('check', 13)} ${escapeHtml(message.content)}</div>`;
}

function messageHtml(message) {
  const role = message.role === 'user' ? 'user' : 'assistant';
  if (message.role === 'notice') return noticeHtml(message);
  const support = message.supporting || {};
  const chips = [];
  if (support.record_count !== undefined) chips.push(`${formatNumber(support.record_count)} records`);
  (support.columns || []).slice(0, 4).forEach((column) => chips.push(escapeHtml(column)));
  (support.filters || []).forEach((filter) => chips.push(
    `${escapeHtml(filter.column)} ${escapeHtml(filter.operator)} ${escapeHtml(String(filter.value))}`
  ));
  const chipHtml = chips.length
    ? `<div class="support">${chips.map((chip) => `<span class="support-chip">${chip}</span>`).join('')}</div>`
    : '';
  const body = role === 'user' ? escapeHtml(message.content) : renderMarkdown(message.content);
  const followUps = (message.follow_ups || []).length
    ? `<div class="followups">${message.follow_ups.map((question) => `<button class="suggestion" data-question="${escapeHtml(question)}">${escapeHtml(question)}</button>`).join('')}</div>`
    : '';
  const memories = message.memories_used || [];
  const memoryHtml = memories.length ? `
    <details class="mem-recalled">
      <summary>Memory recalled (${memories.length})</summary>
      <div class="mem-chips">${memories.map((item) => `<span class="mem-chip">${escapeHtml(item.text || '')}</span>`).join('')}</div>
    </details>` : '';
  return `<div class="msg ${role}">
    <div class="msg-avatar">${role === 'user' ? 'YOU' : 'VA'}</div>
    <div class="msg-body">
      <div class="msg-bubble">${body}${chipHtml}${memoryHtml}${followUps}</div>
      <div class="msg-meta">${role === 'assistant'
        ? `Vouch AI · verified with Pandas${(message.context_used || []).length ? ' · used conversation context' : ''}`
        : 'You'}</div>
    </div>
  </div>`;
}

function composerHtml(state, selected) {
  const datasets = state.datasets || [];
  return `
    <div class="agent-composer" id="agent-composer">
      <input type="file" id="composer-file-input" accept=".csv,text/csv" hidden />
      <textarea class="composer-input" id="chat-input" rows="1" placeholder="Ask anything about your data..."></textarea>
      <div class="composer-actions">
        <button class="composer-plus" id="add-file" aria-label="Upload a CSV file" title="Upload a CSV file">${icon('plus', 17)}</button>
        <div class="selector-wrap">
          <button class="dataset-selector" id="dataset-selector" type="button" aria-haspopup="menu" aria-expanded="false" aria-label="Select dataset">
            ${icon('file', 15)}
            <span class="selector-name">${selected ? escapeHtml(selected.name) : 'Attach dataset'}</span>
            ${icon('chevronDown', 13)}
          </button>
          <div class="dataset-menu" id="dataset-menu" role="menu" aria-label="Datasets" hidden>
            ${datasets.map((dataset) => `
              <button class="dataset-option" role="menuitem" data-dataset-option="${dataset.id}" title="${escapeHtml(dataset.name)}">
                ${icon('file', 14)}
                <span class="option-meta"><b>${escapeHtml(dataset.name)}</b><small>${formatNumber(dataset.row_count)} rows · ${dataset.column_count} columns</small></span>
                ${dataset.id === state.selectedDatasetId ? `<span class="option-check">${icon('check', 14)}</span>` : ''}
              </button>`).join('')}
            <div class="dataset-divider"></div>
            <button class="dataset-menu-action" id="menu-upload" role="menuitem">${icon('plus', 14)} Upload new CSV</button>
            ${selected ? `<button class="dataset-menu-action" id="view-columns" role="menuitem">${icon('columns', 14)} View columns</button>` : ''}
          </div>
        </div>
        <div class="grow"></div>
        <button class="send-round" id="send-chat" ${selected && !state.pending[state.activeConversationId || 'new'] ? '' : 'disabled'} aria-label="Send message">${icon('send', 17)}</button>
      </div>
      <div class="attach-progress" id="attach-progress" hidden></div>
    </div>
    ${selected ? '' : '<div class="composer-hint">Attach a dataset with +</div>'}`;
}

export function render(ctx) {
  const state = ctx.state;
  const datasets = state.datasets || [];

  // Most recently uploaded dataset is attached by default.
  if (!state.selectedDatasetId && datasets.length) state.selectedDatasetId = datasets[0].id;

  const selected = datasets.find((item) => item.id === state.selectedDatasetId) || null;
  const suggestions = (state.selectedProfile?.suggested_questions) || [];
  const messages = state.messages || [];
  const empty = messages.length === 0;

  const suggestionsHtml = (empty && selected && suggestions.length) ? `
    <div class="workspace-suggestions" id="suggestions">
      ${suggestions.slice(0, 6).map((question) => `<button class="suggestion" data-question="${escapeHtml(question)}">${escapeHtml(question)}</button>`).join('')}
    </div>` : '';

  if (empty) {
    return `
      <div class="assistant-column welcome">
        <div class="welcome-inner">
          <div class="welcome-mark">${icon('spark', 22)}</div>
          <h1 class="welcome-title">Welcome back. What should we analyse today?</h1>
          <p class="welcome-sub">Vouch AI reads your data and verifies every figure with Python before answering.</p>
          <div class="welcome-composer">${composerHtml(state, selected)}</div>
          ${suggestionsHtml}
        </div>
      </div>`;
  }

  return `
    <div class="assistant-column chat">
      <div class="messages" id="messages">
        ${messages.map(messageHtml).join('')}
        ${state.pending[state.activeConversationId || 'new'] ? `
          <div class="msg assistant">
            <div class="msg-avatar">VA</div>
            <div class="msg-body"><div class="msg-bubble"><span class="typing"><span></span><span></span><span></span></span> Thinking</div></div>
          </div>` : ''}
      </div>
      <div class="composer-slot">${composerHtml(state, selected)}${suggestionsHtml}</div>
    </div>`;
}

export async function mount(ctx) {
  const state = ctx.state;
  const input = document.getElementById('chat-input');
  const send = document.getElementById('send-chat');
  const composer = document.getElementById('agent-composer');
  const selector = document.getElementById('dataset-selector');
  const menu = document.getElementById('dataset-menu');
  const fileInput = document.getElementById('composer-file-input');
  const progress = document.getElementById('attach-progress');

  function grow() {
    if (!input) return;
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 6 * 22)}px`;
  }
  function scrollToBottom() {
    const box = document.getElementById('messages');
    if (box) box.scrollTop = box.scrollHeight;
  }
  grow();
  scrollToBottom();

  function menuItems() {
    return menu ? [...menu.querySelectorAll('button')] : [];
  }
  function openMenu() {
    if (!menu) return;
    menu.hidden = false;
    selector?.setAttribute('aria-expanded', 'true');
    menuItems()[0]?.focus();
  }
  function closeMenu(restoreFocus = false) {
    if (!menu) return;
    menu.hidden = true;
    selector?.setAttribute('aria-expanded', 'false');
    if (restoreFocus) selector?.focus();
  }

  input?.addEventListener('input', grow);
  input?.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      send?.click();
    }
  });

  document.querySelectorAll('[data-question]').forEach((button) => button.addEventListener('click', () => {
    if (!input) return;
    input.value = button.dataset.question;
    input.focus();
    grow();
  }));

  selector?.addEventListener('click', () => (menu?.hidden ? openMenu() : closeMenu()));
  selector?.addEventListener('keydown', (event) => {
    if (event.key === 'ArrowDown') { event.preventDefault(); openMenu(); }
  });

  menu?.addEventListener('keydown', (event) => {
    const items = menuItems();
    const index = items.indexOf(document.activeElement);
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      items[(index + 1) % items.length]?.focus();
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      items[(index - 1 + items.length) % items.length]?.focus();
    } else if (event.key === 'Escape') {
      event.preventDefault();
      closeMenu(true);
    }
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && menu && !menu.hidden) closeMenu(true);
  });
  document.addEventListener('click', (event) => {
    if (menu && !menu.hidden && !event.target.closest('.selector-wrap')) closeMenu();
  });

  document.getElementById('add-file')?.addEventListener('click', () => fileInput?.click());
  document.getElementById('menu-upload')?.addEventListener('click', () => {
    closeMenu();
    fileInput?.click();
  });
  fileInput?.addEventListener('change', () => {
    const file = fileInput.files?.[0];
    if (file) uploadAndAttach(file);
    fileInput.value = '';
  });

  document.querySelectorAll('[data-dataset-option]').forEach((button) => button.addEventListener('click', () => {
    switchDataset(Number(button.dataset.datasetOption));
    closeMenu();
  }));

  document.getElementById('view-columns')?.addEventListener('click', () => {
    closeMenu();
    const columns = state.selectedProfile?.columns || [];
    if (!columns.length) { toast('Dataset profile is not available yet.', 'error'); return; }
    const close = modal({
      title: `Columns · ${state.selectedProfile?.name || 'Dataset'}`,
      body: `<div class="table-wrap"><table class="data-table"><thead><tr><th>Column</th><th>Type</th><th>Missing</th></tr></thead><tbody>
        ${columns.map((column) => `<tr><td>${escapeHtml(column.name)}</td><td>${badge(column.dtype, column.dtype === 'numeric' ? 'blue' : 'gray')}</td><td>${formatNumber(column.missing || 0)}</td></tr>`).join('')}
      </tbody></table></div>`,
      footer: '<button class="btn" data-modal-dismiss>Close</button>',
    });
    document.querySelector('[data-modal-dismiss]')?.addEventListener('click', close);
  });

  function switchDataset(id, nameHint) {
    if (state.selectedDatasetId === id) return;
    state.selectedDatasetId = id;
    state.activeConversationId = null;
    const name = nameHint || (state.datasets || []).find((item) => item.id === id)?.name || 'the selected dataset';
    if ((state.messages || []).length) {
      state.messages = [...state.messages, { role: 'notice', content: `Now analysing ${name}` }];
    }
    ctx.refresh();
  }

  async function uploadAndAttach(file) {
    if (!file || !file.name.toLowerCase().endsWith('.csv')) {
      toast('Only CSV files can be attached.', 'error');
      return;
    }
    if (progress) { progress.hidden = false; progress.textContent = `Uploading ${file.name}…`; }
    try {
      const form = new FormData();
      form.append('file', file);
      const result = await api.upload(form);
      switchDataset(result.id, result.name);
      toast(`${result.name} attached.`, 'success');
    } catch (error) {
      toast(error.message, 'error');
    } finally {
      if (progress) { progress.hidden = true; progress.textContent = ''; }
    }
  }

  composer?.addEventListener('dragover', (event) => {
    event.preventDefault();
    composer.classList.add('dragging');
  });
  composer?.addEventListener('dragleave', () => composer.classList.remove('dragging'));
  composer?.addEventListener('drop', (event) => {
    event.preventDefault();
    composer.classList.remove('dragging');
    const file = event.dataTransfer?.files?.[0];
    if (file) uploadAndAttach(file);
  });

  async function sendMessage(text) {
    const message = (text || '').trim();
    if (!message) return;
    if (!state.selectedDatasetId) { toast('Attach a dataset with +', 'error'); return; }
    const pendingKey = state.activeConversationId || 'new';
    if (state.pending[pendingKey]) return;

    state.pending[pendingKey] = true;
    state.chatLoading = true;
    state.messages = [...state.messages, { role: 'user', content: message }];
    ctx.render();
    scrollToBottom();
    try {
      const result = await api.chat(
        message, state.selectedDatasetId, state.activeConversationId
      );
      recordMemoryEvents(result.memory_events);
      delete state.pending[pendingKey];
      const newId = result.conversation_id;
      if (newId && newId !== pendingKey) delete state.pending[newId];
      state.activeConversationId = newId;
      state.messages = [
        ...state.messages,
        {
          role: 'assistant',
          content: result.reply,
          supporting: result.supporting,
          follow_ups: result.follow_ups || [],
          context_used: result.context_used || [],
          memories_used: result.memories_used || [],
          memory_events: result.memory_events || [],
        },
      ];
      await ctx.refresh();
    } catch (error) {
      delete state.pending[pendingKey];
      state.messages = [
        ...state.messages,
        { role: 'assistant', content: `The analysis could not be completed: ${error.message}` },
      ];
      toast(error.message, 'error');
    } finally {
      delete state.pending[pendingKey];
      state.chatLoading = false;
      ctx.render();
      scrollToBottom();
    }
  }

  send?.addEventListener('click', () => sendMessage(input?.value));
}
