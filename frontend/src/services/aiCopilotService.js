import { getAuthApiBaseCandidates } from '../auth/googleAuth';
import storage from '../utils/storage';

const LLM_CONFIG_KEY = 'kshetra_ai_llm_config';
let cachedCopilotBase = null;
let currentConversationId = null;

async function copilotFetch(path, options = {}) {
  const candidates = getAuthApiBaseCandidates();
  const ordered = cachedCopilotBase
    ? [cachedCopilotBase, ...candidates.filter(c => c !== cachedCopilotBase)]
    : candidates;

  const token = storage.getToken?.();
  const authHeader = token ? { Authorization: `Bearer ${token}` } : {};

  let lastErr = null;
  for (const base of ordered) {
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 30000);
      const res = await fetch(`${base}/ai-copilot${path}`, {
        ...options,
        headers: {
          'Content-Type': 'application/json',
          ...authHeader,
          ...(options.headers || {}),
        },
        signal: controller.signal,
      });
      clearTimeout(timer);
      if (res.ok) {
        cachedCopilotBase = base;
        return await res.json();
      }
      cachedCopilotBase = base;
      const errBody = await res.json().catch(() => ({}));
      const err = new Error(errBody.detail || `Request failed (${res.status})`);
      err.status = res.status;
      err.body = errBody;
      throw err;
    } catch (err) {
      lastErr = err;
      if (err?.status) {
        throw err;
      }
      if (err?.message && (err.message.includes('Authentication') || err.message.includes('Access denied') || err.message.includes('session'))) {
        throw err;
      }
    }
  }
  throw lastErr || new Error('AI Copilot backend unreachable');
}

export function getStoredLlmConfig() {
  try {
    const raw = localStorage.getItem(LLM_CONFIG_KEY);
    return raw ? JSON.parse(raw) : { provider: 'auto', apiKey: '' };
  } catch {
    return { provider: 'auto', apiKey: '' };
  }
}

export function saveStoredLlmConfig(config) {
  try {
    localStorage.setItem(LLM_CONFIG_KEY, JSON.stringify(config || { provider: 'auto', apiKey: '' }));
  } catch {
    // ignore storage quota errors
  }
}

function persistCreatedProjectLocally(createdResult) {
  try {
    const proj = createdResult?.project;
    if (!proj?.id) return;
    const raw = localStorage.getItem('landos_projects_data');
    const existing = raw ? JSON.parse(raw) : [];
    const filtered = Array.isArray(existing) ? existing.filter(p => p.id !== proj.id) : [];
    localStorage.setItem('landos_projects_data', JSON.stringify([proj, ...filtered]));

    if (createdResult.boundary?.satelliteCoords || proj.satelliteCoordsJson) {
      const satCoords = createdResult.boundary?.satelliteCoords || JSON.parse(proj.satelliteCoordsJson);
      if (Array.isArray(satCoords) && satCoords.length >= 3) {
        localStorage.setItem(`landos_satellite_coords_${proj.id}`, JSON.stringify(satCoords));
      }
    }
    if (createdResult.activeLayoutModel) {
      localStorage.setItem(`landos_satellite_layout_${proj.id}`, JSON.stringify(createdResult.activeLayoutModel));
    }
    window.dispatchEvent(new CustomEvent('landos:projects-updated', { detail: proj }));
  } catch {
    // non-fatal
  }
}

export const aiCopilotService = {
  getConversationId() {
    return currentConversationId;
  },

  resetConversation() {
    const prevId = currentConversationId;
    currentConversationId = null;
    if (prevId && typeof fetch !== 'undefined' && storage.getToken?.()) {
      void copilotFetch('/reset', {
        method: 'POST',
        body: JSON.stringify({ conversationId: prevId }),
      }).catch(() => {});
    }
  },

  async getStatus() {
    try {
      return await copilotFetch('/status', { method: 'GET' });
    } catch {
      return { online: false, activeProvider: 'openai' };
    }
  },

  async sendMessage({ message, conversationId = null, resetConversation = false, workspaceId = null }) {
    const llmConfig = getStoredLlmConfig();
    const res = await copilotFetch('/chat', {
      method: 'POST',
      body: JSON.stringify({
        message,
        conversationId: conversationId || currentConversationId,
        resetConversation,
        workspaceId: workspaceId || undefined,
        llmConfig: llmConfig?.apiKey ? llmConfig : undefined,
      }),
    });
    if (res?.conversationId) {
      currentConversationId = res.conversationId;
    }
    if (res?.createdResult) {
      persistCreatedProjectLocally(res.createdResult);
    }
    return res;
  },

  async startDraft({ prompt = null, fields = null, conversationId = null, workspaceId = null }) {
    const res = await copilotFetch('/drafts', {
      method: 'POST',
      body: JSON.stringify({
        prompt,
        fields,
        conversationId: conversationId || currentConversationId,
        workspaceId: workspaceId || undefined,
      }),
    });
    if (res?.conversation_id) {
      currentConversationId = res.conversation_id;
    }
    return res;
  },

  async getDraft(draftId) {
    return await copilotFetch(`/drafts/${encodeURIComponent(draftId)}`, {
      method: 'GET',
    });
  },

  async updateDraft(draftId, { draftVersion, fields }) {
    return await copilotFetch(`/drafts/${encodeURIComponent(draftId)}`, {
      method: 'PATCH',
      body: JSON.stringify({
        draftVersion,
        fields,
      }),
    });
  },

  async confirmDraft(draftId, { draftVersion, idempotencyKey = null }) {
    const res = await copilotFetch(`/drafts/${encodeURIComponent(draftId)}/confirm`, {
      method: 'POST',
      body: JSON.stringify({
        draftVersion,
        confirm: true,
        idempotencyKey: idempotencyKey || undefined,
      }),
    });
    if (res?.project) {
      persistCreatedProjectLocally({ project: res.project });
    }
    return res;
  },

  async cancelDraft(draftId, reason = null) {
    return await copilotFetch(`/drafts/${encodeURIComponent(draftId)}/cancel`, {
      method: 'POST',
      body: JSON.stringify(reason ? { reason } : {}),
    });
  },

  async parseProjectPrompt(message, pendingDraft = null) {
    const llmConfig = getStoredLlmConfig();
    return await copilotFetch('/parse-project', {
      method: 'POST',
      body: JSON.stringify({
        message,
        pendingDraft,
        llmConfig: llmConfig?.apiKey ? llmConfig : undefined,
      }),
    });
  },

  async createProjectFromSpec({ spec = null, prompt = null }) {
    const res = await copilotFetch('/create-project', {
      method: 'POST',
      body: JSON.stringify({ spec, prompt }),
    });
    if (res) {
      persistCreatedProjectLocally(res);
    }
    return res;
  },
};

export default aiCopilotService;
