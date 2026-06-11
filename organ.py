#!/usr/bin/env python3
"""
Project Config Extractor Organ — extracted decision logic from discovery-engine.

A pure decider for the kick-off / review interview -> project-config lifecycle:
  - gate whether a completed interview is eligible to produce a project config
    (mirrors the early-return guards in extract_and_update_project_config);
  - validate + normalise the structured config the LLM extracted from the
    transcript (mirrors the post-parse validation in _extract_config_with_claude).

All the I/O in the original `app/services/project_config_extractor.py`
(DB lookups for the Project + Question/Answer rows, transcript building,
the OpenRouter/Claude call, the db.session.commit) is the CALLER'S job. By
the time work reaches this organ, the caller has already fetched the
interview metadata, built the transcript string, and (for the validate op)
received the raw LLM-parsed dict. The organ only performs the pure gating
and validation/normalisation decisions.

Contract (per orchestrator CONTRACT.md):
  INPUT state: {
    "op": "gate" | "validate",
    ...op-specific fields (see below)...
  }

  op="gate" — is this interview eligible to update a project config?
    "interview_type": str,     # only 'kickoff' | 'review' proceed
    "project_id": int | null,  # interview must reference a project
    "project_exists": bool,    # caller's DB lookup: does that project row exist?
    "transcript": str          # built Q&A transcript; empty -> nothing to extract
    OUTPUT.output: {"eligible": bool,
                    "reason": "ok" | "wrong_interview_type" | "no_project_id"
                            | "project_not_found" | "empty_transcript"}

  op="validate" — validate + normalise the LLM-extracted config dict.
    "extracted_config": object   # the raw dict the LLM produced (post json.loads)
    OUTPUT.output: {"valid": bool,
                    "config": object | null,  # normalised config, or null if invalid
                    "error": str | null}      # reason when invalid

  OUTPUT (every op): {
    "output": {...} | null,
    "rationale": str,
    "self_metric": {"confidence": float, "decision_path": str}
  }

The organ is pure:
  - Takes all inputs via JSON
  - Makes no DB/network/LLM calls
  - Returns only computed advice
  - Never raises on bad input (fail-safe to the conservative result)
"""

from __future__ import annotations

import json
import os
import sys

# Mirror the source constants so behaviour stays bit-for-bit identical.
_ELIGIBLE_TYPES = ("kickoff", "review")           # extract_and_update_project_config guard
_REQUIRED_FIELDS = ("purpose", "scope", "desired_outcomes")   # required_fields
_OPTIONAL_FIELDS = ("success_criteria", "delivery_timeline", "business_context")


def _op_gate(state: dict) -> dict:
    """Decide whether a completed interview is eligible to update its project config.

    Mirrors the four early-return guards in extract_and_update_project_config:
      1. interview_type not in ('kickoff', 'review') -> skip
      2. no project_id                                -> skip
      3. project row does not exist                   -> skip
      4. empty transcript                             -> skip
    Order is preserved so the reported reason matches the source's first failing
    guard.
    """
    interview_type = state.get("interview_type")

    if interview_type not in _ELIGIBLE_TYPES:
        return {
            "output": {"eligible": False, "reason": "wrong_interview_type"},
            "rationale": (
                f"interview_type {interview_type!r} is not one of {list(_ELIGIBLE_TYPES)}; "
                "only kick-off and review interviews populate project config."
            ),
            "self_metric": {"confidence": 1.0, "decision_path": "gate_wrong_type"},
        }

    if not state.get("project_id"):
        return {
            "output": {"eligible": False, "reason": "no_project_id"},
            "rationale": "Interview references no project_id; nothing to update.",
            "self_metric": {"confidence": 1.0, "decision_path": "gate_no_project_id"},
        }

    if not state.get("project_exists"):
        return {
            "output": {"eligible": False, "reason": "project_not_found"},
            "rationale": "Referenced project row does not exist.",
            "self_metric": {"confidence": 1.0, "decision_path": "gate_project_not_found"},
        }

    transcript = state.get("transcript", "")
    if not isinstance(transcript, str):
        transcript = str(transcript)
    if not transcript.strip():
        return {
            "output": {"eligible": False, "reason": "empty_transcript"},
            "rationale": "Interview has no transcript to extract config from.",
            "self_metric": {"confidence": 1.0, "decision_path": "gate_empty_transcript"},
        }

    return {
        "output": {"eligible": True, "reason": "ok"},
        "rationale": "Eligible kick-off/review interview with a project and transcript.",
        "self_metric": {"confidence": 1.0, "decision_path": "gate_ok"},
    }


def _op_validate(state: dict) -> dict:
    """Validate + normalise the LLM-extracted config dict.

    Mirrors the post-json.loads block in _extract_config_with_claude:
      - require purpose, scope, desired_outcomes (else reject -> None);
      - pass through optional fields, normalising absent ones to None.
    """
    config = state.get("extracted_config")

    if not isinstance(config, dict):
        return {
            "output": {"valid": False, "config": None, "error": "not_a_dict"},
            "rationale": "Extracted config was not an object; cannot validate.",
            "self_metric": {"confidence": 0.0, "decision_path": "validate_not_dict"},
        }

    missing = [f for f in _REQUIRED_FIELDS if f not in config]
    if missing:
        return {
            "output": {
                "valid": False,
                "config": None,
                "error": "missing_required_fields",
            },
            "rationale": f"Extracted config missing required field(s): {missing}.",
            "self_metric": {"confidence": 1.0, "decision_path": "validate_missing_required"},
        }

    # Required fields present — normalise optional fields to None when absent.
    # Preserve every other key the LLM produced (source mutates the dict in place).
    normalised = dict(config)
    for opt in _OPTIONAL_FIELDS:
        if opt not in normalised:
            normalised[opt] = None

    return {
        "output": {"valid": True, "config": normalised, "error": None},
        "rationale": "Required fields present; optional fields normalised to None where absent.",
        "self_metric": {"confidence": 1.0, "decision_path": "validate_ok"},
    }


_OPS = {
    "gate": _op_gate,
    "validate": _op_validate,
}


def decide(state: dict, context: dict | None = None) -> dict:
    """Pure project-config-extractor decider.

    Args:
        state: {"op": ..., ...op-specific fields...}
        context: unused, present for orchestrator compatibility.

    Returns:
        {"output": {...} | null, "rationale": str, "self_metric": {...}}
    """
    context = context or {}
    try:
        if not isinstance(state, dict):
            raise TypeError("state must be a dict")
        op = state.get("op")
        handler = _OPS.get(op)
        if handler is None:
            return {
                "output": None,
                "rationale": f"Unknown op {op!r}; expected one of {sorted(_OPS)}.",
                "self_metric": {"confidence": 0.0, "decision_path": "unknown_op"},
            }
        return handler(state)
    except Exception as e:  # fail-safe — never raise into the orchestrator
        return {
            "output": None,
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
