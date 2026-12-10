import { getAuthApiBaseCandidates } from '../auth/googleAuth';
import plotService from './plotService';
import documentsData from '../data/documents.json';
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
      const errBody = await res.json().catch(() => ({}));
      const err = new Error(errBody.detail || `Request failed (${res.status})`);
      if (res.status === 401 || res.status === 403) {
        throw err;
      }
      lastErr = err;
    } catch (err) {
      lastErr = err;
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

function collectLiveClientContext() {
  try {
    const customers = plotService.getAllCustomers?.() || [];
    const payments = plotService.getAllPayments?.() || [];
    const brokers = plotService.getAllBrokers?.() || [];
    let plots = [];
    let projects = [];
    try {
      const rawPlots = localStorage.getItem('landos_plots_data');
      if (rawPlots) plots = JSON.parse(rawPlots);
    } catch {}
    try {
      const rawProj = localStorage.getItem('landos_projects_data');
      if (rawProj) projects = JSON.parse(rawProj);
    } catch {}
    return {
      customers,
      payments,
      brokers,
      plots,
      projects,
      documents: documentsData || [],
    };
  } catch {
    return {};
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
  resetConversation() {
    currentConversationId = null;
  },

  async getStatus() {
    try {
      return await copilotFetch('/status', { method: 'GET' });
    } catch {
      return { online: false, activeProvider: 'openai' };
    }
  },

  async sendMessage({ message, pendingDraft = null, autoExecute = false, conversationId = null }) {
    const llmConfig = getStoredLlmConfig();
    const res = await copilotFetch('/chat', {
      method: 'POST',
      body: JSON.stringify({
        message,
        conversationId: conversationId || currentConversationId,
        pendingDraft,
        autoExecute,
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
