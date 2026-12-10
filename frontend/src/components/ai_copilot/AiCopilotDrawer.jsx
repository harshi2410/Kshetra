import React, { useState, useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Sparkles, X, Send, MapPin, Building2, CheckCircle2, ArrowRight,
  Layers, Users, CreditCard, FileText, Compass, Settings2, Trash2,
  Loader2, Maximize2, Wand2, ShieldCheck, AlertCircle, Zap
} from 'lucide-react';
import aiCopilotService, { getStoredLlmConfig, saveStoredLlmConfig } from '../../services/aiCopilotService';
import { formatCurrency } from '../../utils/formatters';

const QUICK_PROMPTS = [
  {
    label: 'Create 4 acre Pune project',
    prompt: 'Create a 4 acre residential plotting project called Sahyadri Greens in Wagholi, Pune by Sahyadri Infra, survey gut 142/1, 142/2, target plot 1200 sqft, 30 ft road, rate 3200/sqft',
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
    prompt: 'Show all pending payments and due amounts',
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

  const [messages, setMessages] = useState([
    {
      id: 'welcome',
      role: 'assistant',
      text:
        "Hi! I'm **Kshetra AI Copilot**.\n" +
        "Describe your land project in plain text (area in acres/gunta/hectares/dimensions, city or lat/lng, plot size, road width) and I will parse it, evaluate UDCPR norms, lock the boundary, and **generate the complete plot layout** automatically.\n\n" +
        "You can also ask me anything about your **projects, plot availability/sold status, customers, payments, brokers, or documents**.",
    },
  ]);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [creatingId, setCreatingId] = useState(null);
  const [pendingDraft, setPendingDraft] = useState(null);
  const [autoExecute, setAutoExecute] = useState(false);
  const [statusInfo, setStatusInfo] = useState({ activeProvider: 'builtin' });
  const [showLlmSettings, setShowLlmSettings] = useState(false);
  const [llmConfig, setLlmConfig] = useState(() => getStoredLlmConfig());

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
        pendingDraft,
        autoExecute,
      });

      if (res?.draft !== undefined) {
        setPendingDraft(res.draft);
      }

      const botMsg = {
        id: `a_${Date.now()}`,
        role: 'assistant',
        text: res.reply || 'Done.',
        intent: res.intent,
        draft: res.action === 'PREVIEW_DRAFT' ? res.draft : null,
        createdResult: res.createdResult || null,
        data: res.data || null,
      };
      setMessages(prev => [...prev, botMsg]);
    } catch (err) {
      setMessages(prev => [
        ...prev,
        {
          id: `err_${Date.now()}`,
          role: 'assistant',
          isError: true,
          text: `Could not reach Kshetra AI backend: ${err.message || 'Unknown error'}. Make sure the FastAPI backend is running.`,
        },
      ]);
    } finally {
      setLoading(false);
    }
  };

  const handleCreateFromDraft = async (msgId, draft) => {
    if (!draft || creatingId) return;
    setCreatingId(msgId);
    try {
      const result = await aiCopilotService.createProjectFromSpec({ spec: draft });
      setPendingDraft(null);
      const proj = result?.project;
      const topVar = result?.variants?.[0];
      setMessages(prev => [
        ...prev,
        {
          id: `created_${Date.now()}`,
          role: 'assistant',
          text:
            `Created **${proj?.name}** (${proj?.location}) & locked land boundary!\n` +
            (topVar
              ? `• Generated **${result.validOptionsCount}** UDCPR 2020 layout option(s) — Active Master Plan has **${topVar.totalPlots} plots** (${topVar.utilizationPercent?.toFixed(1)}% utilization).`
              : 'Project created.'),
          createdResult: result,
        },
      ]);
    } catch (err) {
      setMessages(prev => [
        ...prev,
        {
          id: `err_${Date.now()}`,
          role: 'assistant',
          isError: true,
          text: `Project creation failed: ${err.message}`,
        },
      ]);
    } finally {
      setCreatingId(null);
    }
  };

  const handleOpenInWizard = (draft) => {
    if (!draft) return;
    try {
      sessionStorage.setItem('kshetra_ai_wizard_draft', JSON.stringify(draft));
      window.dispatchEvent(new CustomEvent('kshetra:apply-wizard-draft', { detail: draft }));
    } catch {}
    onClose();
    navigate('/projects/new?step=0');
  };

  const handleClearChat = () => {
    setPendingDraft(null);
    aiCopilotService.resetConversation();
    setMessages([
      {
        id: `welcome_${Date.now()}`,
        role: 'assistant',
        text: "Chat cleared. Describe a new land project to create & generate plots, or ask any question about your ERP!",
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
                </div>

                {/* Project Draft Preview Card */}
                {msg.draft && (
                  <div style={{
                    width: '100%',
                    borderRadius: '10px',
                    border: '1px solid rgba(159, 18, 57, 0.25)',
                    background: 'var(--df-bg)',
                    padding: '12px',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '10px',
                  }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <span style={{ fontSize: '11px', fontWeight: 800, color: 'var(--df-accent)', textTransform: 'uppercase', letterSpacing: '0.05em', display: 'flex', alignItems: 'center', gap: '5px' }}>
                        <Wand2 style={{ width: '13px', height: '13px' }} /> Ready-to-Build Project Spec
                      </span>
                      <span style={{ fontSize: '10.5px', fontWeight: 700, color: 'var(--df-success)' }}>
                        UDCPR 2020 Ready
                      </span>
                    </div>

                    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px', fontSize: '11.5px' }}>
                      <div>
                        <div style={{ color: 'var(--df-text-muted)', fontSize: '10px' }}>PROJECT & DEVELOPER</div>
                        <div style={{ fontWeight: 700, color: 'var(--df-text)' }}>{msg.draft.name}</div>
                        <div style={{ color: 'var(--df-text-soft)', fontSize: '11px' }}>{msg.draft.developer}</div>
                      </div>
                      <div>
                        <div style={{ color: 'var(--df-text-muted)', fontSize: '10px' }}>LOCATION & GEO</div>
                        <div style={{ fontWeight: 700, color: 'var(--df-text)' }}>{msg.draft.cityVillage}, {msg.draft.district}</div>
                        <div style={{ color: 'var(--df-text-soft)', fontSize: '11px' }}>{msg.draft.latitude}, {msg.draft.longitude}</div>
                      </div>
                      <div>
                        <div style={{ color: 'var(--df-text-muted)', fontSize: '10px' }}>LAND AREA & DIMENSIONS</div>
                        <div style={{ fontWeight: 700, color: 'var(--df-text)' }}>{msg.draft.grossArea} {msg.draft.areaUnit}</div>
                        <div style={{ color: 'var(--df-text-soft)', fontSize: '11px' }}>{msg.draft.lengthFt} × {msg.draft.breadthFt} ft ({Math.round(msg.draft.computedAreaSqft || 0).toLocaleString()} sq.ft)</div>
                      </div>
                      <div>
                        <div style={{ color: 'var(--df-text-muted)', fontSize: '10px' }}>PLOTS & AUTHORITY</div>
                        <div style={{ fontWeight: 700, color: 'var(--df-text)' }}>~{msg.draft.targetPlotSqft} sq.ft · {msg.draft.roadWidthFt}ft road</div>
                        <div style={{ color: 'var(--df-text-soft)', fontSize: '11px' }}>{msg.draft.approvingAuthority}</div>
                      </div>
                    </div>

                    <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
                      <button
                        onClick={() => handleCreateFromDraft(msg.id, msg.draft)}
                        disabled={Boolean(creatingId)}
                        style={{
                          flex: 1,
                          minWidth: '180px',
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
                        {creatingId === msg.id ? (
                          <><Loader2 style={{ width: '14px', height: '14px', animation: 'spin 1s linear infinite' }} /> Generating Layout…</>
                        ) : (
                          <><Zap style={{ width: '14px', height: '14px' }} /> Create Project & Generate Plots</>
                        )}
                      </button>

                      <button
                        onClick={() => handleOpenInWizard(msg.draft)}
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
                        Fill in Wizard
                      </button>
                    </div>
                  </div>
                )}

                {/* Created Project & Generated Layout Card */}
                {msg.createdResult?.project && (
                  <CreatedLayoutCard
                    result={msg.createdResult}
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
          <label style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: '6px',
            fontSize: '11px',
            color: 'var(--df-text-muted)',
            cursor: 'pointer',
            userSelect: 'none',
          }}>
            <input
              type="checkbox"
              checked={autoExecute}
              onChange={e => setAutoExecute(e.target.checked)}
              style={{ accentColor: 'var(--df-accent)' }}
            />
            Auto-create project & generate plots immediately (skip preview confirmation)
          </label>

          <div style={{ display: 'flex', gap: '8px', alignItems: 'flex-end' }}>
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

function CreatedLayoutCard({ result, onOpenLayout, onOpenPlots }) {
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
          Project & Plot Layout Live
        </div>
        <span style={{ fontSize: '10.5px', fontWeight: 700, color: 'var(--df-text-muted)' }}>
          {variants.length} Variant(s)
        </span>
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

      <div style={{ display: 'flex', gap: '8px' }}>
        <button
          onClick={onOpenLayout}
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
          Open Interactive Layout Map <ArrowRight style={{ width: '13px', height: '13px' }} />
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

  if (!plots.length && !customers.length && !projects.length && !payments.length) return null;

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
              <strong style={{ color: 'var(--df-text)' }}>{pl.plotNo}</strong>
              <StatusPill status={pl.status} />
              <span style={{ color: 'var(--df-text-muted)', fontSize: '10.5px' }}>{pl.projectName}</span>
            </div>
            <div style={{ color: 'var(--df-text-soft)', fontSize: '11px', marginTop: '2px' }}>
              {pl.areaSqft} sq.ft · {pl.facing} · {pl.price ? formatCurrency(pl.price) : 'Price N/A'}
              {pl.customerName ? ` · Buyer: ${pl.customerName}` : ''}
            </div>
          </div>
          {pl.projectId && (
            <button
              onClick={() => onNavigate(`/projects/${pl.projectId}/layout?plot=${encodeURIComponent(pl.plotNo)}`)}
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

      {customers.slice(0, 3).map((c, idx) => (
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
              {c.name} <span style={{ fontWeight: 500, color: 'var(--df-text-muted)' }}>· {c.city || 'Pune'}</span>
            </div>
            <div style={{ fontSize: '11px', color: 'var(--df-text-soft)' }}>
              {c.phone || 'No phone'} · Plots: {(c.assignedPlots || []).join(', ') || 'None'} · {c.paymentStatus || 'N/A'}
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
    </div>
  );
}
