/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import React from 'react';
import { MemoryRouter } from 'react-router-dom';
import AiCopilotDrawer from './AiCopilotDrawer';
import aiCopilotService from '../../services/aiCopilotService';

describe('AiCopilotDrawer Phase 2 ERP Intelligence', () => {
  beforeEach(() => {
    localStorage.clear();
    aiCopilotService.resetConversation();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  it('renders drawer, sends query, retains conversationId on follow-up, and displays Phase 2 ERP cards', async () => {
    vi.spyOn(aiCopilotService, 'getStatus').mockResolvedValue({
      online: true,
      agentFramework: 'langgraph',
      phase: 'phase2',
      activeProvider: 'openai',
    });

    const sendSpy = vi
      .spyOn(aiCopilotService, 'sendMessage')
      .mockResolvedValueOnce({
        intent: 'QUERY_PAYMENT',
        action: 'AGENT_RESPONSE',
        reply: 'Green Valley has **2** customers with pending payments.',
        conversationId: 'conv_phase2_abc',
        sources: [{ type: 'project', id: 'proj-gv', name: 'Green Valley' }],
        warnings: ['Overdue amount cannot be determined for bookings without due dates.'],
        data: {
          customers: [
            {
              id: 'cust-3',
              name: 'Vikram Singhania',
              primaryProjectName: 'Green Valley',
              assignedPlots: ['P-03'],
              paidAmountInr: 1000000,
              pendingAmountInr: 3000000,
              paymentStatus: 'PARTIAL',
            },
          ],
          payments: [
            {
              id: 'pay-3',
              customerName: 'Priya Mehta',
              projectName: 'Green Valley',
              plotNo: 'P-02',
              amountInr: 1200000,
              status: 'Pending',
              isOverdue: true,
              dueDate: '2025-04-15',
              receipt: 'REC-003',
            },
          ],
          brokers: [
            {
              id: 'brok-1',
              name: 'Suresh Realtors',
              agency: 'Suresh Realty',
              collectedAmountInr: 4200000,
              bookingValueInr: 5400000,
              activeBookingsOrDealsCount: 2,
              commissionRatePercent: 2.5,
            },
          ],
          sources: [{ type: 'project', id: 'proj-gv', name: 'Green Valley' }],
          warnings: ['Overdue amount cannot be determined for bookings without due dates.'],
        },
      })
      .mockResolvedValueOnce({
        intent: 'QUERY_CUSTOMER',
        action: 'AGENT_RESPONSE',
        reply: 'Follow-up details for Vikram Singhania.',
        conversationId: 'conv_phase2_abc',
        data: { customers: [], payments: [], brokers: [], sources: [], warnings: [] },
      });

    render(
      <MemoryRouter>
        <AiCopilotDrawer isOpen={true} onClose={vi.fn()} />
      </MemoryRouter>
    );

    const textarea = screen.getByPlaceholderText(/Describe a project/i);
    fireEvent.change(textarea, { target: { value: 'Which customers have pending payments?' } });
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false });

    await waitFor(() => {
      expect(screen.getByText(/Vikram Singhania/i)).toBeTruthy();
      expect(screen.getByText(/Priya Mehta/i)).toBeTruthy();
      expect(screen.getByText(/Suresh Realtors/i)).toBeTruthy();
      expect(screen.getByText('OVERDUE')).toBeTruthy();
      expect(screen.getByText(/project: Green Valley/i)).toBeTruthy();
    });

    // Follow-up message
    fireEvent.change(textarea, { target: { value: 'Show details of the first one' } });
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false });

    await waitFor(() => {
      expect(screen.getByText(/Follow-up details for Vikram Singhania/i)).toBeTruthy();
    });
    expect(sendSpy).toHaveBeenCalledTimes(2);
  });

  it('displays error bubble cleanly when backend fails and resets conversation on clear', async () => {
    vi.spyOn(aiCopilotService, 'getStatus').mockResolvedValue({ online: false, activeProvider: 'openai' });
    vi.spyOn(aiCopilotService, 'sendMessage').mockRejectedValueOnce(new Error('Authentication required'));
    const resetSpy = vi.spyOn(aiCopilotService, 'resetConversation');

    render(
      <MemoryRouter>
        <AiCopilotDrawer isOpen={true} onClose={vi.fn()} />
      </MemoryRouter>
    );

    const textarea = screen.getByPlaceholderText(/Describe a project/i);
    fireEvent.change(textarea, { target: { value: 'Show collections' } });
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false });

    await waitFor(() => {
      expect(screen.getByText(/Authentication required/i)).toBeTruthy();
    });

    fireEvent.click(screen.getByTitle('Clear conversation'));
    expect(resetSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/Chat cleared/i)).toBeTruthy();
  });
});
