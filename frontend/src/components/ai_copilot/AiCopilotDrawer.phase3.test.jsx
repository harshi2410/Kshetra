/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import React from 'react';
import { MemoryRouter } from 'react-router-dom';
import AiCopilotDrawer from './AiCopilotDrawer';
import aiCopilotService from '../../services/aiCopilotService';

describe('AiCopilotDrawer Phase 3 Project Draft & Explicit Confirmation', () => {
  beforeEach(() => {
    localStorage.clear();
    aiCopilotService.resetConversation();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  it('guides user from partial prompt -> editable draft -> validation -> explicit confirmation -> created project', async () => {
    vi.spyOn(aiCopilotService, 'getStatus').mockResolvedValue({
      online: true,
      agentFramework: 'langgraph',
      phase: 'phase3',
      activeProvider: 'openai',
    });

    const initialDraft = {
      draft_id: 'draft_123456',
      conversation_id: 'conv_p3_1',
      workspace_id: 'ws-primary',
      draft_version: 1,
      status: 'needs_clarification',
      fields: {
        name: 'Green Valley',
        type: 'Residential',
        landClassification: 'N.A. Residential',
        cityVillage: 'Nagpur',
        taluka: 'Nagpur',
        district: 'Nagpur',
        state: 'Maharashtra',
        grossArea: 5,
        areaUnit: 'Acres',
        surveyNumbers: [],
      },
      missing_fields: ['developer', 'pincode', 'surveyNumbers'],
      validation_errors: {},
      warnings: ['Noted your target of 120 plots.'],
      field_labels: {
        developer: 'Developer / Builder Entity',
        pincode: '6-digit PIN Code',
        surveyNumbers: 'Survey / Gut / Khasra Numbers',
      },
      can_confirm: false,
      confirmation_required: true,
    };

    const invalidDraftV2 = {
      ...initialDraft,
      draft_version: 2,
      status: 'needs_clarification',
      fields: {
        ...initialDraft.fields,
        developer: 'Vidarbha Infra',
        pincode: '4400',
        surveyNumbers: ['Gut No. 45/1'],
      },
      missing_fields: [],
      validation_errors: {
        pincode: 'Pincode must be a valid 6-digit numeric code.',
      },
      can_confirm: false,
    };

    const validDraftV3 = {
      ...invalidDraftV2,
      draft_version: 3,
      status: 'awaiting_confirmation',
      fields: {
        ...invalidDraftV2.fields,
        pincode: '440025',
      },
      validation_errors: {},
      can_confirm: true,
    };

    vi.spyOn(aiCopilotService, 'sendMessage').mockResolvedValueOnce({
      intent: 'PROJECT_DRAFT_CLARIFY',
      action: 'DRAFT_CLARIFICATION',
      reply: 'I have prepared the Green Valley project draft (v1). Please supply developer, pincode, and survey numbers.',
      conversationId: 'conv_p3_1',
      draft: initialDraft,
      data: { projects: [], plots: [], sources: [], warnings: [] },
    });

    const updateSpy = vi
      .spyOn(aiCopilotService, 'updateDraft')
      .mockResolvedValueOnce(invalidDraftV2)
      .mockResolvedValueOnce(validDraftV3);

    const confirmSpy = vi.spyOn(aiCopilotService, 'confirmDraft').mockResolvedValueOnce({
      created: true,
      idempotentReplay: false,
      draft: {
        ...validDraftV3,
        status: 'created',
        can_confirm: false,
        created_project_id: 'proj-gv-999',
      },
      projectId: 'proj-gv-999',
      project: {
        id: 'proj-gv-999',
        name: 'Green Valley',
        developer: 'Vidarbha Infra',
        location: 'Nagpur, Nagpur, Maharashtra',
        totalArea: '5.0 Acres',
        status: 'DRAFT',
        totalPlots: 0,
      },
    });

    render(
      <MemoryRouter>
        <AiCopilotDrawer isOpen={true} onClose={vi.fn()} />
      </MemoryRouter>
    );

    // Unsafe auto-execute checkbox must NOT exist in Phase 3 UI
    expect(screen.queryByText(/Auto-create project/i)).toBeNull();

    const textarea = screen.getByPlaceholderText(/Describe a project/i);
    fireEvent.change(textarea, {
      target: { value: 'Create a residential project called Green Valley in Nagpur with 5 acres and 120 plots' },
    });
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false });

    // Draft card renders with missing fields and Confirm disabled
    await waitFor(() => {
      expect(screen.getByTestId('project-draft-card')).toBeTruthy();
      expect(screen.getByTestId('draft-missing-fields')).toBeTruthy();
    });
    const confirmBtn = screen.getByRole('button', { name: /Confirm & Create Project/i });
    expect(confirmBtn.disabled).toBe(true);

    // Fill developer, invalid pincode, and survey numbers, then Save & Revalidate
    fireEvent.change(screen.getByLabelText('Developer Entity'), { target: { value: 'Vidarbha Infra' } });
    fireEvent.change(screen.getByLabelText('Pincode'), { target: { value: '4400' } });
    fireEvent.change(screen.getByLabelText('Survey Numbers'), { target: { value: 'Gut No. 45/1' } });
    fireEvent.click(screen.getByRole('button', { name: /Save & Revalidate/i }));

    await waitFor(() => {
      expect(screen.getByText(/Pincode must be a valid 6-digit numeric code/i)).toBeTruthy();
    });
    expect(updateSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: /Confirm & Create Project/i }).disabled).toBe(true);

    // Fix pincode and save again -> v3 Ready/Awaiting Confirmation
    fireEvent.change(screen.getByLabelText('Pincode'), { target: { value: '440025' } });
    fireEvent.click(screen.getByRole('button', { name: /Save & Revalidate/i }));

    await waitFor(() => {
      expect(screen.getByText(/Awaiting Confirmation/i)).toBeTruthy();
      expect(screen.getByRole('button', { name: /Confirm & Create Project/i }).disabled).toBe(false);
    });
    expect(updateSpy).toHaveBeenCalledTimes(2);

    // Explicit confirmation
    fireEvent.click(screen.getByRole('button', { name: /Confirm & Create Project/i }));
    await waitFor(() => {
      expect(confirmSpy).toHaveBeenCalledWith('draft_123456', {
        draftVersion: 3,
        idempotencyKey: 'ui_draft_123456_v3',
      });
      expect(screen.getByText(/Created Project ID: proj-gv-999/i)).toBeTruthy();
      expect(screen.getByRole('button', { name: /Open Project/i })).toBeTruthy();
    });
  });

  it('supports cancelling an active draft inside the drawer', async () => {
    vi.spyOn(aiCopilotService, 'getStatus').mockResolvedValue({ online: true, phase: 'phase3' });

    const draft = {
      draft_id: 'draft_cancel_1',
      conversation_id: 'conv_p3_2',
      workspace_id: 'ws-primary',
      draft_version: 1,
      status: 'needs_clarification',
      fields: { name: 'Cancel Me', surveyNumbers: [] },
      missing_fields: ['developer'],
      validation_errors: {},
      field_labels: { developer: 'Developer' },
      can_confirm: false,
      confirmation_required: true,
    };

    vi.spyOn(aiCopilotService, 'sendMessage').mockResolvedValueOnce({
      intent: 'PROJECT_DRAFT_CLARIFY',
      action: 'DRAFT_CLARIFICATION',
      reply: 'Started draft Cancel Me.',
      conversationId: 'conv_p3_2',
      draft,
      data: { projects: [], plots: [], sources: [], warnings: [] },
    });
    const cancelSpy = vi.spyOn(aiCopilotService, 'cancelDraft').mockResolvedValueOnce({
      ...draft,
      status: 'cancelled',
      can_confirm: false,
    });

    render(
      <MemoryRouter>
        <AiCopilotDrawer isOpen={true} onClose={vi.fn()} />
      </MemoryRouter>
    );

    const textarea = screen.getByPlaceholderText(/Describe a project/i);
    fireEvent.change(textarea, { target: { value: 'Create a project called Cancel Me' } });
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false });

    await waitFor(() => {
      expect(screen.getByTestId('project-draft-card')).toBeTruthy();
    });

    fireEvent.click(screen.getByRole('button', { name: /Cancel/i }));
    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith('draft_cancel_1', 'Cancelled by user in ASK AI drawer');
      expect(screen.getByText(/has been cancelled/i)).toBeTruthy();
    });
  });
});
