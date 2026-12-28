import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// A fixed zone ahead of UTC, so date tests give the same result on every machine.
process.env.TZ = "Africa/Cairo";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    include: ["tests/**/*.test.{ts,tsx}"],
    setupFiles: ["tests/setup.ts"],
    restoreMocks: true,
  },
});
