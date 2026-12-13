import { getAuthApiBaseCandidates } from '../auth/googleAuth';
import { isMockOrMalformedToken, setSessionNotice } from '../auth/authService';
import storage from '../utils/storage';

const LLM_CONFIG_KEY = 'kshetra_ai_llm_config';
let cachedCopilotBase = null;
let currentConversationId = null;

if (typeof window !== 'undefined') {
  window.addEventListener('kshetra:logout', () => {
    currentConversationId = null;
  });
}

function createTypedError(message, { status = 0, code = 'UNKNOWN_ERROR', body = null } = {}) {
  const err = new Error(message);
  err.status = status;
  err.code = code;
  err.body = body;
  return err;
}

function extractFastApiDetail(errBody, fallback) {
  const detail = errBody?.detail;
  if (!detail) return fallback;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        const loc = Array.isArray(item?.loc) ? item.loc.slice(1).join('.') : '';
        return loc ? `${loc}: ${item.msg}` : item?.msg || JSON.stringify(item);
      })
      .join('; ');
  }
  return typeof detail === 'object' ? JSON.stringify(detail) : String(detail);
}

function classifyHttpError(status, errBody) {
  const detail = extractFastApiDetail(errBody, `Request failed (${status})`);
  if (status === 401) {
    storage.clearSession();
    setSessionNotice('Your session has expired or is invalid. Please sign in again.');
    if (typeof window !== 'undefined') {
      window.dispatchEvent(
        new CustomEvent('kshetra:auth-invalid', {
          detail: { reason: detail || 'Session expired. Please sign in again.' },
        })
      );
    }
    return createTypedError(detail, { status: 401, code: 'UNAUTHORIZED', body: errBody });
  }
  if (status === 403) {
    return createTypedError(detail, { status: 403, code: 'FORBIDDEN', body: errBody });
  }
  if (status === 422) {
    return createTypedError(detail, { status: 422, code: 'VALIDATION_ERROR', body: errBody });
  }
  if (status === 429) {
    return createTypedError(detail, { status: 429, code: 'RATE_LIMITED', body: errBody });
  }
  if (status >= 500) {
    return createTypedError(detail, { status, code: 'SERVER_ERROR', body: errBody });
  }
  return createTypedError(detail, { status, code: 'HTTP_ERROR', body: errBody });
}

export async function copilotFetch(path, options = {}, { requireAuth = true, isFormData = false, timeoutMs = 30000 } = {}) {
  const token = storage.getToken?.();

  if (requireAuth) {
    if (!token) {
      throw createTypedError('Authentication required. Please sign in to use Kshetra AI.', {
        status: 401,
        code: 'AUTH_REQUIRED',
      });
    }
    if (isMockOrMalformedToken(token)) {
      storage.clearSession();
      setSessionNotice('Your previous local session token is invalid. Please sign in again.');
      if (typeof window !== 'undefined') {
        window.dispatchEvent(
          new CustomEvent('kshetra:auth-invalid', {
            detail: { reason: 'Stale or malformed session token cleared. Please sign in again.' },
          })
        );
      }
      throw createTypedError('Your session token is invalid or expired. Please sign in again.', {
        status: 401,
        code: 'AUTH_INVALID_TOKEN',
      });
    }
  }

  const candidates = getAuthApiBaseCandidates();
  const ordered = cachedCopilotBase
    ? [cachedCopilotBase, ...candidates.filter((c) => c !== cachedCopilotBase)]
    : candidates;

  const authHeader = token ? { Authorization: `Bearer ${token}` } : {};
  const baseHeaders = isFormData ? {} : { 'Content-Type': 'application/json' };

  let lastErr = null;
  for (const base of ordered) {
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      const res = await fetch(`${base}/ai-copilot${path}`, {
        ...options,
        headers: {
          ...baseHeaders,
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
      throw classifyHttpError(res.status, errBody);
    } catch (err) {
      lastErr = err;
      if (err?.status) {
        throw err;
      }
      if (
        err?.message &&
        (err.message.includes('Authentication') ||
          err.message.includes('Access denied') ||
          err.message.includes('session'))
      ) {
        throw err;
      }
    }
  }

  const isTimeout = lastErr?.name === 'AbortError';
  throw createTypedError(
    isTimeout
      ? 'Request to Kshetra AI backend timed out. Please try again.'
      : lastErr?.message || 'Could not reach Kshetra AI backend.',
    {
      status: 0,
      code: isTimeout ? 'TIMEOUT' : 'NETWORK_ERROR',
    }
  );
}

export function formatCopilotErrorMessage(err) {
  if (!err) return 'Unknown error occurred.';
  const code = err.code;
  const status = err.status;
  const msg = err.message || 'Unknown error';

  if (status === 401 || code === 'UNAUTHORIZED' || code === 'AUTH_REQUIRED' || code === 'AUTH_INVALID_TOKEN') {
    return `Authentication required (401): ${msg}`;
  }
  if (status === 403 || code === 'FORBIDDEN') {
    return `Permission denied (403): ${msg}`;
  }
  if (status === 422 || code === 'VALIDATION_ERROR') {
    return `Invalid request (422): ${msg}`;
  }
  if (status === 429 || code === 'RATE_LIMITED') {
    return `Rate limit exceeded (429): ${msg}`;
  }
  if (code === 'LLM_NOT_CONFIGURED') {
    return `AI provider not configured: ${msg}`;
  }
  if ((status && status >= 500) || code === 'SERVER_ERROR') {
    return `Backend service error (${status || 500}): ${msg}`;
  }
  if (status === 0 || code === 'NETWORK_ERROR' || code === 'TIMEOUT') {
    return `Backend unreachable: ${msg} Make sure the FastAPI backend is running on port 8000.`;
  }
  return msg;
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
    const filtered = Array.isArray(existing) ? existing.filter((p) => p.id !== proj.id) : [];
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
    const token = storage.getToken?.();
    if (prevId && typeof fetch !== 'undefined' && token && !isMockOrMalformedToken(token)) {
      void copilotFetch('/reset', {
        method: 'POST',
        body: JSON.stringify({ conversationId: prevId }),
      }).catch(() => {});
    }
  },

  async getStatus() {
    try {
      return await copilotFetch('/status', { method: 'GET' }, { requireAuth: false });
    } catch (err) {
      return {
        online: false,
        activeProvider: 'openai',
        providerAvailable: false,
        error: err?.message || 'Backend unreachable',
      };
    }
  },

  async sendMessage({ message, conversationId = null, resetConversation = false, workspaceId = null }) {
    const llmConfig = getStoredLlmConfig();
    const shouldIncludeLlmConfig = Boolean(
      llmConfig && ((llmConfig.apiKey && llmConfig.apiKey.trim()) || llmConfig.provider === 'builtin')
    );
    const res = await copilotFetch('/chat', {
      method: 'POST',
      body: JSON.stringify({
        message,
        conversationId: conversationId || currentConversationId,
        resetConversation,
        workspaceId: workspaceId || undefined,
        llmConfig: shouldIncludeLlmConfig ? llmConfig : undefined,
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
    return await copilotFetch(
      '/parse-project',
      {
        method: 'POST',
        body: JSON.stringify({
          message,
          pendingDraft,
          llmConfig: llmConfig?.apiKey ? llmConfig : undefined,
        }),
      },
      { requireAuth: false }
    );
  },

  async createProjectFromSpec({ spec = null, prompt = null }) {
    const res = await copilotFetch(
      '/create-project',
      {
        method: 'POST',
        body: JSON.stringify({ spec, prompt }),
      },
      { requireAuth: false }
    );
    if (res) {
      persistCreatedProjectLocally(res);
    }
    return res;
  },

  // ─── Phase 4: Land-Plan Upload, OCR, Validation & Corrections ───

  async uploadLandPlan({
    file,
    conversationId = null,
    workspaceId = null,
    projectId = null,
    scaleHint = null,
    processSync = false,
  }) {
    const formData = new FormData();
    formData.append('file', file);
    if (conversationId || currentConversationId) {
      formData.append('conversationId', conversationId || currentConversationId);
    }
    if (workspaceId) formData.append('workspaceId', workspaceId);
    if (projectId) formData.append('projectId', projectId);
    if (scaleHint) formData.append('scaleHint', scaleHint);
    if (processSync) formData.append('processSync', 'true');

    const res = await copilotFetch(
      '/land-plans/upload',
      { method: 'POST', body: formData },
      { requireAuth: true, isFormData: true, timeoutMs: 60000 }
    );
    if (res?.conversationId) {
      currentConversationId = res.conversationId;
    }
    return res;
  },

  async listLandPlanJobs(conversationId = null) {
    const query = conversationId ? `?conversationId=${encodeURIComponent(conversationId)}` : '';
    return await copilotFetch(`/land-plans${query}`, { method: 'GET' });
  },

  async getLandPlanJob(jobId) {
    return await copilotFetch(`/land-plans/${encodeURIComponent(jobId)}`, { method: 'GET' });
  },

  async applyLandPlanCorrections(jobId, { expectedRevision = null, corrections }) {
    return await copilotFetch(`/land-plans/${encodeURIComponent(jobId)}/corrections`, {
      method: 'POST',
      body: JSON.stringify({
        expectedRevision: expectedRevision || undefined,
        corrections,
      }),
    });
  },

  async retryLandPlanJob(jobId, { fromStage = null, processSync = false } = {}) {
    const q = processSync ? '?processSync=true' : '';
    return await copilotFetch(`/land-plans/${encodeURIComponent(jobId)}/retry${q}`, {
      method: 'POST',
      body: JSON.stringify(fromStage ? { fromStage } : {}),
    });
  },

  async cancelLandPlanJob(jobId, reason = null) {
    return await copilotFetch(`/land-plans/${encodeURIComponent(jobId)}/cancel`, {
      method: 'POST',
      body: JSON.stringify(reason ? { reason } : {}),
    });
  },

  async completeLandPlanJob(jobId) {
    return await copilotFetch(`/land-plans/${encodeURIComponent(jobId)}/complete`, {
      method: 'POST',
    });
  },

  // ─── Phase 5: Autonomous Layout Generation, Revisions & Approval ───

  async generateAutonomousLayout({
    projectId = null,
    projectIdentifier = null,
    conversationId = null,
    landPlanJobId = null,
    prompt = null,
    requirements = null,
  }) {
    const res = await copilotFetch(
      '/layouts/generate',
      {
        method: 'POST',
        body: JSON.stringify({
          projectId: projectId || undefined,
          projectIdentifier: projectIdentifier || undefined,
          conversationId: conversationId || currentConversationId || undefined,
          landPlanJobId: landPlanJobId || undefined,
          prompt: prompt || undefined,
          requirements: requirements || undefined,
        }),
      },
      { timeoutMs: 60000 }
    );
    if (res?.conversationId) {
      currentConversationId = res.conversationId;
    }
    return res;
  },

  async getAutonomousLayout(layoutId, revision = null) {
    const q = revision ? `?revision=${encodeURIComponent(revision)}` : '';
    return await copilotFetch(`/layouts/${encodeURIComponent(layoutId)}${q}`, { method: 'GET' });
  },

  async listProjectAutonomousLayouts(projectId) {
    return await copilotFetch(`/layouts/project/${encodeURIComponent(projectId)}`, { method: 'GET' });
  },

  async selectLayoutAlternative(layoutId, { alternativeId, revision = null }) {
    return await copilotFetch(`/layouts/${encodeURIComponent(layoutId)}/select-alternative`, {
      method: 'POST',
      body: JSON.stringify({
        alternativeId,
        revision: revision || undefined,
      }),
    });
  },

  async modifyAutonomousLayout(layoutId, { prompt = null, expectedRevision = null, requirements = null }) {
    return await copilotFetch(
      `/layouts/${encodeURIComponent(layoutId)}/modify`,
      {
        method: 'POST',
        body: JSON.stringify({
          prompt: prompt || undefined,
          expectedRevision: expectedRevision || undefined,
          requirements: requirements || undefined,
        }),
      },
      { timeoutMs: 60000 }
    );
  },

  async approveAutonomousLayout(
    layoutId,
    { revision, alternativeId, idempotencyKey = null, syncPlotsToInventory = false }
  ) {
    return await copilotFetch(`/layouts/${encodeURIComponent(layoutId)}/approve`, {
      method: 'POST',
      body: JSON.stringify({
        revision,
        alternativeId,
        confirm: true,
        idempotencyKey: idempotencyKey || undefined,
        syncPlotsToInventory: Boolean(syncPlotsToInventory),
      }),
    });
  },

  async rejectAutonomousLayout(layoutId, { revision, reason = null }) {
    return await copilotFetch(`/layouts/${encodeURIComponent(layoutId)}/reject`, {
      method: 'POST',
      body: JSON.stringify({
        revision,
        reason: reason || undefined,
      }),
    });
  },
};

export default aiCopilotService;
