#!/usr/bin/env python3
"""
organ-project-config-extractor — pure decision logic reabsorbed from discovery-engine.

Source: ``app/services/project_config_extractor.py``. When a **kick-off** or
**review** interview completes, the source service turns the transcript into a
structured project brief (purpose / scope / desired outcomes) and writes it to
``Project.interview_config_json``.

What this organ keeps vs. leaves
--------------------------------
The source mixes pure decisions with I/O. This organ keeps ONLY the pure part
and LEAVES the monolith wiring in the caller:

  LEFT IN THE CALLER (spine / adapter edges — NOT this organ):
    * the DB lookups for the Project + Question/Answer rows;
    * ``_build_transcript`` (reads Q&A rows);
    * the OpenRouter/Claude call in ``_extract_config_with_claude`` — this is an
      ADAPTER EDGE. It runs BEFORE the organ and folds its structured candidate
      into the InterviewTranscript bundle under ``extracted``;
    * ``db.session.commit`` of the result.

  KEPT HERE (pure):
    * the eligibility decision (interview_type must be kick-off/review; the
      transcript must be non-empty) — the source's early-return guards minus the
      two that need a DB lookup (project_id / project_exists), which are wiring;
    * the post-``json.loads`` validation + normalisation of the extracted config
      (require purpose / scope / desired_outcomes; normalise the optional fields
      to ``None`` when absent; preserve every other key).

Contract (connection standard — see ports.json / types.json)
------------------------------------------------------------
  INPUT  state: {"transcript": InterviewTranscript}
    InterviewTranscript = {
      "interview_type": "kickoff" | "review",
      "text":            "<built Q&A transcript>",
      "current_config":  object | null,   # review-only; consumed by the upstream
                                           # adapter prompt, ignored by decide()
      "extracted":       object | null,   # the upstream Claude adapter's candidate
    }

  OUTPUT output: {"config": ProjectConfig | null}
    ProjectConfig = {purpose, scope, desired_outcomes,
                     success_criteria, delivery_timeline, business_context, ...}
    ``config`` is null when the interview is ineligible or the extraction is
    malformed / missing a required field — exactly the cases where the source
    returns ``False`` / ``None``.

  Envelope (always): {"output": {...}, "rationale": str,
                      "self_metric": {"confidence": float, "decision_path": str}}

The organ is pure: takes inputs via JSON, makes no DB/network/LLM calls, returns
only computed advice, and never raises on bad input (fails safe to config=null).
"""

from __future__ import annotations

import json
import os
import sys

# Mirror the source constants so behaviour stays bit-for-bit identical.
_ELIGIBLE_TYPES = ("kickoff", "review")                        # extract_and_update_project_config guard
_REQUIRED_FIELDS = ("purpose", "scope", "desired_outcomes")    # required_fields
_OPTIONAL_FIELDS = ("success_criteria", "delivery_timeline", "business_context")


def _reject(reason: str, path: str, confidence: float = 1.0) -> dict:
    """Uniform rejection envelope — output.config is null (source returns None/False)."""
    return {
        "output": {"config": None},
        "rationale": reason,
        "self_metric": {"confidence": confidence, "decision_path": path},
    }


def decide(state: dict, context: dict | None = None) -> dict:
    """Pure project-config-extractor decider.

    Reads exactly one state key — ``transcript`` (an InterviewTranscript bundle).
    Writes exactly one output key — ``config`` (a ProjectConfig, or null).

    Args:
        state:   {"transcript": {...InterviewTranscript...}}
        context: unused; present for orchestrator compatibility.

    Returns:
        {"output": {"config": {...} | None}, "rationale": str, "self_metric": {...}}
    """
    context = context or {}
    try:
        if not isinstance(state, dict):
            raise TypeError("state must be a dict")

        bundle = state.get("transcript")
        if not isinstance(bundle, dict):
            return _reject(
                "Input `transcript` is not an InterviewTranscript object; nothing to extract.",
                "invalid_transcript_bundle",
                confidence=0.0,
            )

        # --- eligibility (source early-return guards, minus the DB-coupled ones) ---
        interview_type = bundle.get("interview_type")
        if interview_type not in _ELIGIBLE_TYPES:
            return _reject(
                f"interview_type {interview_type!r} is not one of {list(_ELIGIBLE_TYPES)}; "
                "only kick-off and review interviews populate project config.",
                "wrong_interview_type",
            )

        text = bundle.get("text", "")
        if not isinstance(text, str):
            text = str(text)
        if not text.strip():
            return _reject(
                "Interview has no transcript text to extract config from.",
                "empty_transcript",
            )

        # --- validate + normalise the upstream adapter's extraction (post json.loads) ---
        extracted = bundle.get("extracted")
        if not isinstance(extracted, dict):
            return _reject(
                "Upstream extraction is absent or not an object; cannot produce a config "
                "(mirrors _extract_config_with_claude returning None on parse failure).",
                "no_extraction",
                confidence=0.0,
            )

        missing = [f for f in _REQUIRED_FIELDS if f not in extracted]
        if missing:
            return _reject(
                f"Extracted config missing required field(s): {missing}.",
                "missing_required_fields",
            )

        # Required fields present — normalise optional fields to None when absent.
        # Preserve every other key the extractor produced (source mutates in place).
        config = dict(extracted)
        for opt in _OPTIONAL_FIELDS:
            if opt not in config:
                config[opt] = None

        return {
            "output": {"config": config},
            "rationale": (
                f"Eligible {interview_type} interview with a non-empty transcript; required "
                "fields present; optional fields normalised to null where absent."
            ),
            "self_metric": {"confidence": 1.0, "decision_path": "ok"},
        }

    except Exception as e:  # fail-safe — never raise into the orchestrator
        return {
            "output": {"config": None},
            "rationale": f"Decision logic error (fail-safe): {e}",
            "self_metric": {"confidence": 0.0, "decision_path": "error_fallback"},
        }


def main() -> int:
    path = os.environ.get("ORGAN_INPUT")
    raw = open(path).read() if path else sys.stdin.read()
    try:
        payload = json.loads(raw)
        state = payload["state"]
    except Exception as e:
        print(json.dumps({"error": f"invalid input: {e}"}), file=sys.stderr)
        return 1
    print(json.dumps(decide(state, payload.get("context")), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
