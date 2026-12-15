import { copyFile, mkdir, readdir, readFile } from 'node:fs/promises'
import { resolve } from 'node:path'

const projectRoot = resolve(import.meta.dirname, '..', '..')
const publicDocs = resolve(projectRoot, 'web-ui', 'public', 'docs')
const sharedDocs = [
  'README.md',
  'diagnostics-acceptance.md',
  'status-contract.md',
  'workflow-diagnostics.md',
  'verification-2026-12-15.md',
  'developer-guide.md',
  'release-notes-v0.1.0.md',
  '实施计划.md',
  '架构设计.md',
  '项目现状与改进路线.md',
  '全链路验收与配置清单.md',
]

await mkdir(publicDocs, { recursive: true })
await Promise.all(sharedDocs.map(file => copyFile(resolve(projectRoot, 'docs', file), resolve(publicDocs, file))))
for (const dir of [publicDocs, resolve(projectRoot,'docs')]) {
  for (const file of (await readdir(dir)).filter(name => name.endsWith('.md'))) {
    const header = (await readFile(resolve(dir,file),'utf8')).split('\n')[2] || ''
    if (!/\b(implemented|planned|deprecated)\b/.test(header) || !/\d{4}-\d{2}-\d{2}|适用版本|v\d/i.test(header))
      throw new Error(`Missing status or version: ${file}`)
  }
}
