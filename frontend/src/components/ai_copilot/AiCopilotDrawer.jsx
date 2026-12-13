import React, { useState, useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Sparkles, X, Send, CheckCircle2, ArrowRight,
  Settings2, Trash2, Loader2, AlertCircle, Paperclip, Upload
} from 'lucide-react';
import aiCopilotService, {
  formatCopilotErrorMessage,
  getStoredLlmConfig,
  saveStoredLlmConfig,
} from '../../services/aiCopilotService';
import { formatCurrency } from '../../utils/formatters';
import ProjectDraftCard from './ProjectDraftCard';
import LandPlanReviewCard from './LandPlanReviewCard';
import LayoutGenerationCard from './LayoutGenerationCard';

const QUICK_PROMPTS = [
  {
    label: 'Draft Nagpur project',
    prompt: 'Create a residential project called Green Valley in Nagpur with 5 acres of land and 120 plots',
  },
  {
    label: 'Generate 2D layout',
    prompt: 'I want to generate a residential layout for this land. Use the uploaded boundary, apply the applicable planning norms, create plots with internal roads, and show me the layout.',
  },
  {
    label: 'List all my projects',
    prompt: 'Show all my projects and plot inventory summary',
  },
  {
    label: 'Check if plot P-01 is sold',
    prompt: 'Is plot P-01 sold? Show full plot and buyer details',
  },
  {
    label: 'Customer Rajesh Sharma',
    prompt: 'Tell me all customer details for Rajesh Sharma',
  },
  {
    label: 'Pending payments',
    prompt: 'Which customers have pending payments? Sort by highest pending amount',
  },
  {
    label: 'Broker leaderboard',
    prompt: 'Compare broker performance by actual collected amount',
  },
];

function renderFormattedText(text) {
  if (!text) return null;
  const lines = String(text).split('\n');
  return lines.map((line, idx) => {
    const parts = line.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
    return (
      <div key={idx} style={{ marginBottom: idx < lines.length - 1 ? '4px' : 0, lineHeight: 1.5 }}>
        {parts.map((part, pIdx) => {
          if (part.startsWith('**') && part.endsWith('**')) {
            return <strong key={pIdx} style={{ fontWeight: 700, color: 'var(--df-text)' }}>{part.slice(2, -2)}</strong>;
          }
          if (part.startsWith('`') && part.endsWith('`')) {
            return (
              <code
                key={pIdx}
                style={{
                  fontSize: '0.88em',
                  padding: '1px 5px',
                  borderRadius: '4px',
                  background: 'var(--df-bg)',
                  border: '1px solid var(--df-border)',
                  fontFamily: 'var(--font-mono)',
                }}
              >
                {part.slice(1, -1)}
              </code>
            );
          }
          return <span key={pIdx}>{part}</span>;
        })}
      </div>
    );
  });
}

function StatusPill({ status }) {
  const s = (status || '').toUpperCase();
  const isSold = s === 'SOLD' || s === 'BOOKED';
  const isAvail = s === 'AVAILABLE';
  const isRes = s === 'RESERVED';
  const bg = isSold
    ? 'rgba(239, 68, 68, 0.14)'
    : isAvail
    ? 'rgba(34, 197, 94, 0.14)'
    : isRes
    ? 'rgba(245, 158, 11, 0.14)'
    : 'var(--df-bg)';
  const color = isSold ? '#ef4444' : isAvail ? '#16a34a' : isRes ? '#d97706' : 'var(--df-text-muted)';
  return (
    <span style={{
      fontSize: '10px',
      fontWeight: 800,
      textTransform: 'uppercase',
      padding: '2px 7px',
      borderRadius: '999px',
      background: bg,
      color,
      border: `1px solid ${color}33`,
      letterSpacing: '0.04em',
    }}>
      {status}
    </span>
  );
}

export default function AiCopilotDrawer({ isOpen, onClose }) {
  const navigate = useNavigate();
  const scrollRef = useRef(null);
  const fileInputRef = useRef(null);
  const pollTimerRef = useRef(null);

  const [messages, setMessages] = useState([
    {
      id: 'welcome',
      role: 'assistant',
      text:
        "Hi! I'm **Kshetra AI Copilot**.\n" +
        "Describe a new real-estate project in plain text and I will extract a validated project draft, ask targeted questions for any missing required fields, let you edit & review the draft here, and create the real project only after you explicitly confirm.\n\n" +
        "You can also **upload a land-plan PDF or image** for OCR, boundary extraction, and geometry validation, or ask me anything about your **projects, plot availability/sold status, customers, payments, brokers, or documents**.",
    },
  ]);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [activeDraft, setActiveDraft] = useState(null);
  const [draftBusyAction, setDraftBusyAction] = useState(null);
  const [draftActionError, setDraftActionError] = useState(null);
  const [landPlanBusyAction, setLandPlanBusyAction] = useState(null);
  const [landPlanError, setLandPlanError] = useState(null);
  const [layoutBusyAction, setLayoutBusyAction] = useState(null);
  const [layoutError, setLayoutError] = useState(null);
  const [statusInfo, setStatusInfo] = useState({ activeProvider: 'builtin' });
  const [showLlmSettings, setShowLlmSettings] = useState(false);
  const [llmConfig, setLlmConfig] = useState(() => getStoredLlmConfig());

  useEffect(() => {
    return () => {
      if (pollTimerRef.current) {
        clearTimeout(pollTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (isOpen) {
      aiCopilotService.getStatus().then(setStatusInfo).catch(() => {});
    }
  }, [isOpen]);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages, loading]);

  const handleSend = async (overrideText = null) => {
    const textToSend = (overrideText ?? input).trim();
    if (!textToSend || loading) return;

    const userMsg = { id: `u_${Date.now()}`, role: 'user', text: textToSend };
    setMessages(prev => [...prev, userMsg]);
    if (overrideText === null) setInput('');
    setLoading(true);

    try {
      const res = await aiCopilotService.sendMessage({
        message: textToSend,
      });

      if (res?.draft) {
        setActiveDraft(res.draft);
        setDraftActionError(null);
      }

      if (res?.landPlanJob) {
        setLandPlanError(null);
      }

      if (res?.generatedLayout) {
        setLayoutError(null);
      }

      const mergedData = res.data
        ? {
            ...res.data,
            sources: res.data.sources || res.sources || [],
            metrics: res.data.metrics || res.metrics || {},
            warnings: res.data.warnings || res.warnings || [],
            calculationDetails: res.data.calculationDetails || res.calculation_details || [],
          }
        : null;

      const botMsg = {
        id: `a_${Date.now()}`,
        role: 'assistant',
        text: res.reply || 'Done.',
        intent: res.intent,
        action: res.action,
        conversationId: res.conversationId || null,
        draft: res.draft || null,
        landPlanJob: res.landPlanJob || null,
        generatedLayout: res.generatedLayout || null,
        createdResult: res.createdResult || null,
        data: mergedData,
      };
      setMessages(prev => [...prev, botMsg]);
    } catch (err) {
      const errorCode = err?.code || (err?.status === 401 ? 'UNAUTHORIZED' : null);
      setMessages(prev => [
        ...prev,
        {
          id: `err_${Date.now()}`,
          role: 'assistant',
          isError: true,
          errorCode,
          errorStatus: err?.status,
          text: formatCopilotErrorMessage(err),
        },
      ]);
    } finally {
      setLoading(false);
    }
  };

  const handleSaveDraftEdits = async (draftId, draftVersion, updatedFields) => {
    if (draftBusyAction) return;
    setDraftBusyAction('saving');
    setDraftActionError(null);
    try {
      const updated = await aiCopilotService.updateDraft(draftId, {
        draftVersion,
        fields: updatedFields,
      });
      setActiveDraft(updated);
      setMessages(prev =>
        prev.map(m => (m.draft?.draft_id === draftId ? { ...m, draft: updated } : m))
      );
    } catch (err) {
      setDraftActionError(err.message || 'Failed to save draft changes.');
    } finally {
      setDraftBusyAction(null);
    }
  };

  const handleConfirmDraft = async (draftId, draftVersion) => {
    if (draftBusyAction) return;
    setDraftBusyAction('confirming');
    setDraftActionError(null);
    try {
      const res = await aiCopilotService.confirmDraft(draftId, {
        draftVersion,
        idempotencyKey: `ui_${draftId}_v${draftVersion}`,
      });
      if (res?.draft) {
        setActiveDraft(res.draft);
        setMessages(prev =>
          prev.map(m => (m.draft?.draft_id === draftId ? { ...m, draft: res.draft } : m))
        );
      }
      const proj = res?.project;
      if (proj) {
        setMessages(prev => [
          ...prev,
          {
            id: `created_${Date.now()}`,
            role: 'assistant',
            text:
              `Created project **${proj.name}** (${proj.location}) in your workspace` +
              (proj.totalArea ? ` · ${proj.totalArea}.` : '.'),
            createdResult: { project: proj },
          },
        ]);
      }
    } catch (err) {
      setDraftActionError(err.message || 'Project confirmation failed.');
    } finally {
      setDraftBusyAction(null);
    }
  };

  const handleCancelDraft = async (draftId) => {
    if (draftBusyAction) return;
    setDraftBusyAction('cancelling');
    setDraftActionError(null);
    try {
      const cancelled = await aiCopilotService.cancelDraft(draftId, 'Cancelled by user in ASK AI drawer');
      setActiveDraft(cancelled);
      setMessages(prev => [
        ...prev.map(m => (m.draft?.draft_id === draftId ? { ...m, draft: cancelled } : m)),
        {
          id: `cancelled_${Date.now()}`,
          role: 'assistant',
          text: `Project draft \`${draftId}\` has been cancelled.`,
        },
      ]);
    } catch (err) {
      setDraftActionError(err.message || 'Failed to cancel draft.');
    } finally {
      setDraftBusyAction(null);
    }
  };

  const updateLandPlanMessageJob = (updatedJob) => {
    if (!updatedJob?.jobId) return;
    setMessages(prev =>
      prev.map(m => (m.landPlanJob?.jobId === updatedJob.jobId ? { ...m, landPlanJob: updatedJob } : m))
    );
  };

  const pollLandPlanJob = (jobId, attempts = 0) => {
    if (attempts > 40) return;
    if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
    pollTimerRef.current = setTimeout(async () => {
      try {
        const latest = await aiCopilotService.getLandPlanJob(jobId);
        updateLandPlanMessageJob(latest);
        const terminal = new Set(['awaiting_review', 'completed', 'failed', 'cancelled']);
        if (!terminal.has(latest?.status)) {
          pollLandPlanJob(jobId, attempts + 1);
        }
      } catch {
        // stop polling cleanly on error
      }
    }, 800);
  };

  const handleLandPlanFileChange = async (event) => {
    const file = event.target.files?.[0];
    if (event.target) event.target.value = '';
    if (!file || loading) return;

    setLandPlanError(null);
    setMessages(prev => [
      ...prev,
      { id: `u_${Date.now()}`, role: 'user', text: `Uploaded land plan: ${file.name}` },
    ]);
    setLoading(true);
    try {
      const job = await aiCopilotService.uploadLandPlan({ file });
      const isDone = new Set(['awaiting_review', 'completed', 'failed', 'cancelled']).has(job?.status);
      setMessages(prev => [
        ...prev,
        {
          id: `lp_${Date.now()}`,
          role: 'assistant',
          text: isDone
            ? `Processed **${file.name}**. Review the extracted metadata, boundary geometry, and validation results below.`
            : `Your file **${file.name}** has been received. I'm extracting its text, metadata, and boundary geometry.`,
          landPlanJob: job,
        },
      ]);
      if (!isDone && job?.jobId) {
        pollLandPlanJob(job.jobId);
      }
    } catch (err) {
      setMessages(prev => [
        ...prev,
        {
          id: `err_${Date.now()}`,
          role: 'assistant',
          isError: true,
          errorCode: err?.code,
          errorStatus: err?.status,
          text: formatCopilotErrorMessage(err),
        },
      ]);
    } finally {
      setLoading(false);
    }
  };

  const handleApplyLandPlanCorrections = async (jobId, expectedRevision, corrections) => {
    if (landPlanBusyAction) return;
    setLandPlanBusyAction('saving');
    setLandPlanError(null);
    try {
      const updated = await aiCopilotService.applyLandPlanCorrections(jobId, {
        expectedRevision,
        corrections,
      });
      updateLandPlanMessageJob(updated);
    } catch (err) {
      setLandPlanError(formatCopilotErrorMessage(err));
    } finally {
      setLandPlanBusyAction(null);
    }
  };

  const handleRetryLandPlan = async (jobId) => {
    if (landPlanBusyAction) return;
    setLandPlanBusyAction('retrying');
    setLandPlanError(null);
    try {
      const retried = await aiCopilotService.retryLandPlanJob(jobId);
      updateLandPlanMessageJob(retried);
      const isDone = new Set(['awaiting_review', 'completed', 'failed', 'cancelled']).has(retried?.status);
      if (!isDone) {
        pollLandPlanJob(jobId);
      }
    } catch (err) {
      setLandPlanError(formatCopilotErrorMessage(err));
    } finally {
      setLandPlanBusyAction(null);
    }
  };

  const handleCancelLandPlan = async (jobId) => {
    if (landPlanBusyAction) return;
    setLandPlanBusyAction('cancelling');
    setLandPlanError(null);
    try {
      const cancelled = await aiCopilotService.cancelLandPlanJob(jobId, 'Cancelled by user in ASK AI drawer');
      updateLandPlanMessageJob(cancelled);
    } catch (err) {
      setLandPlanError(formatCopilotErrorMessage(err));
    } finally {
      setLandPlanBusyAction(null);
    }
  };

  const handleCompleteLandPlan = async (jobId) => {
    if (landPlanBusyAction) return;
    setLandPlanBusyAction('completing');
    setLandPlanError(null);
    try {
      const completed = await aiCopilotService.completeLandPlanJob(jobId);
      updateLandPlanMessageJob(completed);
    } catch (err) {
      setLandPlanError(formatCopilotErrorMessage(err));
    } finally {
      setLandPlanBusyAction(null);
    }
  };

  const updateGeneratedLayoutMessage = (updatedLayout) => {
    if (!updatedLayout?.layoutId) return;
    setMessages((prev) =>
      prev.map((m) =>
        m.generatedLayout?.layoutId === updatedLayout.layoutId
          ? { ...m, generatedLayout: updatedLayout }
          : m
      )
    );
  };

  const handleSelectLayoutAlternative = async (layoutId, alternativeId, revision) => {
    if (layoutBusyAction) return;
    setLayoutBusyAction('selecting');
    setLayoutError(null);
    try {
      const updated = await aiCopilotService.selectLayoutAlternative(layoutId, {
        alternativeId,
        revision,
      });
      updateGeneratedLayoutMessage(updated);
    } catch (err) {
      setLayoutError(formatCopilotErrorMessage(err));
    } finally {
      setLayoutBusyAction(null);
    }
  };

  const handleModifyLayout = async (layoutId, prompt, expectedRevision) => {
    if (layoutBusyAction) return;
    setLayoutBusyAction('modifying');
    setLayoutError(null);
    try {
      const updated = await aiCopilotService.modifyAutonomousLayout(layoutId, {
        prompt,
        expectedRevision,
      });
      updateGeneratedLayoutMessage(updated);
    } catch (err) {
      setLayoutError(formatCopilotErrorMessage(err));
    } finally {
      setLayoutBusyAction(null);
    }
  };

  const handleInspectLayoutRevision = async (layoutId, revision) => {
    if (layoutBusyAction) return;
    setLayoutBusyAction('inspecting');
    setLayoutError(null);
    try {
      const inspected = await aiCopilotService.getAutonomousLayout(layoutId, revision);
      updateGeneratedLayoutMessage(inspected);
    } catch (err) {
      setLayoutError(formatCopilotErrorMessage(err));
    } finally {
      setLayoutBusyAction(null);
    }
  };

  const handleApproveLayout = async (layoutId, revision, alternativeId, syncPlotsToInventory) => {
    if (layoutBusyAction) return;
    setLayoutBusyAction('approving');
    setLayoutError(null);
    try {
      const res = await aiCopilotService.approveAutonomousLayout(layoutId, {
        revision,
        alternativeId,
        idempotencyKey: `ui_${layoutId}_v${revision}_${alternativeId}`,
        syncPlotsToInventory,
      });
      if (res?.layout) {
        updateGeneratedLayoutMessage(res.layout);
      }
      setMessages((prev) => [
        ...prev,
        {
          id: `lyt_approved_${Date.now()}`,
          role: 'assistant',
          text: `Layout \`${layoutId}\` revision **v${revision}** (${alternativeId}) has been explicitly approved.` +
            (res?.materializedPlotsCount ? ` Synced ${res.materializedPlotsCount} plots to project inventory.` : ''),
        },
      ]);
    } catch (err) {
      setLayoutError(formatCopilotErrorMessage(err));
    } finally {
      setLayoutBusyAction(null);
    }
  };

  const handleRejectLayout = async (layoutId, revision) => {
    if (layoutBusyAction) return;
    setLayoutBusyAction('rejecting');
    setLayoutError(null);
    try {
      const rejected = await aiCopilotService.rejectAutonomousLayout(layoutId, {
        revision,
        reason: 'Rejected by user in ASK AI drawer',
      });
      updateGeneratedLayoutMessage(rejected);
    } catch (err) {
      setLayoutError(formatCopilotErrorMessage(err));
    } finally {
      setLayoutBusyAction(null);
    }
  };

  const handleClearChat = () => {
    if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
    setActiveDraft(null);
    setDraftActionError(null);
    setLandPlanError(null);
    setLayoutError(null);
    aiCopilotService.resetConversation();
    setMessages([
      {
        id: `welcome_${Date.now()}`,
        role: 'assistant',
        text: "Chat cleared. Describe a new project to start a draft, or ask any question about your ERP!",
      },
    ]);
  };

  if (!isOpen) return null;

  return (
    <>
      {/* Mobile-only dimmed backdrop */}
      <div className="ai-copilot-mobile-backdrop" onClick={onClose} />

      {/* Docked Right-Hand Side Kshetra AI Copilot Panel */}
      <aside className="ai-copilot-docked-panel" aria-label="Kshetra AI Copilot">
        {/* Header — Kshetra Crimson Red Signature Accent */}
        <div style={{
          padding: '12px 14px',
          borderBottom: '1px solid var(--df-border)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          background: 'linear-gradient(135deg, var(--color-primary) 0%, var(--color-primary-dark) 100%)',
          color: '#ffffff',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '9px' }}>
            <div style={{
              width: '30px',
              height: '30px',
              borderRadius: '8px',
              background: 'rgba(255, 255, 255, 0.16)',
              border: '1px solid rgba(255, 255, 255, 0.25)',
              color: '#ffffff',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              flexShrink: 0,
            }}>
              <Sparkles style={{ width: '15px', height: '15px' }} />
            </div>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                <span style={{ fontSize: '13.5px', fontWeight: 800, color: '#ffffff', letterSpacing: '-0.01em' }}>
                  Kshetra AI Copilot
                </span>
                <span style={{
                  fontSize: '9.5px',
                  fontWeight: 700,
                  padding: '2px 6px',
                  borderRadius: '999px',
                  background: 'rgba(255, 255, 255, 0.18)',
                  color: '#ffffff',
                  border: '1px solid rgba(255, 255, 255, 0.28)',
                  textTransform: 'uppercase',
                }}>
                  {llmConfig?.apiKey ? llmConfig.provider : statusInfo.activeProvider || 'Domain AI'}
                </span>
              </div>
              <div style={{ fontSize: '10.5px', color: 'rgba(255, 255, 255, 0.85)' }}>
                Create projects & query plots, customers, CRM
              </div>
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
            <button
              onClick={() => setShowLlmSettings(v => !v)}
              title="Optional LLM API Key Settings"
              style={{
                width: '28px', height: '28px', borderRadius: '6px',
                border: '1px solid rgba(255, 255, 255, 0.25)', background: 'rgba(255, 255, 255, 0.12)',
                color: '#ffffff', cursor: 'pointer',
                display: 'flex', alignItems: 'center', justifyContent: 'center',
              }}
            >
              <Settings2 style={{ width: '13px', height: '13px' }} />
            </button>
            <button
              onClick={handleClearChat}
              title="Clear conversation"
              style={{
                width: '28px', height: '28px', borderRadius: '6px',
                border: '1px solid rgba(255, 255, 255, 0.25)', background: 'rgba(255, 255, 255, 0.12)',
                color: '#ffffff', cursor: 'pointer',
                display: 'flex', alignItems: 'center', justifyContent: 'center',
              }}
            >
              <Trash2 style={{ width: '13px', height: '13px' }} />
            </button>
            <button
              onClick={onClose}
              aria-label="Hide AI Copilot"
              title="Collapse AI Copilot"
              style={{
                width: '28px', height: '28px', borderRadius: '6px',
                border: '1px solid rgba(255, 255, 255, 0.25)', background: 'rgba(255, 255, 255, 0.12)',
                color: '#ffffff', cursor: 'pointer',
                display: 'flex', alignItems: 'center', justifyContent: 'center',
              }}
            >
              <X style={{ width: '14px', height: '14px' }} />
            </button>
          </div>
        </div>

        {/* Optional External LLM Settings Collapsible */}
        {showLlmSettings && (
          <div style={{
            padding: '12px 16px',
            borderBottom: '1px solid var(--df-border)',
            background: 'var(--df-bg)',
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
          }}>
            <div style={{ fontSize: '11px', fontWeight: 700, color: 'var(--df-text)' }}>
              Optional LLM Provider (Built-in Kshetra AI works even without a key)
            </div>
            <div style={{ display: 'flex', gap: '8px' }}>
              <select
                value={llmConfig.provider || 'auto'}
                onChange={e => {
                  const next = { ...llmConfig, provider: e.target.value };
                  setLlmConfig(next);
                  saveStoredLlmConfig(next);
                }}
                style={{
                  height: '32px', padding: '0 8px', borderRadius: '6px',
                  border: '1px solid var(--df-border)', background: 'var(--df-card-bg)',
                  color: 'var(--df-text)', fontSize: '12px',
                }}
              >
                <option value="auto">Auto (Built-in / Env)</option>
                <option value="gemini">Google Gemini</option>
                <option value="openai">OpenAI</option>
                <option value="builtin">Built-in Kshetra AI Only</option>
              </select>
              <input
                type="password"
                placeholder="Optional Gemini / OpenAI API Key"
                value={llmConfig.apiKey || ''}
                onChange={e => {
                  const next = { ...llmConfig, apiKey: e.target.value };
                  setLlmConfig(next);
                  saveStoredLlmConfig(next);
                }}
                style={{
                  flex: 1, height: '32px', padding: '0 10px', borderRadius: '6px',
                  border: '1px solid var(--df-border)', background: 'var(--df-card-bg)',
                  color: 'var(--df-text)', fontSize: '12px',
                }}
              />
            </div>
          </div>
        )}

        {/* Quick Prompts Ribbon */}
        <div style={{
          padding: '8px 14px',
          borderBottom: '1px solid var(--df-border)',
          display: 'flex',
          gap: '6px',
          overflowX: 'auto',
          scrollbarWidth: 'none',
          background: 'var(--df-bg)',
        }}>
          {QUICK_PROMPTS.map((qp, idx) => (
            <button
              key={idx}
              onClick={() => handleSend(qp.prompt)}
              disabled={loading}
              style={{
                flexShrink: 0,
                fontSize: '11px',
                fontWeight: 600,
                padding: '5px 10px',
                borderRadius: '999px',
                border: '1px solid var(--df-border)',
                background: 'var(--df-card-bg)',
                color: 'var(--df-text-soft)',
                cursor: 'pointer',
                whiteSpace: 'nowrap',
              }}
            >
              {qp.label}
            </button>
          ))}
        </div>

        {/* Messages Thread */}
        <div
          ref={scrollRef}
          style={{
            flex: 1,
            overflowY: 'auto',
            padding: '14px 16px',
            display: 'flex',
            flexDirection: 'column',
            gap: '12px',
          }}
        >
          {messages.map((msg) => {
            const isUser = msg.role === 'user';
            return (
              <div
                key={msg.id}
                style={{
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: isUser ? 'flex-end' : 'flex-start',
                  gap: '8px',
                }}
              >
                <div
                  style={{
                    maxWidth: '92%',
                    padding: '10px 13px',
                    borderRadius: isUser ? '12px 12px 2px 12px' : '12px 12px 12px 2px',
                    fontSize: '12.5px',
                    backgroundColor: isUser
                      ? 'var(--df-accent)'
                      : msg.isError
                      ? 'var(--df-danger-soft)'
                      : 'var(--df-bg)',
                    color: isUser ? '#ffffff' : msg.isError ? 'var(--df-danger)' : 'var(--df-text)',
                    border: isUser ? 'none' : '1px solid var(--df-border)',
                  }}
                >
                  {isUser ? msg.text : renderFormattedText(msg.text)}
                  {msg.action === 'PROMPT_LAND_PLAN_UPLOAD' && (
                    <div style={{ marginTop: '8px' }}>
                      <button
                        type="button"
                        onClick={() => fileInputRef.current?.click()}
                        style={{
                          padding: '5px 10px',
                          borderRadius: '6px',
                          border: '1px solid var(--df-accent)',
                          background: 'var(--df-card-bg)',
                          color: 'var(--df-accent)',
                          fontSize: '11.5px',
                          fontWeight: 700,
                          cursor: 'pointer',
                          display: 'inline-flex',
                          alignItems: 'center',
                          gap: '5px',
                        }}
                      >
                        <Upload style={{ width: '12px', height: '12px' }} />
                        Choose Land Plan (PDF / Image)
                      </button>
                    </div>
                  )}
                  {msg.isError && (msg.errorStatus === 401 || msg.errorCode === 'UNAUTHORIZED' || msg.errorCode === 'AUTH_REQUIRED' || msg.errorCode === 'AUTH_INVALID_TOKEN') && (
                    <div style={{ marginTop: '8px' }}>
                      <button
                        type="button"
                        onClick={() => {
                          onClose();
                          navigate('/login');
                        }}
                        style={{
                          padding: '5px 10px',
                          borderRadius: '6px',
                          border: '1px solid var(--df-danger)',
                          background: 'var(--df-card-bg)',
                          color: 'var(--df-danger)',
                          fontSize: '11.5px',
                          fontWeight: 700,
                          cursor: 'pointer',
                        }}
                      >
                        Sign in to Kshetra
                      </button>
                    </div>
                  )}
                </div>

                {/* Phase 4 Land-Plan Review & Correction Card */}
                {msg.landPlanJob && (
                  <LandPlanReviewCard
                    job={msg.landPlanJob}
                    busyAction={landPlanBusyAction}
                    actionError={landPlanError}
                    onApplyCorrections={handleApplyLandPlanCorrections}
                    onRetry={handleRetryLandPlan}
                    onCancel={handleCancelLandPlan}
                    onComplete={handleCompleteLandPlan}
                  />
                )}

                {/* Phase 5 Autonomous 2D Layout Generation & Approval Card */}
                {msg.generatedLayout && (
                  <LayoutGenerationCard
                    layout={msg.generatedLayout}
                    busyAction={layoutBusyAction}
                    actionError={layoutError}
                    onSelectAlternative={handleSelectLayoutAlternative}
                    onModifyLayout={handleModifyLayout}
                    onApproveLayout={handleApproveLayout}
                    onRejectLayout={handleRejectLayout}
                    onInspectRevision={handleInspectLayoutRevision}
                  />
                )}

                {/* Phase 3 Editable Project Draft Card */}
                {msg.draft && (
                  <ProjectDraftCard
                    draft={msg.draft}
                    isStale={Boolean(
                      activeDraft &&
                      msg.draft.draft_id === activeDraft.draft_id &&
                      msg.draft.draft_version !== activeDraft.draft_version
                    )}
                    busyAction={draftBusyAction}
                    actionError={
                      activeDraft && msg.draft.draft_id === activeDraft.draft_id
                        ? draftActionError
                        : null
                    }
                    onSaveEdits={handleSaveDraftEdits}
                    onConfirm={handleConfirmDraft}
                    onCancel={handleCancelDraft}
                  />
                )}

                {/* Created Project & Generated Layout Card */}
                {msg.createdResult?.project && (
                  <CreatedLayoutCard
                    result={msg.createdResult}
                    onOpenProject={() => {
                      onClose();
                      navigate(`/projects/${msg.createdResult.project.id}`);
                    }}
                    onOpenLayout={() => {
                      onClose();
                      navigate(`/projects/${msg.createdResult.project.id}/layout`);
                    }}
                    onOpenPlots={() => {
                      onClose();
                      navigate(`/projects/${msg.createdResult.project.id}/plots`);
                    }}
                  />
                )}

                {/* Grounded ERP Query Cards */}
                {msg.data && (
                  <ErpDataCards
                    data={msg.data}
                    onNavigate={(url) => {
                      onClose();
                      navigate(url);
                    }}
                  />
                )}
              </div>
            );
          })}

          {loading && (
            <div style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '8px',
              padding: '8px 12px',
              borderRadius: '10px',
              background: 'var(--df-bg)',
              border: '1px solid var(--df-border)',
              fontSize: '12px',
              color: 'var(--df-text-muted)',
              alignSelf: 'flex-start',
            }}>
              <Loader2 style={{ width: '14px', height: '14px', color: 'var(--df-accent)', animation: 'spin 1s linear infinite' }} />
              Thinking & checking Kshetra ERP…
            </div>
          )}
        </div>

        {/* Input Composer */}
        <div style={{
          padding: '10px 14px 14px',
          borderTop: '1px solid var(--df-border)',
          background: 'var(--df-card-bg)',
          display: 'flex',
          flexDirection: 'column',
          gap: '8px',
        }}>
          <div style={{ fontSize: '10.5px', color: 'var(--df-text-muted)' }}>
            Projects are never created until you review &amp; explicitly click <strong>Confirm &amp; Create Project</strong>.
          </div>

          <div style={{ display: 'flex', gap: '8px', alignItems: 'flex-end' }}>
            <input
              ref={fileInputRef}
              type="file"
              accept=".pdf,.png,.jpg,.jpeg,.tiff,.tif"
              aria-label="Upload land plan file"
              data-testid="land-plan-file-input"
              onChange={handleLandPlanFileChange}
              style={{ display: 'none' }}
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              disabled={loading}
              title="Upload land-plan PDF or image"
              aria-label="Upload Land Plan"
              style={{
                height: '40px',
                padding: '0 10px',
                borderRadius: '8px',
                border: '1px solid var(--df-border-input)',
                background: 'var(--df-bg)',
                color: 'var(--df-text-soft)',
                cursor: loading ? 'not-allowed' : 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexShrink: 0,
              }}
            >
              <Paperclip style={{ width: '15px', height: '15px' }} />
            </button>
            <textarea
              rows={2}
              value={input}
              onChange={e => setInput(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  handleSend();
                }
              }}
              placeholder="Describe a project (area, city, plot size...) or ask about plots, customers, payments…"
              style={{
                flex: 1,
                resize: 'none',
                padding: '9px 11px',
                borderRadius: '8px',
                border: '1px solid var(--df-border-input)',
                background: 'var(--df-input-bg)',
                color: 'var(--df-text)',
                fontSize: '12.5px',
                outline: 'none',
                fontFamily: 'inherit',
                lineHeight: 1.4,
              }}
            />
            <button
              onClick={() => handleSend()}
              disabled={loading || !input.trim()}
              style={{
                height: '40px',
                padding: '0 14px',
                borderRadius: '8px',
                border: 'none',
                background: 'var(--df-accent)',
                color: '#fff',
                fontWeight: 700,
                fontSize: '12.5px',
                cursor: loading || !input.trim() ? 'not-allowed' : 'pointer',
                opacity: loading || !input.trim() ? 0.6 : 1,
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
              }}
            >
              <Send style={{ width: '14px', height: '14px' }} />
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}

function CreatedLayoutCard({ result, onOpenProject, onOpenLayout, onOpenPlots }) {
  const proj = result.project;
  const variants = result.variants || [];
  const activeVar = variants[0];
  const svg = result.activeSvgContent;

  return (
    <div style={{
      width: '100%',
      borderRadius: '10px',
      border: '1px solid rgba(22, 163, 74, 0.3)',
      background: 'var(--df-bg)',
      padding: '12px',
      display: 'flex',
      flexDirection: 'column',
      gap: '10px',
    }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', color: 'var(--df-success)', fontWeight: 800, fontSize: '11.5px' }}>
          <CheckCircle2 style={{ width: '15px', height: '15px' }} />
          {variants.length > 0 ? 'Project & Plot Layout Live' : 'Project Created'}
        </div>
        <span style={{ fontSize: '10.5px', fontWeight: 700, color: 'var(--df-text-muted)' }}>
          {variants.length > 0 ? `${variants.length} Variant(s)` : (proj?.status || 'DRAFT')}
        </span>
      </div>

      <div style={{ fontSize: '11.5px', color: 'var(--df-text)' }}>
        <div style={{ fontWeight: 800 }}>{proj?.name}</div>
        <div style={{ fontSize: '11px', color: 'var(--df-text-soft)' }}>
          {proj?.location} · {proj?.totalArea} · {proj?.developer}
        </div>
      </div>

      {/* Rendered SVG Master Plan Preview */}
      {svg && (
        <div
          style={{
            width: '100%',
            height: '190px',
            borderRadius: '8px',
            overflow: 'hidden',
            border: '1px solid var(--df-border)',
            background: '#ffffff',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
          }}
          dangerouslySetInnerHTML={{
            __html: svg.replace(/<svg/i, '<svg style="width:100%;height:100%;object-fit:contain;"'),
          }}
        />
      )}

      {activeVar && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '6px', textAlign: 'center' }}>
          <div style={{ padding: '6px', borderRadius: '6px', background: 'var(--df-card-bg)', border: '1px solid var(--df-border)' }}>
            <div style={{ fontSize: '10px', color: 'var(--df-text-muted)' }}>PLOTS</div>
            <div style={{ fontSize: '13px', fontWeight: 800, color: 'var(--df-text)' }}>{activeVar.totalPlots}</div>
          </div>
          <div style={{ padding: '6px', borderRadius: '6px', background: 'var(--df-card-bg)', border: '1px solid var(--df-border)' }}>
            <div style={{ fontSize: '10px', color: 'var(--df-text-muted)' }}>AVG AREA</div>
            <div style={{ fontSize: '13px', fontWeight: 800, color: 'var(--df-text)' }}>{Math.round(activeVar.averagePlotAreaSqft)} sqft</div>
          </div>
          <div style={{ padding: '6px', borderRadius: '6px', background: 'var(--df-card-bg)', border: '1px solid var(--df-border)' }}>
            <div style={{ fontSize: '10px', color: 'var(--df-text-muted)' }}>EFFICIENCY</div>
            <div style={{ fontSize: '13px', fontWeight: 800, color: 'var(--df-success)' }}>{activeVar.utilizationPercent?.toFixed(1)}%</div>
          </div>
        </div>
      )}

      <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
        {onOpenProject && (
          <button
            onClick={onOpenProject}
            style={{
              flex: 1,
              padding: '8px 12px',
              borderRadius: '7px',
              border: 'none',
              background: 'var(--df-accent)',
              color: '#fff',
              fontSize: '12px',
              fontWeight: 700,
              cursor: 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: '6px',
            }}
          >
            Open Project <ArrowRight style={{ width: '13px', height: '13px' }} />
          </button>
        )}
        <button
          onClick={onOpenLayout}
          style={{
            padding: '8px 12px',
            borderRadius: '7px',
            border: '1px solid var(--df-border)',
            background: 'var(--df-card-bg)',
            color: 'var(--df-text)',
            fontSize: '12px',
            fontWeight: 600,
            cursor: 'pointer',
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            gap: '6px',
          }}
        >
          Layout Map
        </button>
        <button
          onClick={onOpenPlots}
          style={{
            padding: '8px 12px',
            borderRadius: '7px',
            border: '1px solid var(--df-border)',
            background: 'var(--df-card-bg)',
            color: 'var(--df-text)',
            fontSize: '12px',
            fontWeight: 600,
            cursor: 'pointer',
          }}
        >
          Plots ({proj?.totalPlots || result.plots?.length || 0})
        </button>
      </div>
    </div>
  );
}

function ErpDataCards({ data, onNavigate }) {
  const plots = data.plots || [];
  const customers = data.customers || [];
  const projects = data.projects || [];
  const payments = data.payments || [];
  const brokers = data.brokers || [];
  const sources = data.sources || [];
  const warnings = data.warnings || [];
  const metrics = data.metrics || {};
  const metricEntries = Object.entries(metrics).filter(([, v]) => v !== null && v !== undefined);

  if (
    !plots.length &&
    !customers.length &&
    !projects.length &&
    !payments.length &&
    !brokers.length &&
    !sources.length &&
    !warnings.length &&
    !metricEntries.length
  ) {
    return null;
  }

  return (
    <div style={{ width: '100%', display: 'flex', flexDirection: 'column', gap: '6px' }}>
      {plots.slice(0, 4).map((pl, idx) => (
        <div
          key={pl.id || idx}
          style={{
            padding: '8px 10px',
            borderRadius: '8px',
            border: '1px solid var(--df-border)',
            background: 'var(--df-card-bg)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '8px',
            fontSize: '11.5px',
          }}
        >
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <strong style={{ color: 'var(--df-text)' }}>{pl.plotNo || pl.plotNumber}</strong>
              <StatusPill status={pl.status} />
              <span style={{ color: 'var(--df-text-muted)', fontSize: '10.5px' }}>{pl.projectName}</span>
            </div>
            <div style={{ color: 'var(--df-text-soft)', fontSize: '11px', marginTop: '2px' }}>
              {(pl.areaSqft ?? pl.calculatedAreaSqFt ?? 'N/A')} sq.ft · {pl.facing || pl.facingDirection || 'N/A'} ·{' '}
              {(pl.price ?? pl.basePrice ?? pl.basePriceInr) ? formatCurrency(pl.price ?? pl.basePrice ?? pl.basePriceInr) : 'Price N/A'}
              {pl.customerName ? ` · Buyer: ${pl.customerName}` : ''}
              {pl.pendingAmountInr > 0 ? ` · Pending: ${formatCurrency(pl.pendingAmountInr)}` : ''}
            </div>
          </div>
          {pl.projectId && (
            <button
              onClick={() => onNavigate(`/projects/${pl.projectId}/layout?plot=${encodeURIComponent(pl.plotNo || pl.plotNumber)}`)}
              style={{
                padding: '4px 8px',
                borderRadius: '6px',
                border: '1px solid var(--df-border)',
                background: 'var(--df-bg)',
                color: 'var(--df-accent)',
                fontSize: '10.5px',
                fontWeight: 700,
                cursor: 'pointer',
                flexShrink: 0,
              }}
            >
              View Map
            </button>
          )}
        </div>
      ))}

      {customers.slice(0, 4).map((c, idx) => (
        <div
          key={c.id || idx}
          style={{
            padding: '8px 10px',
            borderRadius: '8px',
            border: '1px solid var(--df-border)',
            background: 'var(--df-card-bg)',
            fontSize: '11.5px',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          <div>
            <div style={{ fontWeight: 700, color: 'var(--df-text)' }}>
              {c.name}{' '}
              <span style={{ fontWeight: 500, color: 'var(--df-text-muted)' }}>
                · {c.primaryProjectName || c.city || 'Customer'}
              </span>
            </div>
            <div style={{ fontSize: '11px', color: 'var(--df-text-soft)' }}>
              Plots: {(c.assignedPlots || []).join(', ') || 'None'}
              {c.paidAmountInr !== undefined ? ` · Paid: ${formatCurrency(c.paidAmountInr)}` : ''}
              {c.pendingAmountInr > 0 ? ` · Pending: ${formatCurrency(c.pendingAmountInr)}` : ''}
              {c.paymentStatus ? ` · ${c.paymentStatus}` : ''}
            </div>
          </div>
          <button
            onClick={() => onNavigate('/customers')}
            style={{
              padding: '4px 8px',
              borderRadius: '6px',
              border: '1px solid var(--df-border)',
              background: 'var(--df-bg)',
              color: 'var(--df-accent)',
              fontSize: '10.5px',
              fontWeight: 700,
              cursor: 'pointer',
              flexShrink: 0,
            }}
          >
            CRM
          </button>
        </div>
      ))}

      {payments.slice(0, 4).map((pm, idx) => (
        <div
          key={pm.id || idx}
          style={{
            padding: '8px 10px',
            borderRadius: '8px',
            border: '1px solid var(--df-border)',
            background: 'var(--df-card-bg)',
            fontSize: '11.5px',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <strong style={{ color: 'var(--df-text)' }}>
                {formatCurrency(pm.amountInr ?? pm.amount ?? 0)}
              </strong>
              <StatusPill status={pm.isOverdue ? 'OVERDUE' : (pm.status || 'PENDING')} />
              <span style={{ color: 'var(--df-text-muted)', fontSize: '10.5px' }}>
                {pm.plotNo ? `Plot ${pm.plotNo}` : ''}
              </span>
            </div>
            <div style={{ fontSize: '11px', color: 'var(--df-text-soft)', marginTop: '2px' }}>
              {pm.customerName || 'Customer'}
              {pm.projectName ? ` · ${pm.projectName}` : ''}
              {pm.dueDate ? ` · Due: ${pm.dueDate}` : pm.paidDate ? ` · Paid: ${pm.paidDate}` : ''}
              {pm.receipt ? ` · ${pm.receipt}` : ''}
            </div>
          </div>
          <button
            onClick={() => onNavigate('/payments')}
            style={{
              padding: '4px 8px',
              borderRadius: '6px',
              border: '1px solid var(--df-border)',
              background: 'var(--df-bg)',
              color: 'var(--df-accent)',
              fontSize: '10.5px',
              fontWeight: 700,
              cursor: 'pointer',
              flexShrink: 0,
            }}
          >
            Payments
          </button>
        </div>
      ))}

      {brokers.slice(0, 4).map((b, idx) => (
        <div
          key={b.id || idx}
          style={{
            padding: '8px 10px',
            borderRadius: '8px',
            border: '1px solid var(--df-border)',
            background: 'var(--df-card-bg)',
            fontSize: '11.5px',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          <div>
            <div style={{ fontWeight: 700, color: 'var(--df-text)' }}>
              {b.name} <span style={{ fontWeight: 500, color: 'var(--df-text-muted)' }}>· {b.agency || 'Partner'}</span>
            </div>
            <div style={{ fontSize: '11px', color: 'var(--df-text-soft)' }}>
              Collected: {formatCurrency(b.collectedAmountInr ?? 0)}
              {b.bookingValueInr !== null && b.bookingValueInr !== undefined ? ` · Booked: ${formatCurrency(b.bookingValueInr)}` : ''}
              {` · Deals: ${b.activeBookingsOrDealsCount ?? 0} · Rate: ${b.commissionRatePercent ?? 0}%`}
            </div>
          </div>
        </div>
      ))}

      {projects.slice(0, 3).map((p, idx) => (
        <div
          key={p.id || idx}
          style={{
            padding: '8px 10px',
            borderRadius: '8px',
            border: '1px solid var(--df-border)',
            background: 'var(--df-card-bg)',
            fontSize: '11.5px',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          <div>
            <div style={{ fontWeight: 700, color: 'var(--df-text)' }}>
              {p.name} <span style={{ fontWeight: 500, color: 'var(--df-text-muted)' }}>· {p.totalArea}</span>
            </div>
            <div style={{ fontSize: '11px', color: 'var(--df-text-soft)' }}>
              {p.location} · {p.totalPlots || 0} plots ({p.availablePlots || 0} avail / {p.soldPlots || 0} sold)
            </div>
          </div>
          <button
            onClick={() => onNavigate(`/projects/${p.id}/layout`)}
            style={{
              padding: '4px 8px',
              borderRadius: '6px',
              border: '1px solid var(--df-border)',
              background: 'var(--df-bg)',
              color: 'var(--df-accent)',
              fontSize: '10.5px',
              fontWeight: 700,
              cursor: 'pointer',
              flexShrink: 0,
            }}
          >
            Layout
          </button>
        </div>
      ))}

      {warnings.length > 0 && (
        <div
          style={{
            padding: '7px 10px',
            borderRadius: '8px',
            border: '1px solid rgba(245, 158, 11, 0.35)',
            background: 'rgba(245, 158, 11, 0.08)',
            color: 'var(--df-text-soft)',
            fontSize: '10.5px',
            display: 'flex',
            alignItems: 'flex-start',
            gap: '6px',
          }}
        >
          <AlertCircle style={{ width: '13px', height: '13px', color: '#d97706', flexShrink: 0, marginTop: '1px' }} />
          <div>{warnings[0]}</div>
        </div>
      )}

      {sources.length > 0 && (
        <div
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            gap: '4px',
            alignItems: 'center',
            paddingTop: '2px',
          }}
        >
          <span style={{ fontSize: '10px', fontWeight: 700, color: 'var(--df-text-muted)' }}>Sources:</span>
          {sources.slice(0, 6).map((s, idx) => (
            <span
              key={`${s.type}-${s.id}-${idx}`}
              style={{
                fontSize: '10px',
                padding: '1px 6px',
                borderRadius: '999px',
                background: 'var(--df-card-bg)',
                border: '1px solid var(--df-border)',
                color: 'var(--df-text-muted)',
              }}
            >
              {s.type}: {s.name || s.plotNumber || s.receipt || s.id}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
