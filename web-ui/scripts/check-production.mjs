import { readdirSync, readFileSync } from 'node:fs'
const files = readdirSync('dist/assets', { recursive: true }).filter(path => /\.(js|css|map)$/.test(path))
if (!files.some(path => path.endsWith('.js'))) throw Error('Missing production bundle')
for (const file of files) {
  if (/DiagnosticDrill|diagnostic-drill|运行隔离演练|VITE_DIAGNOSTICS_DEMO/.test(file + readFileSync(`dist/assets/${file}`, 'utf8')))
    throw Error(`Unexpected diagnostics demo in ${file}`)
}
