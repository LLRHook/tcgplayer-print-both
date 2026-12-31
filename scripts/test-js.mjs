import { spawnSync } from 'node:child_process';
import { readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
const folder = new URL('../tests/', import.meta.url);
for (const file of readdirSync(folder).filter(x => x.endsWith('.mjs')).sort()) {
  const run = spawnSync(process.execPath, [fileURLToPath(new URL(file, folder))], { stdio: 'inherit' });
  if (run.status !== 0) process.exit(run.status || 1);
}
