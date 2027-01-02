import { fileURLToPath } from 'node:url'
import federation from '@originjs/vite-plugin-federation'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [
    vue(),
    federation({
      name: 'SeedAudit',
      filename: 'remoteEntry.js',
      exposes: {
        './Config': './Config.vue',
        './Page': './Page.vue',
      },
      shared: {
        vue: { import: false, generate: false },
      },
    }),
  ],
  build: {
    outDir: fileURLToPath(new URL('../../plugins.v3/seedaudit/dist', import.meta.url)),
    assetsDir: 'assets/v1',
    emptyOutDir: true,
    target: 'esnext',
  },
})
