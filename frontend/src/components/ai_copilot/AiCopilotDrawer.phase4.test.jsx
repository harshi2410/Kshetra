/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import React from 'react';
import { MemoryRouter } from 'react-router-dom';
import AiCopilotDrawer from './AiCopilotDrawer';
import aiCopilotService from '../../services/aiCopilotService';

describe('AiCopilotDrawer Phase 4 Land & Boundary Intelligence', () => {
  beforeEach(() => {
    localStorage.clear();
    aiCopilotService.resetConversation();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  it('supports upload -> polling -> extracted review -> plot correction -> validation -> complete', async () => {
    vi.spyOn(aiCopilotService, 'getStatus').mockResolvedValue({
      online: true,
      agentFramework: 'langgraph',
      phase: 'phase4',
      activeProvider: 'openai',
    });

    const queuedJob = {
      jobId: 'lpjob_111',
      uploadId: 'plan_111',
      workspaceId: 'ws-1',
      conversationId: 'conv_lp_1',
      status: 'extracting_text',
      currentStage: 'extracting_text',
      completedStages: [],
      progressPercentage: 20,
      revision: 1,
      upload: { originalFilename: 'site_plan.pdf', detectedFormat: 'PDF', pageCount: 1 },
    };

    const reviewJobV1 = {
      ...queuedJob,
      status: 'awaiting_review',
      currentStage: 'awaiting_review',
      completedStages: ['extracting_text', 'running_ocr', 'extracting_metadata', 'extracting_geometry', 'validating_geometry'],
      progressPercentage: 100,
      extraction: { ocrExecuted: false, warnings: [] },
      metadata: {
        projectName: { value: 'Sahyadri Enclave' },
        surveyNumbers: [{ value: 'Survey No. 142/1' }],
        totalLandArea: { value: 4.5, unit: 'acres' },
        plots: [
          {
            plotId: 'extracted-plot-12',
            plotNumber: '12',
            width: 30,
            length: 60,
            unit: 'ft',
            area: 1800,
            areaUnit: 'sqft',
            pageNumber: 1,
            source: 'auto_extracted',
          },
        ],
        conflicts: [],
      },
      geometry: {
        boundary: {
          polygon: [[0, 0], [400, 0], [400, 300], [0, 300], [0, 0]],
          vertexCount: 4,
          shapeType: 'RECTANGULAR',
          source: 'pdf_vector_path',
        },
        scaleInfo: { detected: false, scaleText: null, status: 'missing' },
      },
      validation: {
        isValid: true,
        blocksAcceptance: false,
        errorsCount: 0,
        warningsCount: 1,
        issues: [
          {
            issueId: 'val_1',
            severity: 'warning',
            entityId: 'scaleInfo',
            description: 'Drawing scale is missing or ambiguous.',
            suggestedCorrection: 'Provide or confirm the drawing scale (e.g. 1:500).',
          },
        ],
      },
    };

    const correctedJobV2 = {
      ...reviewJobV1,
      revision: 2,
      metadata: {
        ...reviewJobV1.metadata,
        plots: [
          {
            ...reviewJobV1.metadata.plots[0],
            width: 30,
            length: 50,
            area: 1500,
            source: 'user_corrected',
          },
        ],
      },
    };

    const completedJobV2 = {
      ...correctedJobV2,
      status: 'completed',
      currentStage: 'completed',
    };

    vi.spyOn(aiCopilotService, 'uploadLandPlan').mockResolvedValueOnce(queuedJob);
    vi.spyOn(aiCopilotService, 'getLandPlanJob').mockResolvedValueOnce(reviewJobV1);
    const corrSpy = vi.spyOn(aiCopilotService, 'applyLandPlanCorrections').mockResolvedValueOnce(correctedJobV2);
    const compSpy = vi.spyOn(aiCopilotService, 'completeLandPlanJob').mockResolvedValueOnce(completedJobV2);

    render(
      <MemoryRouter>
        <AiCopilotDrawer isOpen={true} onClose={vi.fn()} />
      </MemoryRouter>
    );

    const fileInput = screen.getByTestId('land-plan-file-input');
    const pdfFile = new File(['%PDF-1.4\n'], 'site_plan.pdf', { type: 'application/pdf' });
    fireEvent.change(fileInput, { target: { files: [pdfFile] } });

    await waitFor(() => {
      expect(screen.getByTestId('land-plan-review-card')).toBeTruthy();
      expect(screen.getByText(/Sahyadri Enclave/i)).toBeTruthy();
      expect(screen.getByText(/Plot 12/i)).toBeTruthy();
    }, { timeout: 3000 });

    // Edit Plot 12 from 30x60 to 30x50
    fireEvent.click(screen.getByRole('button', { name: /Edit Plot 12/i }));
    fireEvent.change(screen.getByLabelText('Plot Length'), { target: { value: '50' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save$/i }));

    await waitFor(() => {
      expect(corrSpy).toHaveBeenCalledWith('lpjob_111', {
        expectedRevision: 1,
        corrections: [
          {
            correctionType: 'plot_dimension',
            targetId: '12',
            width: 30,
            length: 50,
            unit: 'ft',
          },
        ],
      });
      expect(screen.getByText(/User Corrected/i)).toBeTruthy();
    });

    // Confirm review completion
    fireEvent.click(screen.getByRole('button', { name: /Confirm Land-Plan Review/i }));
    await waitFor(() => {
      expect(compSpy).toHaveBeenCalledWith('lpjob_111');
      expect(screen.getByText(/Reviewed & Validated \(v2\)/i)).toBeTruthy();
    });
  });

  it('displays failed land-plan state and supports Retry / Resume', async () => {
    vi.spyOn(aiCopilotService, 'getStatus').mockResolvedValue({ online: true, phase: 'phase4' });

    const failedJob = {
      jobId: 'lpjob_fail_1',
      uploadId: 'plan_fail_1',
      status: 'failed',
      currentStage: 'extracting_metadata',
      completedStages: ['extracting_text', 'running_ocr'],
      progressPercentage: 45,
      revision: 1,
      errorCategory: 'RuntimeError',
      errorMessage: 'Stage extracting_metadata interrupted.',
      upload: { originalFilename: 'broken.pdf', detectedFormat: 'PDF', pageCount: 1 },
    };
    const resumedJob = {
      ...failedJob,
      status: 'awaiting_review',
      currentStage: 'awaiting_review',
      completedStages: ['extracting_text', 'running_ocr', 'extracting_metadata', 'extracting_geometry', 'validating_geometry'],
      progressPercentage: 100,
      errorCategory: null,
      errorMessage: null,
      metadata: { plots: [], conflicts: [] },
      geometry: { boundary: { vertexCount: 0 }, scaleInfo: { status: 'missing' } },
      validation: { isValid: false, blocksAcceptance: true, errorsCount: 1, warningsCount: 1, issues: [] },
    };

    vi.spyOn(aiCopilotService, 'uploadLandPlan').mockResolvedValueOnce(failedJob);
    const retrySpy = vi.spyOn(aiCopilotService, 'retryLandPlanJob').mockResolvedValueOnce(resumedJob);

    render(
      <MemoryRouter>
        <AiCopilotDrawer isOpen={true} onClose={vi.fn()} />
      </MemoryRouter>
    );

    const fileInput = screen.getByTestId('land-plan-file-input');
    const pdfFile = new File(['%PDF-1.4\n'], 'broken.pdf', { type: 'application/pdf' });
    fireEvent.change(fileInput, { target: { files: [pdfFile] } });

    await waitFor(() => {
      expect(screen.getByText(/Failed \(Resumable\)/i)).toBeTruthy();
    });

    fireEvent.click(screen.getByRole('button', { name: /Retry \/ Resume/i }));
    await waitFor(() => {
      expect(retrySpy).toHaveBeenCalledWith('lpjob_fail_1');
      expect(screen.getByText(/Awaiting Review/i)).toBeTruthy();
    });
  });
});
