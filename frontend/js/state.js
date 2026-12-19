/* Single source of truth for shared UI state. Memory is always on: there is
   no toggle and no local switch state. Stored memories come from /memories. */

export const state = {
  route: 'dashboard',
  sidebarCollapsed: false,
  sidebarOpen: false,
  memoryDrawerOpen: false,
  stats: null,
  datasets: [],
  conversations: [],
  selectedDatasetId: Number(localStorage.getItem('vouch.dataset')) || null,
  selectedProfile: null,
  activeConversationId: null,
  messages: [],
  chatLoading: false,
  pending: {},
  settings: null,
  health: null,
  apVendors: [],
  apBills: [],
  memoryItems: [],
  memoryEvents: [],
  memories: [],
  memoryCounts: { retain: 0, recall: 0 },
};

export function addMemoryEvent(tag, text) {
  const now = new Date();
  state.memoryEvents.unshift({
    tag,
    text: String(text || '').slice(0, 140),
    time: now.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' }),
    id: `${now.getTime()}-${Math.random().toString(36).slice(2, 7)}`,
  });
  if (state.memoryEvents.length > 30) state.memoryEvents.length = 30;
}

export function recordRecall(items) {
  const list = Array.isArray(items) ? items : [];
  if (!list.length) return;
  state.memoryCounts.recall += list.length;
  state.memoryItems = [
    ...list.map((item, index) => ({
      ...item,
      key: `${Date.now()}-${index}`,
      time: new Date().toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' }),
    })),
    ...state.memoryItems,
  ].slice(0, 30);
  addMemoryEvent('RECALL', `${list.length} item(s) recalled`);
}

export function recordRetain(text) {
  state.memoryCounts.retain += 1;
  addMemoryEvent('RETAIN', text);
}

export function recordLearned(text) {
  addMemoryEvent('LEARNED', text);
}

/* Drives the activity feed from real backend events only. */
export function recordMemoryEvents(events) {
  for (const event of events || []) {
    const type = String(event?.type || '').toUpperCase();
    const value = event?.count_or_text;
    if (type === 'RECALL') {
      const count = Number(value) || 0;
      state.memoryCounts.recall += count;
      addMemoryEvent('RECALL', `${count} item(s) recalled`);
    } else if (type === 'RETAIN') {
      state.memoryCounts.retain += 1;
      addMemoryEvent('RETAIN', String(value));
    }
  }
}
