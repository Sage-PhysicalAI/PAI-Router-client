import {defineConfig, devices} from '@playwright/test';

const offline = process.env.DOCS_OFFLINE_BROWSER === '1';

export default defineConfig({
  testDir: './tests',
  fullyParallel: true,
  use: {baseURL: offline ? 'http://docs.test' : 'http://127.0.0.1:3100', trace: 'retain-on-failure'},
  projects: [
    {name: 'desktop', use: {...devices['Desktop Chrome']}},
    {name: 'mobile', use: {...devices['iPhone 13'], defaultBrowserType: 'chromium'}},
  ],
  webServer: offline ? undefined : {
    command: 'npm run serve -- --port 3100',
    url: 'http://127.0.0.1:3100',
    reuseExistingServer: !process.env.CI,
    timeout: 30_000,
  },
});
