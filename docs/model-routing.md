# Model routing policy (MD-14/#28)

`media_distill.routing.route_task` is a fail-closed policy function: it
performs no inference and touches no network. It consumes a Pi Model Fit
style advisory dict (`{task: {"model": ..., "effort": ..., "external_ok": bool}}`)
and returns `{execution, model, effort, reason}`.

Rules, in order:

1. `content_class` != `public` (private/internal/unknown) -> local only.
2. `budget_ok` false -> local only (no unapproved spend).
3. Advisory entry for the task with `external_ok` truthy and a model name,
   on public content with budget -> external with the advisory model/effort.
4. Everything else (unknown task, missing advisory, malformed entry) -> local.

Invalid task/content_class/advisory types raise ValueError. Private course
content therefore never leaves the local path through this policy, and
advisory absence can never accidentally enable external inference.
