import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import AiCopilotDrawer from './AiCopilotDrawer';
import aiCopilotService from '../../services/aiCopilotService';

const SAMPLE_SVG = `
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 150">
  <g id="plot-001" data-plot-number="P-01" class="landos-plot-group">
    <polygon points="10,10 60,10 60,50 10,50" />
    <text x="35" y="30">P-01</text>
  </g>
</svg>
`;

const MOCK_LAYOUT_V1 = {
  layoutId: 'lyt_phase5test',
  generationId: 'lrev_1',
  projectId: 'proj_1',
  projectName: 'Sahyadri Heights',
  workspaceId: 'ws_1',
  status: 'awaiting_approval',
  revision: 1,
  selectedAlternativeId: 'alt-a-v1',
  sourceLandPlanJobId: 'lpjob_1',
  inputIR: { boundarySource: 'land_plan_job:lpjob_1:v1' },
  constraints: {
    jurisdictionKnown: true,
    complianceBasisNote: 'Evaluated against PMC (UDCPR 2020) with calibrated scale.',
    constraints: [
      { key: 'minPlotAreaSqft', label: 'Minimum Plot Area', value: 1076.4, unit: 'sqft', source: 'verified_regulatory_norm' },
    ],
  },
  comparison: {
    rows: [
      { alternativeId: 'alt-a-v1', alternativeCode: 'A', plotCount: 18, landUtilizationPercent: 58.2, roadAreaSqft: 12000, openSpaceAreaSqft: 8712, validationStatus: 'valid' },
      { alternativeId: 'alt-b-v1', alternativeCode: 'B', plotCount: 15, landUtilizationPercent: 52.0, roadAreaSqft: 11500, openSpaceAreaSqft: 12200, validationStatus: 'valid' },
    ],
  },
  revisions: [{ revisionNumber: 1, status: 'awaiting_approval' }],
  alternatives: [
    {
      alternativeId: 'alt-a-v1',
      alternativeCode: 'A',
      title: 'Alternative A: Higher Plot Count & Yield',
      svgContent: SAMPLE_SVG,
      metrics: { plotCount: 18, landUtilizationPercent: 58.2, openSpacePercent: 10.0, amenityPercent: 5.0 },
      validationReport: { status: 'valid', canApprove: true, errorsCount: 0, warningsCount: 0, errors: [], warnings: [] },
      plotGeometries: [
        { plotId: 'plot-001', plotNumber: 'P-01', areaSqft: 1200, areaSqm: 111.5, dimensionsDisplay: '30×40 FT', facing: 'NORTH', roadName: 'Main Avenue', isCorner: true },
      ],
    },
    {
      alternativeId: 'alt-b-v1',
      alternativeCode: 'B',
      title: 'Alternative B: Enhanced Open Space',
      svgContent: SAMPLE_SVG,
      metrics: { plotCount: 15, landUtilizationPercent: 52.0, openSpacePercent: 14.0, amenityPercent: 5.0 },
      validationReport: { status: 'valid', canApprove: true, errorsCount: 0, warningsCount: 0, errors: [], warnings: [] },
      plotGeometries: [],
    },
  ],
};

describe('AiCopilotDrawer Phase 5 Autonomous Layout Generation', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(aiCopilotService, 'getStatus').mockResolvedValue({ online: true, activeProvider: 'builtin' });
    vi.spyOn(aiCopilotService, 'resetConversation').mockImplementation(() => {});
  });

  it('generates layout, inspects plot, switches alternative, modifies revision, and approves explicitly', async () => {
    vi.spyOn(aiCopilotService, 'sendMessage').mockResolvedValue({
      intent: 'LAYOUT_GENERATED',
      action: 'LAYOUT_GENERATED',
      reply: 'Generated 2 candidate layout alternatives for Sahyadri Heights.',
      conversationId: 'conv_p5_ui',
      generatedLayout: MOCK_LAYOUT_V1,
      data: { projects: [], plots: [], sources: [], warnings: [], metrics: {} },
    });

    vi.spyOn(aiCopilotService, 'selectLayoutAlternative').mockResolvedValue({
      ...MOCK_LAYOUT_V1,
      selectedAlternativeId: 'alt-b-v1',
    });

    const MOCK_LAYOUT_V2 = {
      ...MOCK_LAYOUT_V1,
      revision: 2,
      selectedAlternativeId: 'alt-a-v2',
      revisions: [
        { revisionNumber: 1, status: 'superseded' },
        { revisionNumber: 2, status: 'awaiting_approval' },
      ],
      alternatives: [
        { ...MOCK_LAYOUT_V1.alternatives[0], alternativeId: 'alt-a-v2' },
      ],
    };
    vi.spyOn(aiCopilotService, 'modifyAutonomousLayout').mockResolvedValue(MOCK_LAYOUT_V2);

    vi.spyOn(aiCopilotService, 'approveAutonomousLayout').mockResolvedValue({
      approved: true,
      layout: {
        ...MOCK_LAYOUT_V2,
        status: 'approved',
        approvedRevision: 2,
        approvedAlternativeId: 'alt-a-v2',
      },
    });

    render(
      <MemoryRouter>
        <AiCopilotDrawer isOpen={true} onClose={() => {}} />
      </MemoryRouter>
    );

    await waitFor(() => expect(aiCopilotService.getStatus).toHaveBeenCalled());

    const input = screen.getByPlaceholderText(/Describe a project/i);
    fireEvent.change(input, { target: { value: 'Generate a residential layout for Sahyadri Heights' } });
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });

    await waitFor(() => expect(screen.getByTestId('layout-generation-card')).toBeTruthy());
    expect(screen.getByTestId('layout-status-badge').textContent).toBe('Awaiting Approval');
    expect(screen.getByTestId('layout-revision-badge').textContent).toBe('v1');

    // Click plot polygon in SVG -> shows Plot Inspector
    const viewport = screen.getByTestId('layout-svg-viewport');
    const plotEl = viewport.querySelector('[data-plot-number="P-01"]');
    expect(plotEl).toBeTruthy();
    fireEvent.click(plotEl);
    await waitFor(() => expect(screen.getByTestId('selected-plot-inspector')).toBeTruthy());
    expect(screen.getByTestId('selected-plot-inspector').textContent).toContain('Plot P-01');

    // Switch alternative to B
    fireEvent.click(screen.getByTestId('alt-tab-B'));
    await waitFor(() => expect(aiCopilotService.selectLayoutAlternative).toHaveBeenCalledWith('lyt_phase5test', {
      alternativeId: 'alt-b-v1',
      revision: 1,
    }));

    // Modify via quick chip -> v2
    fireEvent.click(screen.getByText('+ Wider roads'));
    await waitFor(() => expect(screen.getByTestId('layout-revision-badge').textContent).toBe('v2'));

    // Explicit approval
    fireEvent.click(screen.getByTestId('approve-layout-btn'));
    await waitFor(() => expect(aiCopilotService.approveAutonomousLayout).toHaveBeenCalledWith('lyt_phase5test', {
      revision: 2,
      alternativeId: 'alt-a-v2',
      idempotencyKey: 'ui_lyt_phase5test_v2_alt-a-v2',
      syncPlotsToInventory: false,
    }));
    await waitFor(() => expect(screen.getByTestId('layout-approved-banner')).toBeTruthy());
  });
});
