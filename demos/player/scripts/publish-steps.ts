// Prints the manual steps to publish dist/ on GitHub Pages. Runs nothing itself: no push, no branch, no Pages setting.
import { resolve } from 'node:path';

const dist = resolve(import.meta.dirname, '../dist');
console.log(`
Build and pre-publish scan passed. dist/ is ready: ${dist}
Nothing was pushed and no branch was made. Everything in dist/ becomes public: videos, captions, guides.

Manual steps, from the repo root (a gh-pages branch; the repo's docs/ folder is taken by its own docs):
  1. git worktree add --orphan -b gh-pages ../synapse-gh-pages
  2. cp -R ${dist}/. ../synapse-gh-pages/ && touch ../synapse-gh-pages/.nojekyll
  3. cd ../synapse-gh-pages && git add -A && git commit -m "demo player"
  4. Read the file list (git show --stat HEAD), then: git push origin gh-pages
  5. On GitHub: Settings, Pages, Source "Deploy from a branch", branch gh-pages, folder / (root).
  6. Later updates: rm -rf ../synapse-gh-pages/* (keep .git), then repeat steps 2 to 4.

Pages from a private repo needs a GitHub plan that allows it; otherwise the repo must be public.
`);
