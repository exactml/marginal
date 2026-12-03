import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The build lands inside the Python package, which ships it in the wheel.
// `npm run dev` proxies the API to a running `marginal ui` (default port 5100).
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../marginal/ui/static", emptyOutDir: true },
  server: { proxy: { "/api": "http://127.0.0.1:5100" } },
});
