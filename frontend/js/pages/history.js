/* Analysis history — browse past conversations and their verified answers. */
import { api } from '../api.js';
import { icon } from '../icons.js';
import { escapeHtml, formatDate, formatNumber, emptyState, confirmDialog, toast, modal } from '../components.js';

export function render(ctx) {
  const conversations = ctx.state.conversations || [];
  const rows = conversations.length ? conversations.map((conversation) => `
    <div class="history-row" data-history-id="${conversation.id}" style="cursor:pointer">
      <div class="history-dot"></div>
      <div style="flex:1;min-width:0">
        <div class="cell-primary" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeHtml(conversation.title)}</div>
        <div class="cell-sub">${escapeHtml(conversation.dataset_name || 'Dataset removed')} · ${conversation.message_count} message(s)</div>
      </div>
      <div class="cell-sub">${formatDate(conversation.updated_at)}</div>
      <button class="btn btn-sm btn-ghost btn-danger" data-history-delete="${conversation.id}" title="Delete conversation">${icon('trash', 15)}</button>
    </div>`).join('') : emptyState('No analysis history', 'Conversations you start in the AI Assistant appear here.');

  return `
    <div class="page-head">
      <div class="grow"><h1>Analysis history</h1><p>Review previous questions, verified results and explanations.</p></div>
      <button class="btn" id="refresh-history">${icon('refresh', 15)} Refresh</button>
    </div>
    <div class="card"><div class="card-header"><div><h2>Conversations</h2><div class="sub">${conversations.length} saved session(s)</div></div></div>
    <div class="timeline">${rows}</div></div>`;
}

export async function mount(ctx) {
  document.getElementById('refresh-history')?.addEventListener('click', async () => {
    await ctx.refresh();
    toast('History refreshed.', 'success');
  });

  document.querySelectorAll('[data-history-delete]').forEach((button) => button.addEventListener('click', (event) => {
    event.stopPropagation();
    const id = Number(button.dataset.historyDelete);
    confirmDialog('Delete conversation', 'Remove this conversation and all its messages?', async () => {
      try {
        await api.deleteConversation(id);
        toast('Conversation deleted.', 'success');
        await ctx.refresh();
      } catch (error) { toast(error.message, 'error'); }
    });
  }));

  document.querySelectorAll('[data-history-id]').forEach((row) => row.addEventListener('click', async () => {
    const id = Number(row.dataset.historyId);
    try {
      const conversation = await api.conversation(id);
      const messages = conversation.messages || [];
      const body = messages.length ? `<div class="stack">${messages.map((message) => `
        <div style="border-left:3px solid ${message.role === 'user' ? 'var(--blue)' : 'var(--navy)'};padding-left:12px">
          <div class="cell-sub" style="font-weight:700">${message.role === 'user' ? 'You' : 'Vouch AI'} · ${formatDate(message.created_at)}</div>
          <div style="white-space:pre-wrap;margin-top:4px">${escapeHtml(message.content)}</div>
          ${message.supporting?.record_count !== undefined ? `<div class="cell-sub" style="margin-top:5px">Verified over ${formatNumber(message.supporting.record_count)} records</div>` : ''}
        </div>`).join('')}</div>` : emptyState('No messages', 'This conversation has no messages.');
      modal({
        title: conversation.title,
        wide: true,
        body,
        footer: `<button class="btn" data-modal-dismiss>Close</button><button class="btn btn-primary" data-open-chat>Open in assistant</button>`,
      });
      document.querySelector('[data-modal-dismiss]')?.addEventListener('click', () => document.getElementById('modal-root').innerHTML = '');
      document.querySelector('[data-open-chat]')?.addEventListener('click', () => {
        document.getElementById('modal-root').innerHTML = '';
        ctx.state.openConversationRequest = {
          id,
          datasetId: conversation.dataset_id,
          messages: (messages || []).map((message) => ({
            ...message,
            follow_ups: (message.supporting && message.supporting.follow_ups) || [],
            memories_used: (message.supporting && message.supporting.memories_used) || [],
            memory_events: (message.supporting && message.supporting.memory_events) || [],
            context_used: (message.supporting && message.supporting.context_used) || [],
          })),
        };
        ctx.navigate('assistant');
      });
    } catch (error) { toast(error.message, 'error'); }
  }));
}
