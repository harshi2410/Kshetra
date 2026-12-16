import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const apiProxyTarget = (
    process.env.API_PROXY_TARGET ||
    process.env.VITE_API_PROXY_TARGET ||
    env.API_PROXY_TARGET ||
    env.VITE_API_PROXY_TARGET ||
    'http://127.0.0.1:8000'
  ).trim()
  const usePolling =
    (
      process.env.USE_POLLING ||
      process.env.VITE_USE_POLLING ||
      env.USE_POLLING ||
      env.VITE_USE_POLLING ||
      ''
    )
      .trim()
      .toLowerCase() === 'true'

  return {
    plugins: [
      react(),
      tailwindcss(),
      {
        name: 'strip-server-only-proxy-env',
        configResolved(config) {
          if (config.env && 'VITE_API_PROXY_TARGET' in config.env) {
            delete config.env.VITE_API_PROXY_TARGET
          }
          if (config.define && 'import.meta.env.VITE_API_PROXY_TARGET' in config.define) {
            delete config.define['import.meta.env.VITE_API_PROXY_TARGET']
          }
        },
      },
    ],
    server: {
      port: 5173,
      ...(usePolling ? { watch: { usePolling: true, interval: 300 } } : {}),
      proxy: {
        '/api': {
          target: apiProxyTarget,
          changeOrigin: true,
          secure: false,
        },
      },
    },
    test: {
      globals: true,
      environment: 'jsdom',
    },
  }
})
