// @vitest-environment node
import { describe, it, expect, afterEach } from 'vitest';
import viteConfig from '../vite.config.js';

describe('vite.config.js API proxy configuration', () => {
  const originalApiTarget = process.env.API_PROXY_TARGET;
  const originalTarget = process.env.VITE_API_PROXY_TARGET;
  const originalUsePolling = process.env.USE_POLLING;
  const originalPolling = process.env.VITE_USE_POLLING;

  afterEach(() => {
    if (originalApiTarget === undefined) {
      delete process.env.API_PROXY_TARGET;
    } else {
      process.env.API_PROXY_TARGET = originalApiTarget;
    }

    if (originalTarget === undefined) {
      delete process.env.VITE_API_PROXY_TARGET;
    } else {
      process.env.VITE_API_PROXY_TARGET = originalTarget;
    }

    if (originalUsePolling === undefined) {
      delete process.env.USE_POLLING;
    } else {
      process.env.USE_POLLING = originalUsePolling;
    }

    if (originalPolling === undefined) {
      delete process.env.VITE_USE_POLLING;
    } else {
      process.env.VITE_USE_POLLING = originalPolling;
    }
  });

  it('defaults /api proxy target to http://127.0.0.1:8000 for local development', () => {
    delete process.env.API_PROXY_TARGET;
    delete process.env.VITE_API_PROXY_TARGET;
    const resolved = viteConfig({ mode: 'development', command: 'serve' });

    expect(resolved.server.port).toBe(5173);
    expect(resolved.server.proxy['/api']).toEqual({
      target: 'http://127.0.0.1:8000',
      changeOrigin: true,
      secure: false,
    });
  });

  it('uses API_PROXY_TARGET or VITE_API_PROXY_TARGET inside Docker Compose', () => {
    process.env.API_PROXY_TARGET = 'http://backend:8000';
    process.env.USE_POLLING = 'true';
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

    delete process.env.API_PROXY_TARGET;
    process.env.VITE_API_PROXY_TARGET = 'http://backend:8000';
    const resolvedFallback = viteConfig({ mode: 'development', command: 'serve' });
    expect(resolvedFallback.server.proxy['/api'].target).toBe('http://backend:8000');
  });
});
