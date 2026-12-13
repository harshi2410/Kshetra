/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react';
import React from 'react';
import { MemoryRouter } from 'react-router-dom';
import authService, { isMockOrMalformedToken } from './authService';
import storage from '../utils/storage';
import AiCopilotDrawer from '../components/ai_copilot/AiCopilotDrawer';
import aiCopilotService from '../services/aiCopilotService';

describe('Objective A2: Auth Recovery & Copilot Error Classification', () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    aiCopilotService.resetConversation();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
    globalThis.fetch = originalFetch;
  });

  it('clears stale mock tokens on getCurrentUser and never sends them to Copilot API', async () => {
    const fetchSpy = vi.fn();
    globalThis.fetch = fetchSpy;

    for (const staleToken of [
      'landos-jwt-admin-1700000000-abc12',
      'landos-google-1700000000-xyz98',
      'mock-jwt-refreshed-1700000000',
      'not-a-three-part-token',
    ]) {
      expect(isMockOrMalformedToken(staleToken)).toBe(true);
      storage.setSession(staleToken, { id: 'u1', email: 'stale@kshetra.app' }, true);

      const currentUser = await authService.getCurrentUser();
      expect(currentUser).toBeNull();
      expect(storage.getToken()).toBeNull();

      // Even if someone places a stale token back in storage, aiCopilotService refuses to send it
      storage.setSession(staleToken, { id: 'u1', email: 'stale@kshetra.app' }, true);
      await expect(aiCopilotService.sendMessage({ message: 'List projects' })).rejects.toMatchObject({
        status: 401,
        code: 'AUTH_INVALID_TOKEN',
      });
      expect(storage.getToken()).toBeNull();
      expect(fetchSpy).not.toHaveBeenCalled();
    }
  });

  it('rejects login cleanly without fabricating mock tokens when backend is unreachable', async () => {
    globalThis.fetch = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'));

    await expect(
      authService.login({ email: 'user@kshetra.app', password: 'password123' })
    ).rejects.toThrow(/Unable to reach Kshetra authentication backend/i);

    expect(storage.getToken()).toBeNull();
  });

  it('validates real backend token via /auth/me and clears expired/rejected 401 tokens', async () => {
    const realFmtToken = 'hdr.payload.sig';
    storage.setSession(realFmtToken, { id: 'u1', email: 'valid@kshetra.app' }, true);

    globalThis.fetch = vi.fn().mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({ user: { id: 'u1', email: 'valid@kshetra.app', role: 'admin' } }),
    });
    const verified = await authService.getCurrentUser();
    expect(verified?.email).toBe('valid@kshetra.app');
    expect(storage.getToken()).toBe(realFmtToken);

    globalThis.fetch = vi.fn().mockResolvedValueOnce({
      ok: false,
      status: 401,
      json: async () => ({ detail: 'Token expired' }),
    });
    const expired = await authService.getCurrentUser();
    expect(expired).toBeNull();
    expect(storage.getToken()).toBeNull();
  });

  it('displays distinct messages for 401, 403, 422, 500, and network errors in AiCopilotDrawer', async () => {
    vi.spyOn(aiCopilotService, 'getStatus').mockResolvedValue({ online: true, activeProvider: 'openai' });

    const err401 = Object.assign(new Error('Invalid or expired session'), { status: 401, code: 'UNAUTHORIZED' });
    const err403 = Object.assign(new Error('Workspace permission denied'), { status: 403, code: 'FORBIDDEN' });
    const err422 = Object.assign(new Error('message: Field required'), { status: 422, code: 'VALIDATION_ERROR' });
    const err500 = Object.assign(new Error('Database error'), { status: 500, code: 'SERVER_ERROR' });
    const errNet = Object.assign(new Error('Could not reach Kshetra AI backend.'), { status: 0, code: 'NETWORK_ERROR' });

    vi.spyOn(aiCopilotService, 'sendMessage')
      .mockRejectedValueOnce(err401)
      .mockRejectedValueOnce(err403)
      .mockRejectedValueOnce(err422)
      .mockRejectedValueOnce(err500)
      .mockRejectedValueOnce(errNet);

    render(
      <MemoryRouter>
        <AiCopilotDrawer isOpen={true} onClose={vi.fn()} />
      </MemoryRouter>
    );

    const textarea = screen.getByPlaceholderText(/Describe a project/i);

    const sendAndExpect = async (prompt, pattern) => {
      fireEvent.change(textarea, { target: { value: prompt } });
      fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false });
      await waitFor(() => {
        expect(screen.getByText(pattern)).toBeTruthy();
      });
    };

    await sendAndExpect('msg1', /Authentication required \(401\)/i);
    expect(screen.getByRole('button', { name: /Sign in to Kshetra/i })).toBeTruthy();
    await sendAndExpect('msg2', /Permission denied \(403\)/i);
    await sendAndExpect('msg3', /Invalid request \(422\)/i);
    await sendAndExpect('msg4', /Backend service error \(500\)/i);
    await sendAndExpect('msg5', /Backend unreachable:/i);
  });
});
