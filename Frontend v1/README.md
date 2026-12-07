# Frontend v1 — the current front end, preserved

This folder is a verbatim copy of the front end as it exists before the
design-system rebuild: the review UI that ClickThrough serves from
`clickthrough/report/`.

- `report/` — the server-rendered UI: page composition, data projection, the
  live view, the Markdown export, and the vendored design tokens and fonts.
- `screenshots/` — captures of the running UI: Projects, a live run, ranked
  findings, an attack report, and a downloaded replay.

It is a reference copy, not a standalone application. The copy still imports
the `clickthrough` package, so it runs from the repository root:

```bash
python -m clickthrough serve --runs runs/verification/suite
```

`Frontend v1.2` is the rebuild against the YZ Design System in
`D:\Onedrive\OneDrive - Deakin University\YZ Design System`.
