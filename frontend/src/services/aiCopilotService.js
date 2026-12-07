import { getAuthApiBaseCandidates } from '../auth/googleAuth';
import plotService from './plotService';
import documentsData from '../data/documents.json';

const LLM_CONFIG_KEY = 'kshetra_ai_llm_config';
let cachedCopilotBase = null;

async function copilotFetch(path, options = {}) {
  const candidates = getAuthApiBaseCandidates();
  const ordered = cachedCopilotBase
    ? [cachedCopilotBase, ...candidates.filter(c => c !== cachedCopilotBase)]
    : candidates;

  let lastErr = null;
  for (const base of ordered) {
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 30000);
      const res = await fetch(`${base}/ai-copilot${path}`, {
        ...options,
        headers: {
          'Content-Type': 'application/json',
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
      lastErr = new Error(errBody.detail || `Request failed (${res.status})`);
    } catch (err) {
      lastErr = err;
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
  async getStatus() {
    try {
      return await copilotFetch('/status', { method: 'GET' });
    } catch {
      return { online: false, activeProvider: 'builtin' };
    }
  },

  async sendMessage({ message, pendingDraft = null, autoExecute = false }) {
    const llmConfig = getStoredLlmConfig();
    const clientContext = collectLiveClientContext();
    const res = await copilotFetch('/chat', {
      method: 'POST',
      body: JSON.stringify({
        message,
        pendingDraft,
        autoExecute,
        clientContext,
        llmConfig: llmConfig?.apiKey ? llmConfig : undefined,
      }),
    });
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
