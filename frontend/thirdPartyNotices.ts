import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import type { Plugin } from 'vite'

const SOURCE = fileURLToPath(new URL('../THIRD-PARTY-NOTICES.md', import.meta.url))
const PATH = '/THIRD-PARTY-NOTICES.md'

/** Links that only resolve inside the repository become plain paths in the published copy. */
function published(): string {
  return readFileSync(SOURCE, 'utf8')
    .replaceAll('](frontend/public/', '](/')
    .replace(/\[([^\]]+)\]\((?!https?:|\/)([^)]+)\)/g, '$1 (`$2` in the source repository)')
}

/** Publish the repository's third-party notices with the site. */
export function thirdPartyNotices(): Plugin {
  return {
    name: 'third-party-notices',
    generateBundle() {
      this.emitFile({ type: 'asset', fileName: PATH.slice(1), source: published() })
    },
    configureServer(server) {
      server.middlewares.use(PATH, (_request, response) => {
        response.setHeader('Content-Type', 'text/plain; charset=utf-8')
        response.end(published())
      })
    },
  }
}
