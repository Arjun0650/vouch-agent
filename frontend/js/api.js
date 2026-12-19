/* Thin API client. All dashboard data comes from the FastAPI backend. */
async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(path, options);
  } catch (error) {
    throw new Error(`Cannot reach the backend at ${window.location.origin}. Start the server first.`);
  }
  let data = null;
  const contentType = response.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    try { data = await response.json(); } catch (_) { data = null; }
  } else {
    data = await response.text();
  }
  if (!response.ok) {
    const detail = (data && data.detail) || (typeof data === 'string' ? data : '') || `Request failed with status ${response.status}`;
    const error = new Error(String(detail));
    error.status = response.status;
    throw error;
  }
  return data;
}

const jsonPost = (body) => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
});

export const api = {
  health: () => request('/health'),
  stats: () => request('/stats'),
  settings: () => request('/settings'),
  datasets: () => request('/datasets'),
  dataset: (id) => request(`/datasets/${id}`),
  preview: (id, limit = 100) => request(`/datasets/${id}/preview?limit=${limit}`),
  profile: (id) => request(`/datasets/${id}/profile`),
  upload: (formData) => request('/datasets/upload', { method: 'POST', body: formData }),
  deleteDataset: (id) => request(`/datasets/${id}`, { method: 'DELETE' }),
  history: () => request('/history'),
  conversation: (id) => request(`/history/${id}`),
  deleteConversation: (id) => request(`/history/${id}`, { method: 'DELETE' }),
  memories: () => request('/memories'),
  chat: (message, datasetId, conversationId) =>
    request('/agent/chat', jsonPost({
      message,
      dataset_id: datasetId ?? null,
      conversation_id: conversationId ?? null,
    })),
};
