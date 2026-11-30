import path from 'node:path';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Vite для real-backend стенда UI-04. node_modules в worktree — junction на
// основной checkout, поэтому реальный путь нужно разрешить вне корня worktree.
const here = path.dirname(fileURLToPath(import.meta.url));
const frontend = path.resolve(here, '../..');
const sharedNodeModules =
  process.env.VD_UI04_SHARED_NODE_MODULES ??
  fs.realpathSync(path.resolve(frontend, 'node_modules'));

export default defineConfig({
  root: frontend,
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 4198,
    strictPort: true,
    fs: { allow: [frontend, sharedNodeModules] },
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8100',
        changeOrigin: false,
        configure: (proxy) => {
          proxy.on('proxyRes', (proxyRes) => {
            if (String(proxyRes.headers['content-type']).includes('text/event-stream')) {
              proxyRes.headers['cache-control'] = 'no-cache';
            }
          });
        },
      },
      '/radio.mp3': { target: 'http://127.0.0.1:8101', changeOrigin: false },
      '/radio.m3u': { target: 'http://127.0.0.1:8100', changeOrigin: false },
      '/radio.pls': { target: 'http://127.0.0.1:8100', changeOrigin: false },
    },
  },
});
