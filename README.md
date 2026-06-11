# organ-project-config-extractor

Pure decision organ extracted from discovery-engine
`app/services/project_config_extractor.py`.

When a **kick-off** or **review** interview completes, the source service turns
the transcript into a structured project brief and writes it to
`Project.interview_config_json`. This organ isolates the two **pure** decision
points in that flow; all I/O (DB lookups, transcript building, the Claude/LLM
call, the commit) stays in the caller/spine.

## decide(state, context)

Two operations, dispatched on `state["op"]`:

### `op="gate"` — eligibility (pre-extraction)
Mirrors the early-return guards in `extract_and_update_project_config`.

| input | type | required | meaning |
|-------|------|----------|---------|
| `op` | string | yes | `"gate"` |
| `interview_type` | string | no | only `kickoff` / `review` proceed |
| `project_id` | integer | no | interview must reference a project |
| `project_exists` | boolean | no | caller's DB lookup result for that project |
| `transcript` | string | no | built Q&A transcript; empty ⇒ nothing to extract |

`output`: `{"eligible": bool, "reason": "ok" | "wrong_interview_type" | "no_project_id" | "project_not_found" | "empty_transcript"}`
Guard order is preserved, so `reason` matches the source's first failing check.

### `op="validate"` — validate + normalise (post-extraction)
Mirrors the post-`json.loads` block in `_extract_config_with_claude`.

| input | type | required | meaning |
|-------|------|----------|---------|
| `op` | string | yes | `"validate"` |
| `extracted_config` | object | no | the raw dict the LLM produced |

`output`: `{"valid": bool, "config": object | null, "error": str | null}`
- Requires `purpose`, `scope`, `desired_outcomes`; else `valid=false`, `config=null`,
  `error="missing_required_fields"` (or `"not_a_dict"`).
- On success, optional fields (`success_criteria`, `delivery_timeline`,
  `business_context`) are normalised to `null` when absent; all other keys are
  preserved. The input dict is not mutated.

### Envelope (every op)
```json
{"output": {...} | null, "rationale": "...", "self_metric": {"confidence": 0.0, "decision_path": "..."}}
```
`decide` never raises — bad input fails safe to a conservative result.

## Run it
```bash
ORGAN_INPUT=samples/gate_eligible.json python3 organ.py
python3 check_ports.py      # ports.json conformance
python3 -m pytest -v        # full suite
```

## Connection-standard ports

`ports.json` declares the organ's `inputs`/`outputs` per the orchestrator
connection standard. `check_ports.py` (wired into `conformance.yml`) asserts:
1. `ports.json` parses with the `{inputs:[{name,type,required}], outputs:[{name,type}]}` shape;
2. every declared type exists in the type vocabulary (`types.json`);
3. `decide` **reads** exactly the declared input names (static AST scan of `state.get(...)`);
4. `decide` **writes** exactly the declared output names (behavioural union over
   representative states covering both ops — multi-op union coverage).

> **Type-vocabulary note.** The canonical orchestrator vocabulary
> (`Data-Flow-Advisory/orchestrator@feat/drift-gate/CONNECTORS.md` + `types.json`)
> was **unreachable** at build time (repo + raw both `404`). `types.json` here is a
> vendored JSON-primitive vocabulary so the conformance check is self-contained and
> green; no new/non-primitive type was needed. **The type _names_ should be
> reconciled with the canonical `types.json` once it is readable.**
