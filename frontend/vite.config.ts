import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// dev/preview 共用后端：Vite 只服务静态资源，/api 由 Python 服务提供。
const apiProxy = { '/api': 'http://127.0.0.1:8000' }

// https://vite.dev/config/
// Build stamp in UTC+8 (docker builds run in UTC) shown in the top nav so
// stale tabs are easy to spot.
const buildStamp = new Date(Date.now() + 8 * 3600_000).toISOString().replace('T', ' ').slice(0, 16)

export default defineConfig({
  define: {
    __BUILD_ID__: JSON.stringify(buildStamp),
  },
  plugins: [react()],
  server: { proxy: apiProxy },
  preview: { proxy: apiProxy },
})
