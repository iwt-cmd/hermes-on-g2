import { defineConfig } from "vite";

export default defineConfig({
  // Relative asset paths so the packed .ehpk works from any base URL.
  base: "./",
  server: { host: "0.0.0.0", port: 5173 },
  build: { target: "es2022" },
});
