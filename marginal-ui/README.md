# marginal-ui

The frontend of `marginal ui`: React + Vite + TypeScript. `npm run build`
writes it into `../marginal/ui/static/`, which ships inside the
`marginal-review` wheel, so users only `pip install "marginal-review[ui]"`.

## Develop

```bash
# Terminal 1: the API, against a real repository
export GITHUB_TOKEN=$(gh auth token)
marginal ui --repo owner/name --no-browser

# Terminal 2: the frontend with hot reload, proxying /api to port 5100
cd marginal-ui
npm ci
npm run dev
```

`npm run build` type-checks and builds; CI and the release workflow run it.

## Look

Ink on paper, one red pen: findings and flags are notes in a margin rail beside
what they're about. Hairlines instead of cards, a serif for statements, a mono
for anything counted or quoted, and keyboard first (`?` lists the keys). Design
tokens are the CSS variables at the top of `src/styles.css`.
