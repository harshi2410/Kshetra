import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Loader2,
  Save,
  ShieldCheck,
  Wand2,
  XCircle,
} from 'lucide-react';

const PROJECT_TYPES = ['Residential', 'Commercial', 'Mixed Use', 'Industrial', 'Farm Plots'];
const AREA_UNITS = ['Acres', 'Gunta', 'Hectares', 'Sq. Ft.'];

const STATUS_BADGE = {
  collecting_information: { label: 'Collecting Info', color: '#2563eb', bg: 'rgba(37, 99, 235, 0.12)' },
  needs_clarification: { label: 'Needs Clarification', color: '#d97706', bg: 'rgba(245, 158, 11, 0.14)' },
  ready_for_review: { label: 'Ready for Review', color: '#16a34a', bg: 'rgba(22, 163, 74, 0.14)' },
  awaiting_confirmation: { label: 'Awaiting Confirmation', color: '#16a34a', bg: 'rgba(22, 163, 74, 0.14)' },
  creating: { label: 'Creating…', color: '#2563eb', bg: 'rgba(37, 99, 235, 0.12)' },
  created: { label: 'Created', color: '#16a34a', bg: 'rgba(22, 163, 74, 0.14)' },
  cancelled: { label: 'Cancelled', color: '#64748b', bg: 'rgba(100, 116, 139, 0.14)' },
  failed: { label: 'Failed (Recoverable)', color: '#dc2626', bg: 'rgba(220, 38, 38, 0.12)' },
};

function toEditableState(fields = {}) {
  return {
    name: fields.name ?? '',
    developer: fields.developer ?? '',
    type: fields.type ?? '',
    landClassification: fields.landClassification ?? '',
    cityVillage: fields.cityVillage ?? '',
    taluka: fields.taluka ?? '',
    district: fields.district ?? '',
    state: fields.state ?? '',
    pincode: fields.pincode ?? '',
    surveyNumbersText: Array.isArray(fields.surveyNumbers)
      ? fields.surveyNumbers.join(', ')
      : (fields.surveyNumbers ?? ''),
    grossArea: fields.grossArea !== null && fields.grossArea !== undefined ? String(fields.grossArea) : '',
    areaUnit: fields.areaUnit ?? '',
    description: fields.description ?? '',
    approvingAuthority: fields.approvingAuthority ?? '',
    reraNo: fields.reraNo ?? '',
    baseRatePerSqFt: fields.baseRatePerSqFt !== null && fields.baseRatePerSqFt !== undefined ? String(fields.baseRatePerSqFt) : '',
    priceMin: fields.priceMin !== null && fields.priceMin !== undefined ? String(fields.priceMin) : '',
    priceMax: fields.priceMax !== null && fields.priceMax !== undefined ? String(fields.priceMax) : '',
    startDate: fields.startDate ?? '',
    expectedCompletion: fields.expectedCompletion ?? '',
    latitude: fields.latitude !== null && fields.latitude !== undefined ? String(fields.latitude) : '',
    longitude: fields.longitude !== null && fields.longitude !== undefined ? String(fields.longitude) : '',
    status: fields.status ?? 'DRAFT',
  };
}

function serializeForPatch(form) {
  const surveys = form.surveyNumbersText
    .split(/[,;\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);

  return {
    name: form.name.trim() || null,
    developer: form.developer.trim() || null,
    type: form.type || null,
    landClassification: form.landClassification.trim() || null,
    cityVillage: form.cityVillage.trim() || null,
    taluka: form.taluka.trim() || null,
    district: form.district.trim() || null,
    state: form.state.trim() || null,
    pincode: form.pincode.trim() || null,
    surveyNumbers: surveys,
    grossArea: form.grossArea.trim() === '' ? null : Number(form.grossArea),
    areaUnit: form.areaUnit || null,
    description: form.description.trim() || null,
    approvingAuthority: form.approvingAuthority.trim() || null,
    reraNo: form.reraNo.trim() || null,
    baseRatePerSqFt: form.baseRatePerSqFt.trim() === '' ? null : Number(form.baseRatePerSqFt),
    priceMin: form.priceMin.trim() === '' ? null : Number(form.priceMin),
    priceMax: form.priceMax.trim() === '' ? null : Number(form.priceMax),
    startDate: form.startDate.trim() || null,
    expectedCompletion: form.expectedCompletion.trim() || null,
    latitude: form.latitude.trim() === '' ? null : Number(form.latitude),
    longitude: form.longitude.trim() === '' ? null : Number(form.longitude),
    status: form.status || 'DRAFT',
  };
}

export default function ProjectDraftCard({
  draft,
  isStale = false,
  busyAction = null,
  actionError = null,
  onSaveEdits,
  onConfirm,
  onCancel,
}) {
  const [form, setForm] = useState(() => toEditableState(draft?.fields));
  const [showOptional, setShowOptional] = useState(() => {
    const errs = draft?.validation_errors || {};
    const f = draft?.fields || {};
    return Boolean(
      errs.reraNo || errs.baseRatePerSqFt || errs.priceMin || errs.priceMax ||
      errs.startDate || errs.expectedCompletion || errs.latitude || errs.longitude ||
      f.reraNo || f.baseRatePerSqFt
    );
  });

  useEffect(() => {
    setForm(toEditableState(draft?.fields));
  }, [draft?.draft_id, draft?.draft_version, draft?.fields]);

  const baseline = useMemo(() => toEditableState(draft?.fields), [draft?.fields]);
  const isDirty = useMemo(
    () => Object.keys(baseline).some((k) => form[k] !== baseline[k]),
    [form, baseline]
  );

  if (!draft) return null;

  const statusMeta = STATUS_BADGE[draft.status] || STATUS_BADGE.collecting_information;
  const validationErrors = draft.validation_errors || {};
  const missingFields = draft.missing_fields || [];
  const fieldLabels = draft.field_labels || {};
  const isTerminal = draft.status === 'created' || draft.status === 'cancelled';
  const readOnly = isStale || isTerminal || busyAction !== null;

  const updateField = (key, val) => {
    setForm((prev) => ({ ...prev, [key]: val }));
  };

  const inputStyle = (hasErr) => ({
    width: '100%',
    padding: '5px 8px',
    borderRadius: '6px',
    border: `1px solid ${hasErr ? '#dc2626' : 'var(--df-border)'}`,
    background: readOnly ? 'var(--df-bg)' : 'var(--df-card-bg)',
    color: 'var(--df-text)',
    fontSize: '11.5px',
    boxSizing: 'border-box',
    outline: 'none',
  });

  const labelStyle = (isMissing) => ({
    display: 'block',
    fontSize: '10px',
    fontWeight: 700,
    color: isMissing ? '#d97706' : 'var(--df-text-muted)',
    textTransform: 'uppercase',
    letterSpacing: '0.03em',
    marginBottom: '3px',
  });

  const renderErr = (key) =>
    validationErrors[key] ? (
      <div style={{ color: '#dc2626', fontSize: '10px', marginTop: '2px', fontWeight: 600 }}>
        {validationErrors[key]}
      </div>
    ) : null;

  const generalErrors = Object.entries(validationErrors).filter(([k]) => k.startsWith('__'));

  return (
    <div
      data-testid="project-draft-card"
      style={{
        width: '100%',
        borderRadius: '10px',
        border: '1px solid rgba(159, 18, 57, 0.28)',
        background: 'var(--df-bg)',
        padding: '12px',
        display: 'flex',
        flexDirection: 'column',
        gap: '10px',
        opacity: isStale ? 0.72 : 1,
      }}
    >
      {/* Header */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
        <span style={{
          fontSize: '11px',
          fontWeight: 800,
          color: 'var(--df-accent)',
          textTransform: 'uppercase',
          letterSpacing: '0.05em',
          display: 'flex',
          alignItems: 'center',
          gap: '5px',
        }}>
          <Wand2 style={{ width: '13px', height: '13px' }} />
          Project Draft · v{draft.draft_version}
        </span>

        <span
          data-testid="draft-status-badge"
          style={{
            fontSize: '10px',
            fontWeight: 800,
            padding: '2px 8px',
            borderRadius: '999px',
            background: statusMeta.bg,
            color: statusMeta.color,
            border: `1px solid ${statusMeta.color}33`,
          }}
        >
          {isStale ? 'Superseded' : statusMeta.label}
        </span>
      </div>

      {/* Missing required fields summary */}
      {missingFields.length > 0 && !isTerminal && (
        <div
          data-testid="draft-missing-fields"
          style={{
            padding: '7px 9px',
            borderRadius: '7px',
            background: 'rgba(245, 158, 11, 0.1)',
            border: '1px solid rgba(245, 158, 11, 0.35)',
            fontSize: '11px',
            color: 'var(--df-text)',
          }}
        >
          <strong style={{ color: '#b45309' }}>Missing required fields:</strong>{' '}
          {missingFields.map((m) => fieldLabels[m] || m).join(', ')}
        </div>
      )}

      {/* General / contradiction / recoverable errors */}
      {(generalErrors.length > 0 || draft.last_error || actionError) && (
        <div
          role="alert"
          style={{
            padding: '7px 9px',
            borderRadius: '7px',
            background: 'rgba(220, 38, 38, 0.09)',
            border: '1px solid rgba(220, 38, 38, 0.3)',
            color: '#b91c1c',
            fontSize: '11px',
            display: 'flex',
            flexDirection: 'column',
            gap: '3px',
          }}
        >
          {generalErrors.map(([k, msg]) => (
            <div key={k} style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
              <AlertCircle style={{ width: '12px', height: '12px', flexShrink: 0 }} />
              <span>{msg}</span>
            </div>
          ))}
          {draft.last_error && <div>{draft.last_error}</div>}
          {actionError && <div>{actionError}</div>}
        </div>
      )}

      {/* Required Fields Form */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' }}>
        <div>
          <label htmlFor={`draft-name-${draft.draft_id}-${draft.draft_version}`} style={labelStyle(missingFields.includes('name'))}>
            Project Name *
          </label>
          <input
            id={`draft-name-${draft.draft_id}-${draft.draft_version}`}
            aria-label="Project Name"
            value={form.name}
            disabled={readOnly}
            onChange={(e) => updateField('name', e.target.value)}
            placeholder="e.g. Green Valley"
            style={inputStyle(Boolean(validationErrors.name))}
          />
          {renderErr('name')}
        </div>

        <div>
          <label htmlFor={`draft-dev-${draft.draft_id}-${draft.draft_version}`} style={labelStyle(missingFields.includes('developer'))}>
            Developer Entity *
          </label>
          <input
            id={`draft-dev-${draft.draft_id}-${draft.draft_version}`}
            aria-label="Developer Entity"
            value={form.developer}
            disabled={readOnly}
            onChange={(e) => updateField('developer', e.target.value)}
            placeholder="e.g. Vidarbha Infra"
            style={inputStyle(Boolean(validationErrors.developer))}
          />
          {renderErr('developer')}
        </div>

        <div>
          <label htmlFor={`draft-type-${draft.draft_id}-${draft.draft_version}`} style={labelStyle(missingFields.includes('type'))}>
            Project Type *
          </label>
          <select
            id={`draft-type-${draft.draft_id}-${draft.draft_version}`}
            aria-label="Project Type"
            value={form.type}
            disabled={readOnly}
            onChange={(e) => updateField('type', e.target.value)}
            style={inputStyle(Boolean(validationErrors.type))}
          >
            <option value="">Select type…</option>
            {PROJECT_TYPES.map((t) => (
              <option key={t} value={t}>{t}</option>
            ))}
          </select>
          {renderErr('type')}
        </div>

        <div>
          <label htmlFor={`draft-lc-${draft.draft_id}-${draft.draft_version}`} style={labelStyle(missingFields.includes('landClassification'))}>
            Land Classification *
          </label>
          <input
            id={`draft-lc-${draft.draft_id}-${draft.draft_version}`}
            aria-label="Land Classification"
            value={form.landClassification}
            disabled={readOnly}
            onChange={(e) => updateField('landClassification', e.target.value)}
            placeholder="e.g. N.A. Residential"
            style={inputStyle(Boolean(validationErrors.landClassification))}
          />
          {renderErr('landClassification')}
        </div>

        <div>
          <label htmlFor={`draft-area-${draft.draft_id}-${draft.draft_version}`} style={labelStyle(missingFields.includes('grossArea'))}>
            Gross Land Area *
          </label>
          <input
            id={`draft-area-${draft.draft_id}-${draft.draft_version}`}
            aria-label="Gross Land Area"
            type="number"
            step="any"
            value={form.grossArea}
            disabled={readOnly}
            onChange={(e) => updateField('grossArea', e.target.value)}
            placeholder="e.g. 5"
            style={inputStyle(Boolean(validationErrors.grossArea))}
          />
          {renderErr('grossArea')}
        </div>

        <div>
          <label htmlFor={`draft-unit-${draft.draft_id}-${draft.draft_version}`} style={labelStyle(missingFields.includes('areaUnit'))}>
            Area Unit *
          </label>
          <select
            id={`draft-unit-${draft.draft_id}-${draft.draft_version}`}
            aria-label="Area Unit"
            value={form.areaUnit}
            disabled={readOnly}
            onChange={(e) => updateField('areaUnit', e.target.value)}
            style={inputStyle(Boolean(validationErrors.areaUnit))}
          >
            <option value="">Select unit…</option>
            {AREA_UNITS.map((u) => (
              <option key={u} value={u}>{u}</option>
            ))}
            {form.areaUnit && !AREA_UNITS.includes(form.areaUnit) && (
              <option value={form.areaUnit}>{form.areaUnit}</option>
            )}
          </select>
          {renderErr('areaUnit')}
        </div>

        <div>
          <label htmlFor={`draft-city-${draft.draft_id}-${draft.draft_version}`} style={labelStyle(missingFields.includes('cityVillage'))}>
            City / Village *
          </label>
          <input
            id={`draft-city-${draft.draft_id}-${draft.draft_version}`}
            aria-label="City / Village"
            value={form.cityVillage}
            disabled={readOnly}
            onChange={(e) => updateField('cityVillage', e.target.value)}
            placeholder="e.g. Nagpur"
            style={inputStyle(Boolean(validationErrors.cityVillage))}
          />
          {renderErr('cityVillage')}
        </div>

        <div>
          <label htmlFor={`draft-taluka-${draft.draft_id}-${draft.draft_version}`} style={labelStyle(missingFields.includes('taluka'))}>
            Taluka *
          </label>
          <input
            id={`draft-taluka-${draft.draft_id}-${draft.draft_version}`}
            aria-label="Taluka"
            value={form.taluka}
            disabled={readOnly}
            onChange={(e) => updateField('taluka', e.target.value)}
            placeholder="e.g. Nagpur"
            style={inputStyle(Boolean(validationErrors.taluka))}
          />
          {renderErr('taluka')}
        </div>

        <div>
          <label htmlFor={`draft-district-${draft.draft_id}-${draft.draft_version}`} style={labelStyle(missingFields.includes('district'))}>
            District *
          </label>
          <input
            id={`draft-district-${draft.draft_id}-${draft.draft_version}`}
            aria-label="District"
            value={form.district}
            disabled={readOnly}
            onChange={(e) => updateField('district', e.target.value)}
            placeholder="e.g. Nagpur"
            style={inputStyle(Boolean(validationErrors.district))}
          />
          {renderErr('district')}
        </div>

        <div>
          <label htmlFor={`draft-state-${draft.draft_id}-${draft.draft_version}`} style={labelStyle(missingFields.includes('state'))}>
            State *
          </label>
          <input
            id={`draft-state-${draft.draft_id}-${draft.draft_version}`}
            aria-label="State"
            value={form.state}
            disabled={readOnly}
            onChange={(e) => updateField('state', e.target.value)}
            placeholder="e.g. Maharashtra"
            style={inputStyle(Boolean(validationErrors.state))}
          />
          {renderErr('state')}
        </div>

        <div>
          <label htmlFor={`draft-pin-${draft.draft_id}-${draft.draft_version}`} style={labelStyle(missingFields.includes('pincode'))}>
            6-Digit Pincode *
          </label>
          <input
            id={`draft-pin-${draft.draft_id}-${draft.draft_version}`}
            aria-label="Pincode"
            value={form.pincode}
            disabled={readOnly}
            onChange={(e) => updateField('pincode', e.target.value)}
            placeholder="e.g. 440025"
            style={inputStyle(Boolean(validationErrors.pincode))}
          />
          {renderErr('pincode')}
        </div>

        <div>
          <label htmlFor={`draft-surveys-${draft.draft_id}-${draft.draft_version}`} style={labelStyle(missingFields.includes('surveyNumbers'))}>
            Survey / Gut Numbers *
          </label>
          <input
            id={`draft-surveys-${draft.draft_id}-${draft.draft_version}`}
            aria-label="Survey Numbers"
            value={form.surveyNumbersText}
            disabled={readOnly}
            onChange={(e) => updateField('surveyNumbersText', e.target.value)}
            placeholder="e.g. Gut No. 45/1, 45/2"
            style={inputStyle(Boolean(validationErrors.surveyNumbers))}
          />
          {renderErr('surveyNumbers')}
        </div>
      </div>

      {draft.fields?.computedAreaSqft && (
        <div style={{ fontSize: '10.5px', color: 'var(--df-text-muted)' }}>
          Computed Area: <strong>{Number(draft.fields.computedAreaSqft).toLocaleString()} sq.ft</strong>{' '}
          ({Number(draft.fields.computedAreaSqm || 0).toLocaleString()} sq.m)
        </div>
      )}

      {/* Optional Fields Toggle */}
      <button
        type="button"
        onClick={() => setShowOptional((v) => !v)}
        style={{
          alignSelf: 'flex-start',
          background: 'transparent',
          border: 'none',
          padding: 0,
          color: 'var(--df-accent)',
          fontSize: '11px',
          fontWeight: 700,
          cursor: 'pointer',
          display: 'inline-flex',
          alignItems: 'center',
          gap: '4px',
        }}
      >
        {showOptional ? <ChevronUp style={{ width: '13px', height: '13px' }} /> : <ChevronDown style={{ width: '13px', height: '13px' }} />}
        {showOptional ? 'Hide optional fields' : 'Show optional fields (RERA, Authority, Pricing, Dates)'}
      </button>

      {showOptional && (
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' }}>
          <div style={{ gridColumn: '1 / -1' }}>
            <label style={labelStyle(false)}>Description</label>
            <input
              aria-label="Description"
              value={form.description}
              disabled={readOnly}
              onChange={(e) => updateField('description', e.target.value)}
              placeholder="Optional project overview"
              style={inputStyle(Boolean(validationErrors.description))}
            />
          </div>
          <div>
            <label style={labelStyle(false)}>Approving Authority</label>
            <input
              aria-label="Approving Authority"
              value={form.approvingAuthority}
              disabled={readOnly}
              onChange={(e) => updateField('approvingAuthority', e.target.value)}
              placeholder="e.g. NMC / NIT"
              style={inputStyle(Boolean(validationErrors.approvingAuthority))}
            />
          </div>
          <div>
            <label style={labelStyle(false)}>RERA Number</label>
            <input
              aria-label="RERA Number"
              value={form.reraNo}
              disabled={readOnly}
              onChange={(e) => updateField('reraNo', e.target.value)}
              placeholder="e.g. P50500012345"
              style={inputStyle(Boolean(validationErrors.reraNo))}
            />
            {renderErr('reraNo')}
          </div>
          <div>
            <label style={labelStyle(false)}>Base Rate / Sq.Ft (INR)</label>
            <input
              aria-label="Base Rate"
              type="number"
              step="any"
              value={form.baseRatePerSqFt}
              disabled={readOnly}
              onChange={(e) => updateField('baseRatePerSqFt', e.target.value)}
              style={inputStyle(Boolean(validationErrors.baseRatePerSqFt))}
            />
            {renderErr('baseRatePerSqFt')}
          </div>
          <div>
            <label style={labelStyle(false)}>Initial Status</label>
            <select
              aria-label="Initial Status"
              value={form.status}
              disabled={readOnly}
              onChange={(e) => updateField('status', e.target.value)}
              style={inputStyle(Boolean(validationErrors.status))}
            >
              <option value="DRAFT">DRAFT</option>
              <option value="Active">Active</option>
              <option value="Planning">Planning</option>
              <option value="Upcoming">Upcoming</option>
            </select>
          </div>
          <div>
            <label style={labelStyle(false)}>Price Min (INR)</label>
            <input
              aria-label="Price Min"
              type="number"
              step="any"
              value={form.priceMin}
              disabled={readOnly}
              onChange={(e) => updateField('priceMin', e.target.value)}
              style={inputStyle(Boolean(validationErrors.priceMin))}
            />
            {renderErr('priceMin')}
          </div>
          <div>
            <label style={labelStyle(false)}>Price Max (INR)</label>
            <input
              aria-label="Price Max"
              type="number"
              step="any"
              value={form.priceMax}
              disabled={readOnly}
              onChange={(e) => updateField('priceMax', e.target.value)}
              style={inputStyle(Boolean(validationErrors.priceMax))}
            />
            {renderErr('priceMax')}
          </div>
          <div>
            <label style={labelStyle(false)}>Start Date</label>
            <input
              aria-label="Start Date"
              type="date"
              value={form.startDate}
              disabled={readOnly}
              onChange={(e) => updateField('startDate', e.target.value)}
              style={inputStyle(Boolean(validationErrors.startDate))}
            />
            {renderErr('startDate')}
          </div>
          <div>
            <label style={labelStyle(false)}>Expected Completion</label>
            <input
              aria-label="Expected Completion"
              type="date"
              value={form.expectedCompletion}
              disabled={readOnly}
              onChange={(e) => updateField('expectedCompletion', e.target.value)}
              style={inputStyle(Boolean(validationErrors.expectedCompletion))}
            />
            {renderErr('expectedCompletion')}
          </div>
        </div>
      )}

      {/* Dirty / Unsaved edits warning */}
      {isDirty && !isStale && !isTerminal && (
        <div style={{ fontSize: '10.5px', color: '#b45309', fontWeight: 600 }}>
          You have unsaved edits. Click "Save & Revalidate" before confirming.
        </div>
      )}

      {/* Actions */}
      {!isStale && !isTerminal && (
        <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', paddingTop: '2px' }}>
          <button
            type="button"
            disabled={busyAction !== null}
            onClick={() => onSaveEdits(draft.draft_id, draft.draft_version, serializeForPatch(form))}
            style={{
              padding: '7px 11px',
              borderRadius: '7px',
              border: '1px solid var(--df-border)',
              background: 'var(--df-card-bg)',
              color: 'var(--df-text)',
              fontSize: '11.5px',
              fontWeight: 700,
              cursor: busyAction !== null ? 'not-allowed' : 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: '5px',
            }}
          >
            {busyAction === 'saving' ? (
              <><Loader2 style={{ width: '13px', height: '13px', animation: 'spin 1s linear infinite' }} /> Validating…</>
            ) : (
              <><Save style={{ width: '13px', height: '13px' }} /> Save & Revalidate</>
            )}
          </button>

          <button
            type="button"
            disabled={!draft.can_confirm || isDirty || busyAction !== null}
            onClick={() => onConfirm(draft.draft_id, draft.draft_version)}
            style={{
              flex: 1,
              minWidth: '150px',
              padding: '7px 12px',
              borderRadius: '7px',
              border: 'none',
              background: !draft.can_confirm || isDirty ? 'rgba(159, 18, 57, 0.35)' : 'var(--df-accent)',
              color: '#fff',
              fontSize: '11.5px',
              fontWeight: 700,
              cursor: !draft.can_confirm || isDirty || busyAction !== null ? 'not-allowed' : 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: '5px',
            }}
          >
            {busyAction === 'confirming' ? (
              <><Loader2 style={{ width: '13px', height: '13px', animation: 'spin 1s linear infinite' }} /> Creating Project…</>
            ) : (
              <><ShieldCheck style={{ width: '13px', height: '13px' }} /> Confirm & Create Project</>
            )}
          </button>

          <button
            type="button"
            disabled={busyAction !== null}
            onClick={() => onCancel(draft.draft_id)}
            style={{
              padding: '7px 10px',
              borderRadius: '7px',
              border: '1px solid var(--df-border)',
              background: 'transparent',
              color: 'var(--df-text-muted)',
              fontSize: '11.5px',
              fontWeight: 600,
              cursor: busyAction !== null ? 'not-allowed' : 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: '4px',
            }}
          >
            <XCircle style={{ width: '13px', height: '13px' }} /> Cancel
          </button>
        </div>
      )}

      {draft.status === 'created' && draft.created_project_id && (
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', color: '#16a34a', fontSize: '11.5px', fontWeight: 700 }}>
          <CheckCircle2 style={{ width: '14px', height: '14px' }} />
          Created Project ID: {draft.created_project_id}
        </div>
      )}
    </div>
  );
}
