# Roadmap

Nothing on this page is implemented unless it is listed under "Done". It is a list of
ideas, not a promise or a schedule. Open an issue to discuss or claim an item.

## Done (0.1.0)

- Python adapter (wheel and sdist), exact SHA-256 comparison
- Docker rebuild and an explicit same-host fallback
- Terminal, JSON and HTML reports

## Done (0.4.0)

- Node.js adapter (`npm pack`), Markdown report, `SOURCE_DATE_EPOCH` pinning

## Ideas

| Area | Idea | Label |
| --- | --- | --- |
| Ecosystems | Node.js: optional dependency installation, yarn/pnpm support, Windows testing | `enhancement`, `help wanted` |
| Ecosystems | Cargo, Go and Java adapters | `enhancement`, `help wanted` |
| Comparison | Additional archive formats (for example zip-based sdists, `.jar`) | `enhancement` |
| Comparison | Optional normalised policy, always reported separately from exact | `research` |
| Diagnostics | More evidence-based explanations for differences | `research` |
| Isolation | Other container providers such as Podman | `enhancement` |
| Platforms | Verify and fix Windows and macOS behaviour | `help wanted` |
| Reports | Additional output formats | `enhancement` |
| Tests | More edge-case archives and failing-build scenarios | `good first issue` |
| Docs | More worked examples | `documentation` |
