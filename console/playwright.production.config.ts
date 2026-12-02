import { defineConfig, devices } from "@playwright/test";

const baseURL = process.env.AGENTOPS_ACCEPTANCE_BASE_URL;
const outputDir = process.env.AGENTOPS_ACCEPTANCE_OUTPUT_DIR;
if (!baseURL || !outputDir) {
  throw new Error(
    "AGENTOPS_ACCEPTANCE_BASE_URL and AGENTOPS_ACCEPTANCE_OUTPUT_DIR are required",
  );
}

export default defineConfig({
  testDir: "./tests",
  fullyParallel: false,
  forbidOnly: true,
  retries: 0,
  reporter: [["line"]],
  outputDir,
  use: {
    baseURL,
    ignoreHTTPSErrors: true,
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "production-chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
});
