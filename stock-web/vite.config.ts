// AI_GENERATE_START-----------

import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const repositoryRoot = fileURLToPath(new URL('..', import.meta.url))

export default defineConfig(({ mode }) => {
  const desktop = mode === 'desktop' || process.env.VITE_APP_MODE === 'desktop'
  return {
    base: desktop ? './' : '/',
    define: { 'import.meta.env.VITE_APP_MODE': JSON.stringify(desktop ? 'desktop' : 'web') },
    plugins: [react()],
    resolve: {
      alias: {
        '@shared': fileURLToPath(new URL('./src', import.meta.url)),
        '@desktop': fileURLToPath(new URL('./src/desktop', import.meta.url)),
        '@mobile': fileURLToPath(new URL('./src/mobile', import.meta.url)),
      },
    },
    build: {
      outDir: desktop ? 'dist-desktop' : 'dist',
      rollupOptions: {
        output: {
          manualChunks: {
            'vendor-react': ['react', 'react-dom', 'react-router-dom'],
            'vendor-antd': ['antd', '@ant-design/icons'],
            'vendor-charts': ['echarts', 'echarts-for-react'],
            'vendor-i18n': ['i18next', 'react-i18next', 'i18next-browser-languagedetector'],
          },
        },
      },
      chunkSizeWarningLimit: 600,
    },
    server: {
      fs: { allow: [repositoryRoot] },
      proxy: {
        '/api': {
          target: 'http://localhost:8080',
          changeOrigin: true,
          configure: (proxy) => {
            proxy.on('proxyReq', (proxyRequest, incomingRequest) => {
              const host = incomingRequest.headers.host ?? 'localhost:5173';
              proxyRequest.setHeader('X-Forwarded-Host', host);
              proxyRequest.setHeader('X-Forwarded-Proto', 'http');
              proxyRequest.setHeader('X-Forwarded-Port', new URL(`http://${host}`).port || '80');
              proxyRequest.removeHeader('Forwarded');
            });
            proxy.on('error', (_error, _request, response) => {
              const result = response as { headersSent?: boolean; writeHead?: (code: number, headers: object) => void; end?: (text: string) => void } | null;
              if (result && typeof result.writeHead === 'function' && !result.headersSent) {
                result.writeHead(502, { 'Content-Type': 'application/json' });
                result.end?.(JSON.stringify({ success: false, message: '后端服务未响应，请确认已启动' }));
              }
            });
          },
        },
        '/ws': { target: 'ws://localhost:8080', changeOrigin: true, ws: true },
      },
    },
  }
})

// AI_GENERATE_END-----------
