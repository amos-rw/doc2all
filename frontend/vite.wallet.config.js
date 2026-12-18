import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The key page (npm run key). It is built first and then served, because the development server adds scripts of its
// own to the page, and here the browser may run only ours.
export default defineConfig({
  root: 'wallet',
  plugins: [react()],
  build: { outDir: '../dist-wallet', emptyOutDir: true },
  preview: {
    host: '127.0.0.1', // another host name than Doc2All's "localhost": another site for the browser, with its own storage and cookies
    port: 5190,
    strictPort: true,
    proxy: { '/api/chain/answer': { target: 'http://127.0.0.1:8010', changeOrigin: false } }, // the only call it makes
    headers: {
      'Content-Security-Policy':
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
      'Referrer-Policy': 'no-referrer',
      'X-Content-Type-Options': 'nosniff',
      'Cache-Control': 'no-store',
    },
  },
})
