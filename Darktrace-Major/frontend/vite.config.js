import { defineConfig } from 'vite';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import inlineEverything from './vite-inline-plugin.js';
const projectRoot = fileURLToPath(new URL('.', import.meta.url));
// npm run build        -> dist/
// npm run build:single -> dist-single/index.html (everything in ONE file)
export default defineConfig(({ mode }) => ({
  base: './',
  plugins: [react(), ...(mode === 'single' ? [inlineEverything()] : [])],
  server: {
    port: 5173,
    open: true,
    host: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
      '/login-api': {
        target: 'http://127.0.0.1:8001',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/login-api/, ''),
      },
    },
  },
  test: { environment: 'jsdom', include: ['src/**/*.test.{js,jsx}'], globals: true, restoreMocks: true },
  build: {
    chunkSizeWarningLimit: 650,
    rollupOptions: { input: { main: resolve(projectRoot, 'index.html'), demo: resolve(projectRoot, 'demo.html') } },
    ...(mode === 'single' ? { outDir: 'dist-single' } : {}),
  },
}));
