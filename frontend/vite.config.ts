import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({ mode }) => {
  const rootDir = new URL('.', import.meta.url).pathname;
  const projectRoot = new URL('..', import.meta.url).pathname;
  const env = { ...loadEnv(mode, projectRoot, ''), ...loadEnv(mode, rootDir, '') };
  const apiTarget = env.VITE_API_URL || 'http://localhost:8080';
  const wsTarget = apiTarget.replace(/^http/i, 'ws');

  return {
    plugins: [react()],
    define: {
      'import.meta.env.VITE_PRIVY_APP_ID': JSON.stringify(env.VITE_PRIVY_APP_ID || env.PRIVY_APP_ID || ''),
    },
    resolve: {
      alias: {
        '@': new URL('./src', import.meta.url).pathname,
        '@solana-program/memo': new URL('./src/shims/solanaMemo.ts', import.meta.url).pathname,
      },
    },
    optimizeDeps: {
      include: [
        '@privy-io/react-auth',
        '@privy-io/react-auth/solana',
        '@solana-program/system',
        '@solana-program/token',
        '@solana/kit',
      ],
    },
    server: {
      port: 3000,
      proxy: {
        '/api': {
          target: apiTarget,
          changeOrigin: true,
          configure: (proxy) => {
            proxy.on('error', () => {});
          },
        },
        '/ws': {
          target: wsTarget,
          ws: true,
          configure: (proxy) => {
            proxy.on('error', () => {});
            proxy.on('proxyReqWs', (_proxyReq, _req, socket) => {
              socket.on('error', () => {});
            });
          },
        },
      },
    },
  };
});
