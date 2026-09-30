# A read-only checkout, for the retrieval seam

This is a **fixture repository**, not a real application. It exists so the
retrieval layer of §4.2 can be exercised end to end: the reviewer's correctness
key is supposed to come from *source and routing*, and until there is source to
read, that input is served by the declarative app model instead.

The files here mirror the screens the defect suite traverses, one file per
screen, and each carries its controls as `data-ref` attributes — the same refs
the declarative model uses. That is what makes a citation checkable: the
reviewer cites `web/routes/team.tsx:11`, and the citation resolves to the line
that declares the control.

The checkout mirrors the **whole defect suite**, not only the one scenario that
names a repository (`invite_and_upgrade`, which names
`github.com/northwind/app`). A tenant has one repository, so a configured
checkout serves every scenario of that tenant — but the file names here do not
pretend to be a real application's layout, and the refs are the fixture model's.

Three things follow, and they belong in `CickThroughtodo.md` rather than being
assumed:

- Retrieving from this directory proves the *mechanism*, not the product. A
  customer's repository is not laid out like this, and §15 q4 — read-only
  scope, SSO, monorepo and partial-repo handling — is still open.
- The retrieval heuristic is deliberately naive: it locates a control by
  searching for its ref, and falls back to scanning the checkout when no route
  map entry exists. That is honest for a harness and will not survive contact
  with a real codebase, which is the point of stating it here.
- The route-to-file map lives in `../retrieval.json`, not here, because it is
  the product's per-tenant configuration rather than something a repository
  contains.
