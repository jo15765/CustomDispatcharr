import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react-swc';

export default defineConfig({

  plugins: [react()],

  build: {

    sourcemap: 'hidden',
  },

  server: {
    port: 9191,

    proxy: {
      "/api": {
        target: "http://127.0.0.1:5656",
        changeOrigin: true,
        secure: false,
      },
      "/ws": {
        target: "http://127.0.0.1:8001",
        changeOrigin: true,
        secure: false,
        ws: true,
      },
    },
  },

  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setupTests.js'],
    globals: true,
  },
});
