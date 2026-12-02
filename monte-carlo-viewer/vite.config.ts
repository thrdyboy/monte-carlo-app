import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');

  const backendOrigin = env.VITE_BACKEND_URL
    ? new URL(env.VITE_BACKEND_URL).origin
    : undefined;

  return {
    plugins: [
      react(),
      tailwindcss(),
    ],

    server: {
      proxy: backendOrigin
        ? {
            '/url': {
              target: backendOrigin as string,
              changeOrigin: true,
              rewrite: (path) => path.replace(/^\/url/, ''),
            },
          }
        : undefined,
    },

    define: {
      __APP_ENV__: JSON.stringify(env.APP_ENV),
    },
  };
});
