import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  Edit3,
  FileText,
  Loader2,
  RefreshCw,
  Save,
  ShieldCheck,
  XCircle,
} from 'lucide-react';

const STATUS_META = {
  uploaded: { label: 'Uploaded', color: '#2563eb', bg: 'rgba(37, 99, 235, 0.12)' },
  queued: { label: 'Queued', color: '#2563eb', bg: 'rgba(37, 99, 235, 0.12)' },
  extracting_text: { label: 'Extracting PDF Text', color: '#2563eb', bg: 'rgba(37, 99, 235, 0.12)' },
  running_ocr: { label: 'Running OCR', color: '#2563eb', bg: 'rgba(37, 99, 235, 0.12)' },
  extracting_metadata: { label: 'Extracting Metadata', color: '#2563eb', bg: 'rgba(37, 99, 235, 0.12)' },
  extracting_geometry: { label: 'Extracting Boundary', color: '#2563eb', bg: 'rgba(37, 99, 235, 0.12)' },
  validating_geometry: { label: 'Validating Geometry', color: '#2563eb', bg: 'rgba(37, 99, 235, 0.12)' },
  awaiting_review: { label: 'Awaiting Review', color: '#d97706', bg: 'rgba(245, 158, 11, 0.14)' },
  completed: { label: 'Review Completed', color: '#16a34a', bg: 'rgba(22, 163, 74, 0.14)' },
  failed: { label: 'Failed (Resumable)', color: '#dc2626', bg: 'rgba(220, 38, 38, 0.12)' },
  cancelled: { label: 'Cancelled', color: '#64748b', bg: 'rgba(100, 116, 139, 0.14)' },
};

const ACTIVE_STATUSES = new Set([
  'uploaded',
  'queued',
  'extracting_text',
  'running_ocr',
  'extracting_metadata',
  'extracting_geometry',
  'validating_geometry',
]);

export default function LandPlanReviewCard({
  job,
  busyAction = null,
  actionError = null,
  onApplyCorrections,
  onRetry,
  onCancel,
  onComplete,
}) {
  const [editingPlotId, setEditingPlotId] = useState(null);
  const [plotForm, setPlotForm] = useState({ plotNumber: '', width: '', length: '', unit: 'ft' });
  const [scaleInput, setScaleInput] = useState('');
  const [showBoundaryEditor, setShowBoundaryEditor] = useState(false);
  const [boundaryText, setBoundaryText] = useState('');
  const [localError, setLocalError] = useState('');

  const scaleText = job?.geometry?.scaleInfo?.scaleText || '';
  const boundaryPoly = job?.geometry?.boundary?.polygon || [];

  useEffect(() => {
    setScaleInput(scaleText);
  }, [scaleText, job?.revision]);

  useEffect(() => {
    setBoundaryText(boundaryPoly.length ? JSON.stringify(boundaryPoly) : '');
  }, [job?.jobId, job?.revision, boundaryPoly.length]);

  if (!job) return null;

  const statusInfo = STATUS_META[job.status] || STATUS_META.uploaded;
  const isProcessing = ACTIVE_STATUSES.has(job.status);
  const isTerminal = job.status === 'cancelled';
  const isCompleted = job.status === 'completed';

  const upload = job.upload || {};
  const extraction = job.extraction || {};
  const metadata = job.metadata || {};
  const geometry = job.geometry || {};
  const validation = job.validation || {};
  const plots = metadata.plots || [];
  const conflicts = (metadata.conflicts || []).filter((c) => !c.resolved);
  const issues = validation.issues || [];
  const warnings = extraction.warnings || [];
  const scaleInfo = geometry.scaleInfo || {};
  const boundary = geometry.boundary || {};

  const startEditPlot = (plot) => {
    setEditingPlotId(plot.plotId);
    setPlotForm({
      plotNumber: String(plot.plotNumber || ''),
      width: plot.width !== null && plot.width !== undefined ? String(plot.width) : '',
      length: plot.length !== null && plot.length !== undefined ? String(plot.length) : '',
      unit: plot.unit && plot.unit !== 'unknown' ? plot.unit : 'ft',
    });
    setLocalError('');
  };

  const handleSavePlotEdit = async (plot) => {
    setLocalError('');
    const corrections = [];
    const nextNum = plotForm.plotNumber.trim();
    if (nextNum && nextNum !== String(plot.plotNumber || '')) {
      corrections.push({
        correctionType: 'plot_identifier',
        targetId: plot.plotId,
        value: nextNum,
      });
    }
    const w = Number(plotForm.width);
    const l = Number(plotForm.length);
    if (plotForm.width !== '' || plotForm.length !== '') {
      if (!Number.isFinite(w) || w <= 0 || !Number.isFinite(l) || l <= 0) {
        setLocalError('Plot width and length must be positive numbers.');
        return;
      }
      corrections.push({
        correctionType: 'plot_dimension',
        targetId: nextNum || plot.plotId,
        width: w,
        length: l,
        unit: plotForm.unit || 'ft',
      });
    } else if (plotForm.unit && plotForm.unit !== plot.unit) {
      corrections.push({
        correctionType: 'unit',
        targetId: nextNum || plot.plotId,
        unit: plotForm.unit,
      });
    }

    if (corrections.length === 0) {
      setEditingPlotId(null);
      return;
    }

    await onApplyCorrections(job.jobId, job.revision, corrections);
    setEditingPlotId(null);
  };

  const handleSaveScale = async () => {
    if (!scaleInput.trim()) {
      setLocalError('Enter a scale ratio (e.g. 1:500) before saving.');
      return;
    }
    setLocalError('');
    await onApplyCorrections(job.jobId, job.revision, [
      {
        correctionType: 'scale',
        targetId: 'scaleInfo',
        value: scaleInput.trim(),
      },
    ]);
  };

  const handleSaveBoundary = async () => {
    setLocalError('');
    try {
      const parsed = JSON.parse(boundaryText);
      if (!Array.isArray(parsed) || parsed.length < 3) {
        setLocalError('Boundary must be a JSON array of at least 3 [x, y] points.');
        return;
      }
      await onApplyCorrections(job.jobId, job.revision, [
        {
          correctionType: 'boundary_points',
          targetId: 'site_boundary',
          value: parsed,
        },
      ]);
      setShowBoundaryEditor(false);
    } catch (err) {
      setLocalError(`Invalid boundary JSON: ${err.message}`);
    }
  };

  const handleResolveConflict = async (conflict, candidate) => {
    const corrections = [
      {
        correctionType: 'resolve_conflict',
        targetId: conflict.conflictId,
        value: candidate.value,
      },
    ];
    if (conflict.entityType === 'PLOT' && candidate.width && candidate.length) {
      corrections.push({
        correctionType: 'plot_dimension',
        targetId: conflict.entityId,
        width: candidate.width,
        length: candidate.length,
        unit: candidate.unit || 'ft',
      });
    }
    await onApplyCorrections(job.jobId, job.revision, corrections);
  };

  return (
    <div
      data-testid="land-plan-review-card"
      style={{
        width: '100%',
        borderRadius: '10px',
        border: '1px solid var(--df-border)',
        background: 'var(--df-card-bg)',
        padding: '12px',
        display: 'flex',
        flexDirection: 'column',
        gap: '10px',
        fontSize: '12px',
      }}
    >
      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '7px', minWidth: 0 }}>
          <FileText style={{ width: '15px', height: '15px', color: 'var(--df-accent)', flexShrink: 0 }} />
          <div style={{ fontWeight: 800, color: 'var(--df-text)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {upload.originalFilename || 'Land Plan'}
          </div>
          <span
            style={{
              fontSize: '10px',
              fontWeight: 700,
              padding: '1px 6px',
              borderRadius: '999px',
              background: 'var(--df-bg)',
              border: '1px solid var(--df-border)',
              color: 'var(--df-text-muted)',
            }}
          >
            v{job.revision || 1}
          </span>
        </div>
        <span
          data-testid="land-plan-status-badge"
          style={{
            fontSize: '10px',
            fontWeight: 800,
            padding: '2px 8px',
            borderRadius: '999px',
            background: statusInfo.bg,
            color: statusInfo.color,
            flexShrink: 0,
          }}
        >
          {statusInfo.label}
        </span>
      </div>

      {/* Metadata line */}
      <div style={{ fontSize: '11px', color: 'var(--df-text-muted)' }}>
        Job `{job.jobId}` · {upload.detectedFormat || 'FILE'} · {upload.pageCount || 1} page(s)
        {job.completedStages?.length > 0 && ` · Stages: ${job.completedStages.join(' → ')}`}
      </div>

      {/* Progress bar while processing */}
      {isProcessing && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11px', color: 'var(--df-text-soft)' }}>
            <Loader2 style={{ width: '13px', height: '13px', animation: 'spin 1s linear infinite' }} />
            Stage: {job.currentStage} ({job.progressPercentage || 0}%)
          </div>
          <div style={{ width: '100%', height: '6px', borderRadius: '999px', background: 'var(--df-bg)', overflow: 'hidden' }}>
            <div style={{ width: `${job.progressPercentage || 10}%`, height: '100%', background: 'var(--df-accent)', transition: 'width 0.25s' }} />
          </div>
        </div>
      )}

      {/* Failure banner + Resume */}
      {job.status === 'failed' && (
        <div
          style={{
            padding: '8px 10px',
            borderRadius: '8px',
            background: 'rgba(220, 38, 38, 0.08)',
            border: '1px solid rgba(220, 38, 38, 0.28)',
            color: '#dc2626',
            display: 'flex',
            flexDirection: 'column',
            gap: '6px',
            fontSize: '11px',
          }}
        >
          <div>
            <strong>{job.errorCategory || 'PROCESSING_ERROR'}:</strong> {job.errorMessage || 'Processing failed.'}
          </div>
          {onRetry && (
            <button
              type="button"
              onClick={() => onRetry(job.jobId)}
              disabled={Boolean(busyAction)}
              style={{
                alignSelf: 'flex-start',
                padding: '5px 10px',
                borderRadius: '6px',
                border: '1px solid #dc2626',
                background: 'var(--df-card-bg)',
                color: '#dc2626',
                fontWeight: 700,
                fontSize: '11px',
                cursor: 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
              }}
            >
              <RefreshCw style={{ width: '12px', height: '12px' }} />
              Retry / Resume from Last Completed Stage
            </button>
          )}
        </div>
      )}

      {/* Extraction & OCR Warnings */}
      {warnings.length > 0 && (
        <div
          style={{
            padding: '7px 9px',
            borderRadius: '7px',
            background: 'rgba(245, 158, 11, 0.1)',
            border: '1px solid rgba(245, 158, 11, 0.3)',
            color: 'var(--df-text-soft)',
            fontSize: '11px',
            display: 'flex',
            flexDirection: 'column',
            gap: '3px',
          }}
        >
          {warnings.slice(0, 3).map((w, i) => (
            <div key={i}>• {w}</div>
          ))}
        </div>
      )}

      {/* Extracted Metadata & Boundary Summary */}
      {!isProcessing && job.status !== 'failed' && (
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '6px', fontSize: '11px' }}>
          <div style={{ padding: '7px', borderRadius: '7px', background: 'var(--df-bg)', border: '1px solid var(--df-border)' }}>
            <div style={{ fontSize: '10px', fontWeight: 700, color: 'var(--df-text-muted)' }}>METADATA</div>
            <div>Project: <strong>{metadata.projectName?.value || 'Not detected'}</strong></div>
            <div>Survey: <strong>{(metadata.surveyNumbers || []).map((s) => s.value).join(', ') || 'Not detected'}</strong></div>
            <div>
              Total Area:{' '}
              <strong>
                {metadata.totalLandArea ? `${metadata.totalLandArea.value} ${metadata.totalLandArea.unit || ''}` : 'Not detected'}
              </strong>
            </div>
          </div>

          <div style={{ padding: '7px', borderRadius: '7px', background: 'var(--df-bg)', border: '1px solid var(--df-border)' }}>
            <div style={{ fontSize: '10px', fontWeight: 700, color: 'var(--df-text-muted)' }}>BOUNDARY &amp; SCALE</div>
            <div>Vertices: <strong>{boundary.vertexCount || 0}</strong> ({boundary.shapeType || 'UNKNOWN'})</div>
            <div>Source: <strong>{boundary.source || 'none'}</strong></div>
            <div>
              Scale: <strong>{scaleInfo.scaleText || 'Missing'}</strong> ({scaleInfo.status || 'missing'})
            </div>
          </div>
        </div>
      )}

      {/* Scale Confirmation + Boundary Editor Controls */}
      {!isProcessing && !isTerminal && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', alignItems: 'center' }}>
          <input
            type="text"
            aria-label="Scale ratio"
            placeholder="Scale (e.g. 1:500)"
            value={scaleInput}
            onChange={(e) => setScaleInput(e.target.value)}
            style={{
              flex: 1,
              minWidth: '120px',
              height: '28px',
              padding: '0 8px',
              borderRadius: '6px',
              border: '1px solid var(--df-border-input)',
              background: 'var(--df-input-bg)',
              color: 'var(--df-text)',
              fontSize: '11px',
            }}
          />
          <button
            type="button"
            onClick={handleSaveScale}
            disabled={Boolean(busyAction)}
            style={{
              height: '28px',
              padding: '0 10px',
              borderRadius: '6px',
              border: '1px solid var(--df-border)',
              background: 'var(--df-bg)',
              color: 'var(--df-text)',
              fontSize: '11px',
              fontWeight: 600,
              cursor: 'pointer',
            }}
          >
            Save Scale
          </button>
          <button
            type="button"
            onClick={() => setShowBoundaryEditor((v) => !v)}
            style={{
              height: '28px',
              padding: '0 10px',
              borderRadius: '6px',
              border: '1px solid var(--df-border)',
              background: 'var(--df-bg)',
              color: 'var(--df-text)',
              fontSize: '11px',
              fontWeight: 600,
              cursor: 'pointer',
            }}
          >
            {showBoundaryEditor ? 'Hide Boundary' : 'Edit Boundary'}
          </button>
        </div>
      )}

      {showBoundaryEditor && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <textarea
            rows={3}
            aria-label="Boundary polygon points JSON"
            value={boundaryText}
            onChange={(e) => setBoundaryText(e.target.value)}
            placeholder="[[0,0],[400,0],[400,300],[0,300],[0,0]]"
            style={{
              width: '100%',
              padding: '6px 8px',
              borderRadius: '6px',
              border: '1px solid var(--df-border-input)',
              background: 'var(--df-input-bg)',
              color: 'var(--df-text)',
              fontSize: '11px',
              fontFamily: 'var(--font-mono)',
            }}
          />
          <button
            type="button"
            onClick={handleSaveBoundary}
            disabled={Boolean(busyAction)}
            style={{
              alignSelf: 'flex-start',
              padding: '5px 10px',
              borderRadius: '6px',
              border: 'none',
              background: 'var(--df-accent)',
              color: '#fff',
              fontSize: '11px',
              fontWeight: 700,
              cursor: 'pointer',
            }}
          >
            Save Boundary &amp; Revalidate
          </button>
        </div>
      )}

      {/* Conflicts */}
      {conflicts.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <div style={{ fontSize: '11px', fontWeight: 700, color: '#d97706' }}>
            Conflicting Values Requiring Review ({conflicts.length})
          </div>
          {conflicts.map((conf) => (
            <div
              key={conf.conflictId}
              style={{
                padding: '7px',
                borderRadius: '7px',
                border: '1px solid rgba(245, 158, 11, 0.35)',
                background: 'rgba(245, 158, 11, 0.06)',
                fontSize: '11px',
              }}
            >
              <div style={{ fontWeight: 600 }}>{conf.description}</div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '5px', marginTop: '5px' }}>
                {(conf.candidates || []).map((cand, idx) => (
                  <button
                    key={idx}
                    type="button"
                    disabled={Boolean(busyAction)}
                    onClick={() => handleResolveConflict(conf, cand)}
                    style={{
                      padding: '3px 8px',
                      borderRadius: '6px',
                      border: '1px solid var(--df-border)',
                      background: 'var(--df-card-bg)',
                      color: 'var(--df-text)',
                      fontSize: '10.5px',
                      cursor: 'pointer',
                    }}
                  >
                    Use: {cand.value} (p.{cand.pageNumber})
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Extracted Plots */}
      {plots.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '5px' }}>
          <div style={{ fontSize: '11px', fontWeight: 700, color: 'var(--df-text)' }}>
            Extracted Plots ({plots.length})
          </div>
          <div style={{ maxHeight: '180px', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '5px' }}>
            {plots.map((pl) => {
              const isEditing = editingPlotId === pl.plotId;
              return (
                <div
                  key={pl.plotId}
                  style={{
                    padding: '7px 8px',
                    borderRadius: '7px',
                    border: '1px solid var(--df-border)',
                    background: pl.isIncorrect ? 'rgba(100, 116, 139, 0.08)' : 'var(--df-bg)',
                    opacity: pl.isIncorrect ? 0.65 : 1,
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '6px',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '6px' }}>
                    <div>
                      <strong>Plot {pl.plotNumber}</strong>{' '}
                      <span style={{ color: 'var(--df-text-soft)' }}>
                        {pl.width && pl.length
                          ? `· ${pl.width} × ${pl.length} ${pl.unit || ''}`
                          : ''}
                        {pl.area ? ` (${pl.area} ${pl.areaUnit || 'sq'})` : ''}
                      </span>
                      <span
                        style={{
                          marginLeft: '6px',
                          fontSize: '9.5px',
                          fontWeight: 700,
                          padding: '1px 5px',
                          borderRadius: '999px',
                          background: pl.source === 'user_corrected' ? 'rgba(22, 163, 74, 0.14)' : 'rgba(37, 99, 235, 0.1)',
                          color: pl.source === 'user_corrected' ? '#16a34a' : '#2563eb',
                        }}
                      >
                        {pl.source === 'user_corrected' ? 'User Corrected' : `Auto p.${pl.pageNumber}`}
                      </span>
                    </div>
                    {!isTerminal && (
                      <div style={{ display: 'flex', gap: '4px' }}>
                        <button
                          type="button"
                          onClick={() => (isEditing ? setEditingPlotId(null) : startEditPlot(pl))}
                          aria-label={`Edit Plot ${pl.plotNumber}`}
                          style={{
                            padding: '2px 6px',
                            borderRadius: '5px',
                            border: '1px solid var(--df-border)',
                            background: 'var(--df-card-bg)',
                            color: 'var(--df-text)',
                            fontSize: '10.5px',
                            cursor: 'pointer',
                            display: 'inline-flex',
                            alignItems: 'center',
                            gap: '3px',
                          }}
                        >
                          <Edit3 style={{ width: '10px', height: '10px' }} /> Edit
                        </button>
                        {!pl.isIncorrect && (
                          <button
                            type="button"
                            onClick={() =>
                              onApplyCorrections(job.jobId, job.revision, [
                                { correctionType: 'mark_incorrect', targetId: pl.plotId },
                              ])
                            }
                            style={{
                              padding: '2px 6px',
                              borderRadius: '5px',
                              border: '1px solid var(--df-border)',
                              background: 'var(--df-card-bg)',
                              color: '#dc2626',
                              fontSize: '10.5px',
                              cursor: 'pointer',
                            }}
                          >
                            Mark Incorrect
                          </button>
                        )}
                      </div>
                    )}
                  </div>

                  {isEditing && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '5px', alignItems: 'center' }}>
                      <input
                        type="text"
                        aria-label="Plot ID"
                        value={plotForm.plotNumber}
                        onChange={(e) => setPlotForm((p) => ({ ...p, plotNumber: e.target.value }))}
                        placeholder="Plot #"
                        style={{ width: '64px', height: '26px', padding: '0 6px', borderRadius: '5px', border: '1px solid var(--df-border-input)', fontSize: '11px' }}
                      />
                      <input
                        type="number"
                        aria-label="Plot Width"
                        value={plotForm.width}
                        onChange={(e) => setPlotForm((p) => ({ ...p, width: e.target.value }))}
                        placeholder="Width"
                        style={{ width: '68px', height: '26px', padding: '0 6px', borderRadius: '5px', border: '1px solid var(--df-border-input)', fontSize: '11px' }}
                      />
                      <span>×</span>
                      <input
                        type="number"
                        aria-label="Plot Length"
                        value={plotForm.length}
                        onChange={(e) => setPlotForm((p) => ({ ...p, length: e.target.value }))}
                        placeholder="Length"
                        style={{ width: '68px', height: '26px', padding: '0 6px', borderRadius: '5px', border: '1px solid var(--df-border-input)', fontSize: '11px' }}
                      />
                      <select
                        aria-label="Plot Unit"
                        value={plotForm.unit}
                        onChange={(e) => setPlotForm((p) => ({ ...p, unit: e.target.value }))}
                        style={{ height: '26px', padding: '0 5px', borderRadius: '5px', border: '1px solid var(--df-border-input)', fontSize: '11px' }}
                      >
                        <option value="ft">ft</option>
                        <option value="m">m</option>
                      </select>
                      <button
                        type="button"
                        onClick={() => handleSavePlotEdit(pl)}
                        disabled={Boolean(busyAction)}
                        style={{
                          height: '26px',
                          padding: '0 9px',
                          borderRadius: '5px',
                          border: 'none',
                          background: 'var(--df-accent)',
                          color: '#fff',
                          fontSize: '11px',
                          fontWeight: 700,
                          cursor: 'pointer',
                          display: 'inline-flex',
                          alignItems: 'center',
                          gap: '4px',
                        }}
                      >
                        <Save style={{ width: '11px', height: '11px' }} /> Save
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Geometry Validation Issues */}
      {issues.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
          <div style={{ fontSize: '11px', fontWeight: 700, color: 'var(--df-text)' }}>
            Geometry Validation ({validation.errorsCount || 0} errors, {validation.warningsCount || 0} warnings)
          </div>
          {issues.slice(0, 6).map((iss) => (
            <div
              key={iss.issueId}
              style={{
                padding: '6px 8px',
                borderRadius: '6px',
                fontSize: '11px',
                border: iss.severity === 'error' ? '1px solid rgba(220, 38, 38, 0.3)' : '1px solid rgba(245, 158, 11, 0.3)',
                background: iss.severity === 'error' ? 'rgba(220, 38, 38, 0.06)' : 'rgba(245, 158, 11, 0.06)',
                color: iss.severity === 'error' ? '#dc2626' : 'var(--df-text-soft)',
              }}
            >
              <strong>[{String(iss.severity || 'warn').toUpperCase()}] {iss.entityId}:</strong> {iss.description}
              {iss.suggestedCorrection && (
                <div style={{ fontSize: '10.5px', color: 'var(--df-text-muted)', marginTop: '2px' }}>
                  Suggestion: {iss.suggestedCorrection}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {/* Action / Validation Error */}
      {(localError || actionError) && (
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', color: '#dc2626', fontSize: '11px' }}>
          <AlertCircle style={{ width: '13px', height: '13px', flexShrink: 0 }} />
          <span>{localError || actionError}</span>
        </div>
      )}

      {/* Footer Actions */}
      {!isProcessing && !isTerminal && job.status !== 'failed' && (
        <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', paddingTop: '2px' }}>
          {!isCompleted && onComplete && (
            <button
              type="button"
              disabled={Boolean(busyAction) || Boolean(validation.blocksAcceptance)}
              onClick={() => onComplete(job.jobId)}
              style={{
                flex: 1,
                padding: '7px 12px',
                borderRadius: '7px',
                border: 'none',
                background: validation.blocksAcceptance ? '#94a3b8' : '#16a34a',
                color: '#fff',
                fontSize: '11.5px',
                fontWeight: 700,
                cursor: busyAction || validation.blocksAcceptance ? 'not-allowed' : 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                justifyContent: 'center',
                gap: '5px',
              }}
            >
              <ShieldCheck style={{ width: '13px', height: '13px' }} />
              {validation.blocksAcceptance ? 'Resolve Errors to Complete' : 'Confirm Land-Plan Review'}
            </button>
          )}
          {isCompleted && (
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', color: '#16a34a', fontWeight: 700, fontSize: '11.5px' }}>
              <CheckCircle2 style={{ width: '14px', height: '14px' }} />
              Reviewed &amp; Validated (v{job.revision})
            </div>
          )}
          {!isCompleted && onCancel && (
            <button
              type="button"
              disabled={Boolean(busyAction)}
              onClick={() => onCancel(job.jobId)}
              style={{
                padding: '7px 10px',
                borderRadius: '7px',
                border: '1px solid var(--df-border)',
                background: 'var(--df-bg)',
                color: 'var(--df-text-soft)',
                fontSize: '11.5px',
                fontWeight: 600,
                cursor: 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
              }}
            >
              <XCircle style={{ width: '13px', height: '13px' }} />
              Cancel
            </button>
          )}
        </div>
      )}
    </div>
  );
}
