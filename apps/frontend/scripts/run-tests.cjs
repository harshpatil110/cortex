// Turbo may set FORCE_COLOR while the caller requests NO_COLOR. Pass one
// consistent preference to Playwright and its workers before loading them.
if (Object.hasOwn(process.env, 'NO_COLOR')) {
  delete process.env.NO_COLOR
  process.env.FORCE_COLOR = '0'
}

const { spawnSync } = require('node:child_process')
const { resolve } = require('node:path')
const result = spawnSync(
  process.execPath,
  [resolve(__dirname, '../node_modules/@playwright/test/cli.js'), 'test', ...process.argv.slice(2)],
  { stdio: 'inherit', env: process.env }
)
if (result.error) {
  console.error(result.error.message)
  process.exit(1)
}
process.exit(result.status ?? 1)
