import {test as base} from '@playwright/test';
import {readFile, stat} from 'node:fs/promises';
import path from 'node:path';

const types: Record<string, string> = {
  '.html': 'text/html', '.css': 'text/css', '.js': 'text/javascript',
  '.json': 'application/json', '.svg': 'image/svg+xml', '.png': 'image/png',
  '.py': 'text/plain',
};

export const test = base.extend({
  context: async ({context}, use, testInfo) => {
    if (process.env.DOCS_OFFLINE_BROWSER === '1') {
      const build = path.resolve(path.dirname(testInfo.config.configFile!), 'build');
      await context.route('http://docs.test/**', async route => {
        const url = new URL(route.request().url());
        let file = path.resolve(build, decodeURIComponent(url.pathname).replace(/^\/+/, ''));
        if (file !== build && !file.startsWith(`${build}${path.sep}`)) {
          await route.fulfill({status: 404, body: 'Not found'});
          return;
        }
        try {
          if ((await stat(file)).isDirectory()) file = path.join(file, 'index.html');
          const body = await readFile(file);
          await route.fulfill({status: 200, contentType: types[path.extname(file)] || 'application/octet-stream', body});
        } catch {
          await route.fulfill({status: 404, body: 'Not found'});
        }
      });
    }
    await use(context);
  },
});

export {expect} from '@playwright/test';
