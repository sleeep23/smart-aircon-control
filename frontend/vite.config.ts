import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { readFileSync } from 'node:fs'
import { fileURLToPath, URL } from 'node:url'
export default defineConfig({
  plugins: [react()],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
  build: { outDir: '../src/aircon_control/web', emptyOutDir: true,
    rollupOptions: {output: {banner: '/*!\n'+readFileSync(new URL('./LICENSE-shadcn', import.meta.url), 'utf8')+'*/'}} },
  server: { proxy: { '/api': {target: 'http://127.0.0.1:8080', changeOrigin: true}, '/stream.mjpg': {target: 'http://127.0.0.1:8080', changeOrigin: true} } },
})
