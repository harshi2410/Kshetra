// @vitest-environment node
import { describe, it, expect, afterEach } from 'vitest';
import viteConfig from '../vite.config.js';

describe('vite.config.js API proxy configuration', () => {
  const originalTarget = process.env.VITE_API_PROXY_TARGET;
  const originalPolling = process.env.VITE_USE_POLLING;

  afterEach(() => {
    if (originalTarget === undefined) {
      delete process.env.VITE_API_PROXY_TARGET;
    } else {
      process.env.VITE_API_PROXY_TARGET = originalTarget;
    }

    if (originalPolling === undefined) {
      delete process.env.VITE_USE_POLLING;
    } else {
      process.env.VITE_USE_POLLING = originalPolling;
    }
  });

  it('defaults /api proxy target to http://127.0.0.1:8000 for local development', () => {
    delete process.env.VITE_API_PROXY_TARGET;
    const resolved = viteConfig({ mode: 'development', command: 'serve' });

    expect(resolved.server.port).toBe(5173);
    expect(resolved.server.proxy['/api']).toEqual({
      target: 'http://127.0.0.1:8000',
      changeOrigin: true,
      secure: false,
    });
  });

  it('uses VITE_API_PROXY_TARGET inside Docker Compose', () => {
    process.env.VITE_API_PROXY_TARGET = 'http://backend:8000';
    process.env.VITE_USE_POLLING = 'true';
    const resolved = viteConfig({ mode: 'development', command: 'serve' });

    expect(resolved.server.proxy['/api']).toEqual({
      target: 'http://backend:8000',
      changeOrigin: true,
      secure: false,
    });
    expect(resolved.server.watch).toEqual({
      usePolling: true,
      interval: 300,
    });
  });
});
