import {execFileSync} from 'node:child_process';

// The pinned docs workflow calls npm run build on the checked-out revision.
if (process.env.GITHUB_ACTIONS === 'true') {
  const selfHosted = process.env.RUNNER_ENVIRONMENT === 'self-hosted';
  const install = ['exec', '--', 'playwright', 'install'];
  if (!selfHosted) install.push('--with-deps');
  install.push('chromium');

  const browserChecks = ['run', 'test:browser'];
  if (selfHosted) browserChecks.push('--', '--workers=2');

  for (const [name, args] of [
    ['TypeScript', ['run', 'typecheck']],
    ['Chromium setup', install],
    ['Browser checks', browserChecks],
  ]) {
    console.log(`::group::${name}`);
    try {
      execFileSync('npm', args, {stdio: 'inherit'});
    } finally {
      console.log('::endgroup::');
    }
  }
}
