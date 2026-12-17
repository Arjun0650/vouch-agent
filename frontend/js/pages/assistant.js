/* AI Assistant — grounded, dataset-aware conversations. */
import { api } from '../api.js';
import { icon } from '../icons.js';
import { escapeHtml, formatNumber, emptyState, toast, badge } from '../components.js';

function messageHtml(message) {
  const role = message.role === 'user' ? 'user' : 'assistant';
  const support = message.supporting || {};
  const chips = [];
  if (support.record_count !== undefined) chips.push(`${formatNumber(support.record_count)} records`);
  (support.columns || []).slice(0, 4).forEach((column) => chips.push(escapeHtml(column)));
  (support.filters || []).forEach((filter) => chips.push(`${filter.column} ${filter.operator} ${filter.value}`));
  const chipHtml = chips.length ? `<div class="support">${chips.map((chip) => `<span class="support-chip">${chip}</span>`).join('')}</div>` : '';
  return `<div class="msg ${role}">
    <div class="msg-avatar">${role === 'user' ? 'YOU' : 'AI'}</div>
    <div>
      <div class="msg-bubble">${escapeHtml(message.content)}${chipHtml}</div>
      <div class="msg-meta">${role === 'assistant' ? 'Verified with Pandas · no approvals or payments performed' : 'You'}</div>
    </div>
  </div>`;
}

export function render(ctx) {
  const state = ctx.state;
  const datasets = state.datasets || [];
  const selected = datasets.find((item) => item.id === state.selectedDatasetId);
  const profile = state.selectedProfile;
  const suggestions = profile?.suggested_questions || [];
  const columns = profile?.columns || [];
  const conversations = state.conversations || [];
  const messages = state.messages || [];

  const datasetOptions = datasets.length
    ? datasets.map((dataset) => `<option value="${dataset.id}" ${dataset.id === state.selectedDatasetId ? 'selected' : ''}>${escapeHtml(dataset.name)}</option>`).join('')
    : '<option value="">No datasets available</option>';

  return `
    <div class="page-head">
      <div class="grow"><h1>AI Assistant</h1><p>Ask natural-language questions. Every number is calculated from your dataset by Pandas.</p></div>
      ${badge(state.chatLoading ? 'Working' : 'Ready', state.chatLoading ? 'amber' : 'green')}
    </div>
    ${datasets.length === 0 ? `<div class="card">${emptyState('Upload a dataset first', 'The assistant needs a dataset to ground its answers.', `<button class="btn btn-primary" data-nav="datasets">Go to datasets</button>`)}</div>` : `
    <div class="assistant-layout">
      <div class="card chat-card">
        <div class="chat-head">
          ${icon('assistant', 18)}
          <div class="grow"><strong>${escapeHtml(selected?.name || 'Select a dataset')}</strong>
          <small>${selected ? `${formatNumber(selected.row_count)} rows · ${selected.column_count} columns` : 'Choose a dataset to begin'}</small></div>
          <button class="btn btn-sm" id="new-chat">${icon('plus', 14)} New chat</button>
        </div>
        <div class="messages" id="messages">
          ${messages.length ? messages.map(messageHtml).join('') : `<div class="empty" style="margin:auto">${icon('spark', 26)}<h3 style="margin-top:10px">Ask a question about your data</h3><p>Try a suggested question below or type your own.</p></div>`}
          ${state.chatLoading ? `<div class="msg assistant"><div class="msg-avatar">AI</div><div class="msg-bubble"><span class="typing"><span></span><span></span><span></span></span> &nbsp;Analyzing dataset…</div></div>` : ''}
        </div>
        <div class="composer">
          <div class="suggestions" id="suggestions">
            ${suggestions.slice(0, 5).map((question) => `<button class="suggestion" data-question="${escapeHtml(question)}">${escapeHtml(question)}</button>`).join('')}
          </div>
          <div class="composer-row">
            <textarea class="textarea" id="chat-input" placeholder="Ask about totals, averages, groups, filters, duplicates…" rows="1"></textarea>
            <button class="btn btn-primary send-btn" id="send-chat" ${state.chatLoading ? 'disabled' : ''} aria-label="Send">${icon('send', 18)}</button>
          </div>
          <div class="cell-sub" style="margin-top:7px">The model plans the query and writes the explanation. Python computes and verifies all results.</div>
        </div>
      </div>

      <div class="side-panel">
        <div class="card">
          <div class="card-header"><div><h2>Dataset</h2><div class="sub">Grounding context</div></div></div>
          <div class="card-body stack">
            <div class="field"><label for="dataset-select">Selected dataset</label>
              <select class="select" id="dataset-select">${datasetOptions}</select></div>
            <div>
              <div class="field-label cell-primary" style="font-weight:600;font-size:12px;margin-bottom:6px">Columns (${columns.length})</div>
              ${columns.length ? columns.map((column) => `<div class="quality-row"><span class="quality-label">${escapeHtml(column.name)}</span>${badge(column.dtype, column.dtype === 'numeric' ? 'blue' : 'gray')}</div>`).join('') : '<p class="cell-sub">Select a dataset to see its columns.</p>'}
            </div>
          </div>
        </div>
        <div class="card">
          <div class="card-header"><div><h2>Conversations</h2><div class="sub">Analysis history</div></div></div>
          <div class="card-body" style="padding:8px 14px" id="conv-list">
            ${conversations.length ? conversations.map((conversation) => `
              <button class="conv-item ${conversation.id === state.activeConversationId ? 'active' : ''}" data-conversation="${conversation.id}">
                <div class="conv-title">${escapeHtml(conversation.title)}</div>
                <div class="conv-meta">${escapeHtml(conversation.dataset_name || 'Dataset removed')} · ${conversation.message_count} message(s)</div>
              </button>`).join('') : '<p class="cell-sub" style="padding:8px">No conversations yet.</p>'}
          </div>
        </div>
      </div>
    </div>`}
    `;
}

export async function mount(ctx) {
  document.querySelectorAll('[data-nav]').forEach((button) => button.addEventListener('click', () => ctx.navigate(button.dataset.nav)));
  const input = document.getElementById('chat-input');
  const send = document.getElementById('send-chat');

  function scrollToBottom() {
    const box = document.getElementById('messages');
    if (box) box.scrollTop = box.scrollHeight;
  }
  scrollToBottom();

  input?.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      send?.click();
    }
  });

  document.getElementById('dataset-select')?.addEventListener('change', async (event) => {
    ctx.state.selectedDatasetId = Number(event.target.value) || null;
    ctx.state.activeConversationId = null;
    ctx.state.messages = [];
    await ctx.refresh();
  });

  document.getElementById('new-chat')?.addEventListener('click', () => {
    ctx.state.activeConversationId = null;
    ctx.state.messages = [];
    ctx.render();
  });

  document.querySelectorAll('[data-question]').forEach((button) => button.addEventListener('click', () => {
    if (input) { input.value = button.dataset.question; input.focus(); }
  }));

  document.querySelectorAll('[data-conversation]').forEach((button) => button.addEventListener('click', async () => {
    const id = Number(button.dataset.conversation);
    try {
      const conversation = await api.conversation(id);
      ctx.state.activeConversationId = id;
      ctx.state.messages = conversation.messages || [];
      if (conversation.dataset_id && conversation.dataset_id !== ctx.state.selectedDatasetId) {
        ctx.state.selectedDatasetId = conversation.dataset_id;
        await ctx.refresh();
      } else {
        ctx.render();
      }
    } catch (error) { toast(error.message, 'error'); }
  }));

  async function sendMessage(text) {
    const message = (text || '').trim();
    if (!message) { toast('Type a question first.', 'error'); return; }
    if (!ctx.state.selectedDatasetId) { toast('Select a dataset first.', 'error'); return; }
    if (ctx.state.chatLoading) return;

    ctx.state.chatLoading = true;
    ctx.state.messages = [...(ctx.state.messages || []), { role: 'user', content: message }];
    ctx.render();
    scrollToBottom();
    try {
      const result = await api.chat(message, ctx.state.selectedDatasetId, ctx.state.activeConversationId);
      ctx.state.activeConversationId = result.conversation_id;
      ctx.state.messages = [
        ...ctx.state.messages,
        { role: 'assistant', content: result.reply, supporting: result.supporting },
      ];
      await ctx.refresh();
    } catch (error) {
      ctx.state.messages = [
        ...ctx.state.messages,
        { role: 'assistant', content: `The analysis could not be completed: ${error.message}` },
      ];
      ctx.render();
      toast(error.message, 'error');
    } finally {
      ctx.state.chatLoading = false;
      ctx.render();
      scrollToBottom();
    }
  }

  send?.addEventListener('click', () => sendMessage(input?.value));
}
