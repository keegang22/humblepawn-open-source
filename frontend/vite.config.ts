import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'
import { pageInputs, searchPages } from './searchPages.ts'
import { thirdPartyNotices } from './thirdPartyNotices.ts'

export default defineConfig({
  plugins: [react(), tailwindcss(), searchPages(), thirdPartyNotices()],
  build: {
    rollupOptions: { input: pageInputs },
    sourcemap: false, license: { fileName: "NOTICES.md" },
  },
  worker: {
    format: 'es',
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
})
