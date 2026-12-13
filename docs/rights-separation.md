# Rights separation: acquisition vs publication (MD-06)

Status: partially implemented. This document records the current model,
what changed in the multi-creator wave, and the remaining gaps. WF-10
remains deny-by-default; nothing here weakens it.

## Current model

One WF-10 gate record (`media_distill/rights_gate.py`) carries a single
`intended_use` in {private, internal, publication}. Historically that one
decision authorized both acquisition (downloads) and publication (writing
notes into a public repository) — reviewer finding HIGH-1.

## Implemented in this wave

- `course_sync` (acquisition + distillation + docs generation): acquiring
  and distilling locally require a valid gate covering the playlist, but
  regenerating/publishing docs additionally requires
  `intended_use == "publication"`. Otherwise the run persists the lossless
  catalog, prints `publication not authorized`, and exits with code 3
  (acceptance: acquisition authorization without publication authorization).
- `cli enqueue` (Pinchflat submission): requires `intended_use` in
  {private, internal}. A publication record alone does not authorize
  submitting downloads to the local acquisition lane.
- `cli retry` already required `intended_use == "private"`; unchanged.

## Remaining gaps (tracked in MD-06)

- HIGH-2: `cli watch`/`run` ingest locally acquired files without a gate.
  Adding a mandatory gate to the local lane is a deliberate follow-up; the
  lane's acquisition happens in Pinchflat, ingestion in the toolkit.
- HIGH-3: container scope (a playlist/channel gate) authorizes items added
  after the record was issued. Per-item scope snapshots are future work.
- The gate is validated once at run start; expiry mid-run is not rechecked
  in `course_sync` (the Pinchflat admin lane rechecks before POST).
- Target model: two linked records — an acquisition authorization
  (source, accessor, purpose, expiry) and a publication authorization
  (derived artifacts, audience, expiry) — each validated at its own
  boundary. The current record's `rights_evidence_ref` must point at real
  operator evidence; an operator declaration without supporting evidence
  is reported as a limitation, never upgraded silently.
