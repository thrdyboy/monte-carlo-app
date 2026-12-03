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
        '/url': {
          target: env.VITE_BACKEND_URL as string,
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/url/, '')
        }
      }
    },

    define: {
      __APP_ENV__: JSON.stringify(env.APP_ENV),
    },
  };
});
