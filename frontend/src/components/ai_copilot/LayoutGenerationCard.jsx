import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  Compass,
  Layers,
  Maximize2,
  ShieldCheck,
  SlidersHorizontal,
  XCircle,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';

const LIFECYCLE_META = {
  generating: { label: 'Generating', color: '#2563eb', bg: 'rgba(37, 99, 235, 0.12)' },
  generated: { label: 'Generated', color: '#2563eb', bg: 'rgba(37, 99, 235, 0.12)' },
  validation_failed: { label: 'Validation Failed', color: '#dc2626', bg: 'rgba(220, 38, 38, 0.12)' },
  needs_review: { label: 'Needs Review', color: '#d97706', bg: 'rgba(245, 158, 11, 0.14)' },
  awaiting_approval: { label: 'Awaiting Approval', color: '#d97706', bg: 'rgba(245, 158, 11, 0.14)' },
  approved: { label: 'Approved', color: '#16a34a', bg: 'rgba(22, 163, 74, 0.14)' },
  rejected: { label: 'Rejected', color: '#dc2626', bg: 'rgba(220, 38, 38, 0.12)' },
  superseded: { label: 'Superseded', color: '#64748b', bg: 'rgba(100, 116, 139, 0.14)' },
  failed: { label: 'Failed', color: '#dc2626', bg: 'rgba(220, 38, 38, 0.12)' },
};

const QUICK_MOD_CHIPS = [
  { label: '+ Wider roads', prompt: 'Increase the road width' },
  { label: '+ More open space', prompt: 'Allocate more space for open areas' },
  { label: '+ Larger plots', prompt: 'Regenerate with larger plots' },
  { label: '+ Uniform plots', prompt: 'Make the plots more uniform' },
];

export default function LayoutGenerationCard({
  layout,
  busyAction = null,
  actionError = null,
  onSelectAlternative,
  onModifyLayout,
  onApproveLayout,
  onRejectLayout,
  onInspectRevision,
}) {
  const alternatives = useMemo(() => layout?.alternatives || [], [layout?.alternatives]);
  const [activeAltId, setActiveAltId] = useState(
    layout?.selectedAlternativeId || alternatives[0]?.alternativeId || null
  );
  const [selectedPlot, setSelectedPlot] = useState(null);
  const [zoom, setZoom] = useState(1);
  const [showCompare, setShowCompare] = useState(false);
  const [showConstraints, setShowConstraints] = useState(false);
  const [syncToInventory, setSyncToInventory] = useState(false);

  const layoutKey = `${layout?.layoutId || ''}:${layout?.revision || ''}:${layout?.selectedAlternativeId || ''}`;
  const prevLayoutKeyRef = useRef(layoutKey);

  useEffect(() => {
    if (prevLayoutKeyRef.current !== layoutKey) {
      prevLayoutKeyRef.current = layoutKey;
      const nextId = layout?.selectedAlternativeId || alternatives[0]?.alternativeId || null;
      setActiveAltId(nextId);
      setSelectedPlot(null);
      setZoom(1);
    }
  }, [layoutKey, layout?.selectedAlternativeId, alternatives]);

  const activeAlt = useMemo(() => {
    return alternatives.find((a) => a.alternativeId === activeAltId) || alternatives[0] || null;
  }, [alternatives, activeAltId]);

  const renderedSvgHtml = useMemo(() => {
    if (!activeAlt?.svgContent) return null;
    return {
      __html: activeAlt.svgContent.replace(
        /<svg/i,
        '<svg style="width:100%;height:100%;display:block;"'
      ),
    };
  }, [activeAlt?.svgContent]);

  if (!layout) return null;

  const lifecycle = LIFECYCLE_META[layout.status] || LIFECYCLE_META.awaiting_approval;
  const isApproved = layout.status === 'approved';
  const isRejected = layout.status === 'rejected';
  const isSuperseded = layout.status === 'superseded';
  const metrics = activeAlt?.metrics || {};
  const valReport = activeAlt?.validationReport || layout.validationSummary || {};
  const constraints = layout.constraints || {};
  const comparisonRows = layout.comparison?.rows || [];
  const revisions = layout.revisions || [];
  const canApprove = Boolean(
    activeAlt &&
      valReport.canApprove &&
      !isApproved &&
      !isRejected &&
      !isSuperseded &&
      layout.status !== 'validation_failed'
  );

  const handleSvgClick = (event) => {
    let el = event.target;
    while (el && el !== event.currentTarget) {
      if (el.getAttribute && el.getAttribute('data-plot-number')) {
        break;
      }
      el = el.parentNode;
    }
    const plotNum = el && el.getAttribute ? el.getAttribute('data-plot-number') : null;
    if (!plotNum) return;
    const found = (activeAlt?.plotGeometries || []).find(
      (p) => String(p.plotNumber).toUpperCase() === String(plotNum).toUpperCase()
    );
    if (found) {
      setSelectedPlot(found);
    }
  };

  return (
    <div
      data-testid="layout-generation-card"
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
          <Layers style={{ width: '15px', height: '15px', color: 'var(--df-accent)', flexShrink: 0 }} />
          <div style={{ fontWeight: 800, color: 'var(--df-text)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {layout.projectName || 'Generated 2D Layout'}
          </div>
          <span
            data-testid="layout-revision-badge"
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
            v{layout.revision || 1}
          </span>
        </div>
        <span
          data-testid="layout-status-badge"
          style={{
            fontSize: '10px',
            fontWeight: 800,
            padding: '2px 8px',
            borderRadius: '999px',
            background: lifecycle.bg,
            color: lifecycle.color,
            flexShrink: 0,
          }}
        >
          {lifecycle.label}
        </span>
      </div>

      {/* Provenance & Revision switcher */}
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: '6px', fontSize: '11px', color: 'var(--df-text-muted)' }}>
        <span>
          ID `{layout.layoutId}` · {layout.inputIR?.boundarySource || 'boundary'}
          {layout.sourceLandPlanJobId ? ` · Plan ${layout.sourceLandPlanJobId}` : ''}
        </span>
        {revisions.length > 1 && onInspectRevision && (
          <select
            aria-label="Inspect layout revision"
            value={layout.revision}
            onChange={(e) => onInspectRevision(layout.layoutId, Number(e.target.value))}
            style={{
              height: '24px',
              padding: '0 6px',
              borderRadius: '6px',
              border: '1px solid var(--df-border)',
              background: 'var(--df-bg)',
              color: 'var(--df-text)',
              fontSize: '11px',
            }}
          >
            {revisions.map((rev) => (
              <option key={rev.revisionNumber} value={rev.revisionNumber}>
                v{rev.revisionNumber} ({rev.status})
              </option>
            ))}
          </select>
        )}
      </div>

      {/* Alternative Tabs + Compare Toggle */}
      {alternatives.length > 0 && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '5px', alignItems: 'center', justifyContent: 'space-between' }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '5px' }}>
            {alternatives.map((alt) => {
              const isSelected = activeAlt?.alternativeId === alt.alternativeId;
              return (
                <button
                  key={alt.alternativeId}
                  type="button"
                  data-testid={`alt-tab-${alt.alternativeCode}`}
                  onClick={() => {
                    setActiveAltId(alt.alternativeId);
                    setSelectedPlot(null);
                    if (onSelectAlternative && !isApproved && !isSuperseded) {
                      onSelectAlternative(layout.layoutId, alt.alternativeId, layout.revision);
                    }
                  }}
                  style={{
                    padding: '4px 9px',
                    borderRadius: '6px',
                    border: isSelected ? '1px solid var(--df-accent)' : '1px solid var(--df-border)',
                    background: isSelected ? 'var(--df-accent)' : 'var(--df-bg)',
                    color: isSelected ? '#ffffff' : 'var(--df-text-soft)',
                    fontSize: '11px',
                    fontWeight: 700,
                    cursor: 'pointer',
                  }}
                >
                  Alt {alt.alternativeCode} ({alt.metrics?.plotCount || 0} plots)
                </button>
              );
            })}
          </div>
          {alternatives.length > 1 && (
            <button
              type="button"
              onClick={() => setShowCompare((v) => !v)}
              style={{
                padding: '4px 8px',
                borderRadius: '6px',
                border: '1px solid var(--df-border)',
                background: 'var(--df-bg)',
                color: 'var(--df-text-soft)',
                fontSize: '10.5px',
                fontWeight: 600,
                cursor: 'pointer',
              }}
            >
              {showCompare ? 'Hide Comparison' : 'Compare Alternatives'}
            </button>
          )}
        </div>
      )}

      {/* Alternatives Comparison Table */}
      {showCompare && comparisonRows.length > 0 && (
        <div style={{ overflowX: 'auto', borderRadius: '8px', border: '1px solid var(--df-border)', background: 'var(--df-bg)' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '10.5px', textAlign: 'left' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--df-border)', color: 'var(--df-text-muted)' }}>
                <th style={{ padding: '5px 6px' }}>Alt</th>
                <th style={{ padding: '5px 6px' }}>Plots</th>
                <th style={{ padding: '5px 6px' }}>Util %</th>
                <th style={{ padding: '5px 6px' }}>Road (sqft)</th>
                <th style={{ padding: '5px 6px' }}>Open (sqft)</th>
                <th style={{ padding: '5px 6px' }}>Status</th>
              </tr>
            </thead>
            <tbody>
              {comparisonRows.map((row) => (
                <tr key={row.alternativeId} style={{ borderBottom: '1px solid var(--df-border)' }}>
                  <td style={{ padding: '5px 6px', fontWeight: 700 }}>{row.alternativeCode}</td>
                  <td style={{ padding: '5px 6px' }}>{row.plotCount}</td>
                  <td style={{ padding: '5px 6px' }}>{row.landUtilizationPercent}%</td>
                  <td style={{ padding: '5px 6px' }}>{Math.round(row.roadAreaSqft).toLocaleString()}</td>
                  <td style={{ padding: '5px 6px' }}>{Math.round(row.openSpaceAreaSqft).toLocaleString()}</td>
                  <td style={{ padding: '5px 6px' }}>{row.validationStatus}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* 2D Layout SVG Renderer (Backend Geometry Only) */}
      {activeAlt?.svgContent && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '5px' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <span style={{ fontSize: '11px', fontWeight: 700, color: 'var(--df-text)' }}>
              {activeAlt.title}
            </span>
            <div style={{ display: 'flex', gap: '4px' }}>
              <button
                type="button"
                aria-label="Zoom out layout"
                onClick={() => setZoom((z) => Math.max(0.8, Number((z - 0.25).toFixed(2))))}
                style={{ padding: '2px 6px', borderRadius: '5px', border: '1px solid var(--df-border)', background: 'var(--df-bg)', color: 'var(--df-text)', cursor: 'pointer' }}
              >
                <ZoomOut style={{ width: '12px', height: '12px' }} />
              </button>
              <button
                type="button"
                aria-label="Zoom in layout"
                onClick={() => setZoom((z) => Math.min(2.5, Number((z + 0.25).toFixed(2))))}
                style={{ padding: '2px 6px', borderRadius: '5px', border: '1px solid var(--df-border)', background: 'var(--df-bg)', color: 'var(--df-text)', cursor: 'pointer' }}
              >
                <ZoomIn style={{ width: '12px', height: '12px' }} />
              </button>
              <button
                type="button"
                aria-label="Reset zoom"
                onClick={() => setZoom(1)}
                style={{ padding: '2px 6px', borderRadius: '5px', border: '1px solid var(--df-border)', background: 'var(--df-bg)', color: 'var(--df-text)', cursor: 'pointer' }}
              >
                <Maximize2 style={{ width: '12px', height: '12px' }} />
              </button>
            </div>
          </div>

          <div
            data-testid="layout-svg-viewport"
            onClick={handleSvgClick}
            style={{
              width: '100%',
              height: '220px',
              borderRadius: '8px',
              overflow: 'auto',
              border: '1px solid var(--df-border)',
              background: '#090e17',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <div
              style={{
                width: `${zoom * 100}%`,
                height: `${zoom * 100}%`,
                minWidth: '100%',
                minHeight: '100%',
              }}
              dangerouslySetInnerHTML={renderedSvgHtml}
            />
          </div>
          <div style={{ fontSize: '10px', color: 'var(--df-text-muted)' }}>
            Click any plot polygon to inspect plot dimensions, area, and road frontage.
          </div>
        </div>
      )}

      {/* Selected Plot Inspector */}
      {selectedPlot && (
        <div
          data-testid="selected-plot-inspector"
          style={{
            padding: '8px 10px',
            borderRadius: '8px',
            border: '1px solid var(--df-accent)',
            background: 'var(--df-bg)',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: '8px',
            fontSize: '11px',
          }}
        >
          <div>
            <div style={{ fontWeight: 800, color: 'var(--df-text)' }}>
              Plot {selectedPlot.plotNumber} {selectedPlot.isCorner ? '· Corner Plot' : ''}
            </div>
            <div style={{ color: 'var(--df-text-soft)' }}>
              {selectedPlot.dimensionsDisplay || selectedPlot.dimensions} · {Math.round(selectedPlot.areaSqft).toLocaleString()} sqft ({selectedPlot.areaSqm} sqm)
            </div>
            <div style={{ color: 'var(--df-text-muted)' }}>
              <Compass style={{ width: '10px', height: '10px', display: 'inline', marginRight: '3px' }} />
              {selectedPlot.facing} · Road: {selectedPlot.roadName}
            </div>
          </div>
          <button
            type="button"
            onClick={() => setSelectedPlot(null)}
            style={{ padding: '2px 7px', borderRadius: '5px', border: '1px solid var(--df-border)', background: 'var(--df-card-bg)', color: 'var(--df-text-muted)', fontSize: '10px', cursor: 'pointer' }}
          >
            Close
          </button>
        </div>
      )}

      {/* Metrics Summary */}
      {activeAlt && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: '6px', textAlign: 'center' }}>
          <div style={{ padding: '6px', borderRadius: '6px', background: 'var(--df-bg)', border: '1px solid var(--df-border)' }}>
            <div style={{ fontSize: '10px', color: 'var(--df-text-muted)' }}>PLOTS</div>
            <div style={{ fontSize: '13px', fontWeight: 800, color: 'var(--df-text)' }}>{metrics.plotCount || 0}</div>
          </div>
          <div style={{ padding: '6px', borderRadius: '6px', background: 'var(--df-bg)', border: '1px solid var(--df-border)' }}>
            <div style={{ fontSize: '10px', color: 'var(--df-text-muted)' }}>UTILIZATION</div>
            <div style={{ fontSize: '13px', fontWeight: 800, color: 'var(--df-accent)' }}>{metrics.landUtilizationPercent || 0}%</div>
          </div>
          <div style={{ padding: '6px', borderRadius: '6px', background: 'var(--df-bg)', border: '1px solid var(--df-border)' }}>
            <div style={{ fontSize: '10px', color: 'var(--df-text-muted)' }}>OPEN + AMENITY</div>
            <div style={{ fontSize: '13px', fontWeight: 800, color: '#16a34a' }}>
              {((metrics.openSpacePercent || 0) + (metrics.amenityPercent || 0)).toFixed(1)}%
            </div>
          </div>
        </div>
      )}

      {/* Validation & Constraints Summary */}
      <div style={{ padding: '8px 9px', borderRadius: '8px', background: 'var(--df-bg)', border: '1px solid var(--df-border)', fontSize: '11px', display: 'flex', flexDirection: 'column', gap: '4px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <strong>
            Validation: {valReport.status || layout.status} ({valReport.errorsCount || 0} errors, {valReport.warningsCount || 0} warnings)
          </strong>
          <button
            type="button"
            onClick={() => setShowConstraints((v) => !v)}
            style={{
              padding: '2px 7px',
              borderRadius: '5px',
              border: '1px solid var(--df-border)',
              background: 'var(--df-card-bg)',
              color: 'var(--df-text-soft)',
              fontSize: '10px',
              cursor: 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: '4px',
            }}
          >
            <SlidersHorizontal style={{ width: '10px', height: '10px' }} />
            {showConstraints ? 'Hide Constraints' : 'Constraints'}
          </button>
        </div>
        {constraints.complianceBasisNote && (
          <div style={{ color: 'var(--df-text-soft)', fontSize: '10.5px' }}>
            {constraints.complianceBasisNote}
          </div>
        )}
        {(valReport.errors || []).slice(0, 3).map((err, idx) => (
          <div key={idx} style={{ color: '#dc2626', fontSize: '10.5px' }}>
            • [{err.code}] {err.message}
          </div>
        ))}
        {(valReport.warnings || []).slice(0, 2).map((w, idx) => (
          <div key={idx} style={{ color: '#d97706', fontSize: '10.5px' }}>
            • {w.message || w}
          </div>
        ))}
        {showConstraints && (
          <div style={{ marginTop: '4px', display: 'flex', flexDirection: 'column', gap: '3px', borderTop: '1px solid var(--df-border)', paddingTop: '5px' }}>
            {(constraints.constraints || []).map((c) => (
              <div key={c.key} style={{ display: 'flex', justifyContent: 'space-between', fontSize: '10.5px' }}>
                <span>{c.label}: <strong>{c.value} {c.unit || ''}</strong></span>
                <span style={{ color: 'var(--df-text-muted)' }}>{c.source}</span>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Quick NL Modifications */}
      {!isSuperseded && onModifyLayout && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '5px' }}>
          {QUICK_MOD_CHIPS.map((chip) => (
            <button
              key={chip.label}
              type="button"
              disabled={Boolean(busyAction)}
              onClick={() => onModifyLayout(layout.layoutId, chip.prompt, layout.revision)}
              style={{
                padding: '3px 8px',
                borderRadius: '999px',
                border: '1px solid var(--df-border)',
                background: 'var(--df-bg)',
                color: 'var(--df-text-soft)',
                fontSize: '10.5px',
                fontWeight: 600,
                cursor: busyAction ? 'not-allowed' : 'pointer',
              }}
            >
              {chip.label}
            </button>
          ))}
        </div>
      )}

      {/* Action Error */}
      {actionError && (
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', color: '#dc2626', fontSize: '11px' }}>
          <AlertCircle style={{ width: '13px', height: '13px', flexShrink: 0 }} />
          <span>{actionError}</span>
        </div>
      )}

      {/* Explicit Approval / Rejection Footer */}
      {!isApproved && !isRejected && !isSuperseded && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '7px', paddingTop: '2px' }}>
          <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11px', color: 'var(--df-text-soft)', cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={syncToInventory}
              onChange={(e) => setSyncToInventory(e.target.checked)}
            />
            Also save approved plots into project plot inventory
          </label>
          <div style={{ display: 'flex', gap: '8px' }}>
            {onApproveLayout && (
              <button
                type="button"
                data-testid="approve-layout-btn"
                disabled={Boolean(busyAction) || !canApprove}
                onClick={() =>
                  onApproveLayout(layout.layoutId, layout.revision, activeAlt.alternativeId, syncToInventory)
                }
                style={{
                  flex: 1,
                  padding: '7px 12px',
                  borderRadius: '7px',
                  border: 'none',
                  background: canApprove ? '#16a34a' : '#94a3b8',
                  color: '#ffffff',
                  fontSize: '11.5px',
                  fontWeight: 700,
                  cursor: busyAction || !canApprove ? 'not-allowed' : 'pointer',
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: '5px',
                }}
              >
                <ShieldCheck style={{ width: '13px', height: '13px' }} />
                {busyAction === 'approving' ? 'Approving...' : `Approve Layout (v${layout.revision})`}
              </button>
            )}
            {onRejectLayout && (
              <button
                type="button"
                disabled={Boolean(busyAction)}
                onClick={() => onRejectLayout(layout.layoutId, layout.revision)}
                style={{
                  padding: '7px 10px',
                  borderRadius: '7px',
                  border: '1px solid var(--df-border)',
                  background: 'var(--df-bg)',
                  color: 'var(--df-text-soft)',
                  fontSize: '11.5px',
                  fontWeight: 600,
                  cursor: busyAction ? 'not-allowed' : 'pointer',
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '4px',
                }}
              >
                <XCircle style={{ width: '13px', height: '13px' }} />
                Reject
              </button>
            )}
          </div>
        </div>
      )}

      {isApproved && (
        <div
          data-testid="layout-approved-banner"
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: '6px',
            color: '#16a34a',
            fontWeight: 700,
            fontSize: '11.5px',
          }}
        >
          <CheckCircle2 style={{ width: '14px', height: '14px' }} />
          Layout v{layout.approvedRevision || layout.revision} Approved ({layout.approvedAlternativeId || activeAlt?.alternativeId})
        </div>
      )}
    </div>
  );
}
