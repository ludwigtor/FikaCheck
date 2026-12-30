import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

export default defineConfig({
  plugins: [react()],
  build: { outDir: 'build' },
  server: {
    // Against the API from docker compose, or PANEL_API=http://localhost:8099
    proxy: { '/api': process.env.PANEL_API || 'http://localhost:8081' },
  },
  test: { environment: 'jsdom', globals: true, restoreMocks: true },
});
