import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');

  return {
    plugins: [
      react(),
      tailwindcss(),
    ],

    server: {
      proxy: {
        '/api': {
          target: env.VITE_DEV_PROXY_TARGET as string,
          changeOrigin: true,
        },
        '/v1': {
          target: env.VITE_DEV_PROXY_TARGET as string,
          changeOrigin: true,
        },
      }
    },

    define: {
      __APP_ENV__: JSON.stringify(env.APP_ENV),
    },
  };
});
