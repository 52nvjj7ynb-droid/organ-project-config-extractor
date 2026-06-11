# organ-project-config-extractor

Pure decision organ reabsorbed from discovery-engine
`app/services/project_config_extractor.py`.

When a **kick-off** or **review** interview completes, the source service turns
the transcript into a structured project brief (purpose / scope / desired
outcomes) and writes it to `Project.interview_config_json`. This organ keeps the
**pure** decision and **leaves the monolith wiring** in the caller.

## What's kept vs. left

| Left in the caller (spine / adapter edges) | Kept here (pure) |
|--------------------------------------------|------------------|
| DB lookups for the Project + Question/Answer rows | eligibility decision (interview type + non-empty transcript) |
| `_build_transcript` (reads Q&A rows) | validation of the extracted config (require `purpose`/`scope`/`desired_outcomes`) |
| the **Claude/LLM call** — an *adapter edge* that runs upstream and folds its candidate into the bundle under `extracted` | optional-field normalisation (`success_criteria` / `delivery_timeline` / `business_context` → `null` when absent) |
| `db.session.commit` of the result | — |

The two DB-coupled guards in the source (`project_id` present, project row
exists) are wiring and stay in the caller — the organ never touches a database.

## Connection-standard contract

Single input port, single output port (per the orchestrator connection
standard — see `ports.json` / `types.json`):

| direction | port | type | meaning |
|-----------|------|------|---------|
| input | `transcript` | `InterviewTranscript` | the enriched interview bundle (see below) |
| output | `config` | `ProjectConfig` | validated + normalised brief, or `null` |

`InterviewTranscript` (input bundle):

```json
{
  "interview_type": "kickoff | review",
  "text": "<built Q&A transcript>",
  "current_config": { } ,        // review-only; feeds the upstream adapter prompt, ignored by decide()
  "extracted": { "purpose": "...", "scope": "...", "desired_outcomes": "..." }
}
```

`extracted` is produced by the **upstream Claude adapter edge** — `decide()`
never calls the LLM; it validates the candidate purely.

`ProjectConfig` (output, or `null`): `{purpose, scope, desired_outcomes,
success_criteria, delivery_timeline, business_context, ...preserved keys}`.
`config` is `null` exactly when the source would return `False`/`None`:
ineligible interview type, empty transcript, missing extraction, or a missing
required field. The rejection reason is carried in `self_metric.decision_path`
(`wrong_interview_type` / `empty_transcript` / `no_extraction` /
`missing_required_fields` / `invalid_transcript_bundle`).

### Envelope (always)
```json
{"output": {"config": {...} | null}, "rationale": "...", "self_metric": {"confidence": 0.0, "decision_path": "..."}}
```
`decide` never raises — bad input fails safe to `config=null`.

## Run it
```bash
ORGAN_INPUT=samples/kickoff_valid.json python3 organ.py
python3 check_ports.py      # ports.json conformance
python3 -m pytest -v        # full suite
```

## Conformance

`check_ports.py` (wired into `.github/workflows/conformance.yml`) asserts:
1. `ports.json` parses with the `{inputs:[{name,type,required}], outputs:[{name,type}]}` shape;
2. every declared type exists in the type vocabulary (`types.json`);
3. `decide` **reads** exactly the declared input names — static AST scan of
   `state.get(...)` (sub-fields read off the `transcript` object are nested
   reads, not ports);
4. `decide` **writes** exactly the declared output names — behavioural union over
   representative states covering the valid path and every rejection path.

> **Type-vocabulary note.** The canonical orchestrator vocabulary
> (`Data-Flow-Advisory/orchestrator@feat/drift-gate/CONNECTORS.md` + `types.json`)
> was **unreachable** at build time (repo + raw both `404`). `types.json` here is
> vendored and **proposes** two composite types — `InterviewTranscript` (input)
> and `ProjectConfig` (output) — for reconciliation into the canonical vocabulary
> once it is readable.
