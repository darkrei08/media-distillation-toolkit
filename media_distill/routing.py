"""Model routing policy (MD-14/#28): fail-closed selection between local
execution and an externally routed model, consuming a Pi Model Fit style
advisory dict. No inference is performed here and no network is touched;
private/unknown content never routes external, and a missing budget signal
never spends."""
from __future__ import annotations

CONTENT_CLASSES = frozenset({"private", "internal", "public", "unknown"})


def route_task(task: str, *, content_class: str = "unknown",
               advisory: dict | None = None, budget_ok: bool = True) -> dict:
    """Return {execution, model, effort, reason} for one task kind.

    advisory shape: {task: {"model": str, "effort": str, "external_ok": bool}}.
    External execution requires ALL of: public content, budget_ok, and an
    advisory entry for the task with external_ok truthy and a model name.
    Everything else stays local (fail closed)."""
    if not isinstance(task, str) or not task.strip():
        raise ValueError("task must be a non-empty string")
    if content_class not in CONTENT_CLASSES:
        raise ValueError(f"unknown content_class: {content_class!r}")
    if advisory is not None and not isinstance(advisory, dict):
        raise ValueError("advisory must be a dict or None")
    if content_class != "public":
        return {"execution": "local", "model": None, "effort": None,
                "reason": f"content_class_{content_class}_local_only"}
    if not budget_ok:
        return {"execution": "local", "model": None, "effort": None,
                "reason": "budget_not_ok_local_only"}
    entry = (advisory or {}).get(task)
    if isinstance(entry, dict) and entry.get("external_ok") and entry.get("model"):
        return {"execution": "external", "model": entry["model"],
                "effort": entry.get("effort"), "reason": "advisory_external_ok_public"}
    return {"execution": "local", "model": None, "effort": None,
            "reason": "no_external_advisory_local_only"}
