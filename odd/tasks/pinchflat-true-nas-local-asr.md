# Pinchflat acquisition on TrueNAS with local-first transcription

Repository: `darkrei08/media-distillation-toolkit`
Issue: https://github.com/darkrei08/media-distillation-toolkit/issues/12
Scope: Replace the planned YTPTube acquisition lane with one Pinchflat acquisition owner and preserve a local-first transcription boundary.

## Specs

1. **S1** User quote: "Pinchflat ha senso solo se vuoi l'archiviazione automatica dei canali con la sua GUI;"
2. **S2** User quote: "meglio non chimarlo media il dataset (esiset gia) in trunas per i miei video e film vecchi:"
3. **S3** User quote: "E SE IMPLEMENTASSIMO UNA PR CEH PERMETTA DI INTEGARRE QUESTI ASPETTI DIRETTAEMNTE IN Pinchflat ?"
4. **S4** User quote: "perfetto, ottima soluzione elegante e funzioanel: Trascrizione locale"
5. Pinchflat is the single active acquisition owner for automatic channel archiving. A second downloader must not be active.
6. Media files must use an operator-provided TrueNAS filesystem mount, not the repository's local disk corpus path. Configuration and media data must remain separable.
7. Captions must remain preferred over ASR. Local ASR must be the next route; remote models are optional and never an implicit fallback.

## Tasks

- T1, S1-S3, route: deployment and acquisition contract, commit: 70706ac
- T2, S2, route: configurable TrueNAS-mounted media root and filesystem reconciliation, commit: 70706ac
- T3, S4, route: preserve and document local-first ASR boundary, commit: 70706ac
- T4, S1-S4, route: tests, docs, and verification, commit: 70706ac

## Log

- L1: "procedi con le evideze del precente prom che ti ho inviato ed esegui pi sesisoni agenti nei risp[ettivi repo epr poter anceh salvare la memorai"
- L2: Issue #12 opened after repository inspection. The current `docs/ytptube-fetch-lane.md` is stale against the Pinchflat decision and must not be implemented unchanged.
- L3: The existing TrueNAS dataset name is preserved; this work must not rename or modify datasets.
- L4: On `feat/pinchflat-true-nas`, replaced the stale YTPTube client and Compose service with a Pinchflat-NGX client using Basic Auth, documented source/media/retry endpoints, and pinned image release `2026.11.2` by image-index digest `sha256:21ddc10736bd96408f3b64d864faea29dbaf3e8a71e43478c8afdd57292e67df`. Reconciliation now requires an operator-provided media root, verifies relative `/downloads` paths and byte sizes, preserves failed/pending/unverified records, and records subtitle availability for the local-ASR boundary. Focused, full, and container tests pass. Commit `70706ac` is the single implementation slice; it is larger than the usual 400-line target because replacing the stale YTPTube contract is inseparable from the Pinchflat deployment and test migration.
- L5: Independent verifier and native four-lens review passed for the committed implementation candidate. Native review used four model runs and burned approval for candidate identity `sha256:8193af6382f46eaa185f39e296b78f8853abb0c9da013d81ddea5387acd71671`; delivery remains ordinary Git policy.
