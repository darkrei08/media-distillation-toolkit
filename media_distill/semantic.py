"""Semantic distillation layer (MD-10/#24): category-tagged claims over
evidence, validated through contracts.validate_claim. Inference is the
default attribution and is flagged explicitly; creator attribution is only
kept when validate_claim accepts it (a creator-source kind must be cited).
"""
from __future__ import annotations

from .contracts import validate_claim

CATEGORIES = frozenset({
    "summary", "concept", "decision", "pattern", "practice",
    "antipattern", "troubleshooting", "exercise",
})


def build_semantic_claims(items: list[dict], evidence_index: dict) -> tuple[list[dict], list[str]]:
    """Return (valid claims, errors). Invalid items are dropped with a
    per-item error entry; nothing is emitted that validate_claim rejects."""
    claims: list[dict] = []
    errors: list[str] = []
    for i, item in enumerate(items if isinstance(items, list) else []):
        if not isinstance(item, dict):
            errors.append(f"item #{i}: not_an_object")
            continue
        category = item.get("category", "summary")
        if category not in CATEGORIES:
            errors.append(f"item #{i}: unknown_category:{category}")
            continue
        attribution = item.get("attribution", "inference")
        claim: dict = {
            "text": item.get("text"),
            "attribution": attribution,
            "evidence_ids": item.get("evidence_ids"),
            "category": category,
        }
        if attribution == "inference":
            claim["inference"] = True
        errs = validate_claim(claim, evidence_index)
        if errs:
            errors.append(f"item #{i}: {errs}")
            continue
        claims.append(claim)
    return claims, errors
