import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vitejs.dev/config/
export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (/node_modules[\\/](react|react-dom)[\\/]/.test(id)) return 'react'
          if (/node_modules[\\/]d3/.test(id)) return 'd3'
        },
      },
    },
  },
})
