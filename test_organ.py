"""
Pytest suite for organ-project-config-extractor.

Covers the pure logic reabsorbed from discovery-engine
app/services/project_config_extractor.py:
  - eligibility (extract_and_update_project_config early-return guards, minus the
    DB-coupled project_id / project_exists guards which are monolith wiring);
  - validate + normalise (_extract_config_with_claude post-json.loads block) of
    the upstream Claude adapter edge's candidate extraction;
plus fail-safe behaviour and the ports.json conformance contract.

Single connection-standard contract:
  input  state.transcript : InterviewTranscript
  output output.config     : ProjectConfig | null
"""

import json
import os
import subprocess
import sys

from organ import decide

HERE = os.path.dirname(os.path.abspath(__file__))


def _ok(result):
    """Common shape assertions for every organ return."""
    assert set(result) == {"output", "rationale", "self_metric"}
    assert isinstance(result["rationale"], str)
    assert "confidence" in result["self_metric"]
    assert "decision_path" in result["self_metric"]
    assert 0.0 <= result["self_metric"]["confidence"] <= 1.0
    # single output port: output is always a dict with exactly {"config"}
    assert set(result["output"]) == {"config"}


def _decide(bundle):
    return decide({"transcript": bundle})


# --------------------------------------------------------------------------- #
# eligible + valid path -> ProjectConfig
# --------------------------------------------------------------------------- #
class TestValidPath:
    def test_kickoff_valid(self):
        r = _decide({
            "interview_type": "kickoff",
            "text": "Q: x\nA: y",
            "extracted": {"purpose": "p", "scope": "s", "desired_outcomes": "d"},
        })
        _ok(r)
        cfg = r["output"]["config"]
        assert cfg["purpose"] == "p" and cfg["scope"] == "s" and cfg["desired_outcomes"] == "d"
        assert r["self_metric"]["decision_path"] == "ok"

    def test_review_valid(self):
        r = _decide({
            "interview_type": "review",
            "text": "something",
            "current_config": {"purpose": "old"},
            "extracted": {"purpose": "p2", "scope": "s2", "desired_outcomes": "d2"},
        })
        assert r["output"]["config"]["purpose"] == "p2"

    def test_optional_fields_normalised_to_none(self):
        r = _decide({
            "interview_type": "kickoff", "text": "t",
            "extracted": {"purpose": "p", "scope": "s", "desired_outcomes": "d"},
        })
        cfg = r["output"]["config"]
        for opt in ("success_criteria", "delivery_timeline", "business_context"):
            assert opt in cfg and cfg[opt] is None

    def test_optional_fields_preserved_when_present(self):
        r = _decide({
            "interview_type": "kickoff", "text": "t",
            "extracted": {
                "purpose": "p", "scope": "s", "desired_outcomes": "d",
                "success_criteria": "ship it", "delivery_timeline": "Q3",
                "business_context": "logistics",
            },
        })
        cfg = r["output"]["config"]
        assert cfg["success_criteria"] == "ship it"
        assert cfg["delivery_timeline"] == "Q3"
        assert cfg["business_context"] == "logistics"

    def test_extra_keys_preserved(self):
        r = _decide({
            "interview_type": "kickoff", "text": "t",
            "extracted": {"purpose": "p", "scope": "s", "desired_outcomes": "d", "extra": "kept"},
        })
        assert r["output"]["config"]["extra"] == "kept"

    def test_current_config_ignored_by_decide(self):
        # current_config only feeds the upstream adapter's prompt; decide ignores it.
        r = _decide({
            "interview_type": "review", "text": "t",
            "current_config": {"purpose": "STALE", "scope": "STALE", "desired_outcomes": "STALE"},
            "extracted": {"purpose": "fresh", "scope": "s", "desired_outcomes": "d"},
        })
        assert r["output"]["config"]["purpose"] == "fresh"

    def test_extraction_dict_not_mutated(self):
        src = {"purpose": "p", "scope": "s", "desired_outcomes": "d"}
        _decide({"interview_type": "kickoff", "text": "t", "extracted": src})
        assert "success_criteria" not in src  # organ copies before normalising

    def test_non_string_text_coerced(self):
        r = _decide({
            "interview_type": "kickoff", "text": 12345,
            "extracted": {"purpose": "p", "scope": "s", "desired_outcomes": "d"},
        })
        assert r["output"]["config"]["purpose"] == "p"


# --------------------------------------------------------------------------- #
# rejection paths -> config null
# --------------------------------------------------------------------------- #
class TestRejections:
    def test_wrong_interview_type(self):
        for t in ("user", "loose_ends", "board_meeting", None, ""):
            r = _decide({"interview_type": t, "text": "x",
                         "extracted": {"purpose": "p", "scope": "s", "desired_outcomes": "d"}})
            _ok(r)
            assert r["output"]["config"] is None
            assert r["self_metric"]["decision_path"] == "wrong_interview_type"

    def test_empty_transcript(self):
        for txt in ("", "   \n\t  "):
            r = _decide({"interview_type": "kickoff", "text": txt,
                         "extracted": {"purpose": "p", "scope": "s", "desired_outcomes": "d"}})
            assert r["output"]["config"] is None
            assert r["self_metric"]["decision_path"] == "empty_transcript"

    def test_missing_text_key(self):
        r = _decide({"interview_type": "kickoff",
                     "extracted": {"purpose": "p", "scope": "s", "desired_outcomes": "d"}})
        assert r["self_metric"]["decision_path"] == "empty_transcript"

    def test_no_extraction(self):
        for bad in (None, "string", 7, ["list"]):
            r = _decide({"interview_type": "kickoff", "text": "t", "extracted": bad})
            assert r["output"]["config"] is None
            assert r["self_metric"]["decision_path"] == "no_extraction"

    def test_missing_extracted_key(self):
        r = _decide({"interview_type": "kickoff", "text": "t"})
        assert r["self_metric"]["decision_path"] == "no_extraction"

    def test_missing_required_field(self):
        r = _decide({"interview_type": "review", "text": "t", "extracted": {"purpose": "p"}})
        assert r["output"]["config"] is None
        assert r["self_metric"]["decision_path"] == "missing_required_fields"

    def test_empty_extraction_missing_required(self):
        r = _decide({"interview_type": "kickoff", "text": "t", "extracted": {}})
        assert r["self_metric"]["decision_path"] == "missing_required_fields"

    def test_eligibility_checked_before_extraction(self):
        # wrong type wins even when the extraction is also missing fields
        r = _decide({"interview_type": "user", "text": "", "extracted": {}})
        assert r["self_metric"]["decision_path"] == "wrong_interview_type"

    def test_empty_transcript_checked_before_extraction(self):
        r = _decide({"interview_type": "kickoff", "text": "  ", "extracted": {}})
        assert r["self_metric"]["decision_path"] == "empty_transcript"


# --------------------------------------------------------------------------- #
# fail-safe / bad input
# --------------------------------------------------------------------------- #
class TestFailSafe:
    def test_transcript_not_a_dict(self):
        for bad in ("string", 7, ["list"], None):
            r = decide({"transcript": bad})
            _ok(r)
            assert r["output"]["config"] is None
            assert r["self_metric"]["decision_path"] == "invalid_transcript_bundle"

    def test_missing_transcript_key(self):
        r = decide({})
        assert r["output"]["config"] is None
        assert r["self_metric"]["decision_path"] == "invalid_transcript_bundle"

    def test_state_not_dict_fail_safe(self):
        r = decide("not a dict")
        assert r["output"]["config"] is None
        assert r["self_metric"]["decision_path"] == "error_fallback"

    def test_context_arg_accepted_and_ignored(self):
        r = decide(
            {"transcript": {"interview_type": "kickoff", "text": "t",
                            "extracted": {"purpose": "p", "scope": "s", "desired_outcomes": "d"}}},
            {"anything": True},
        )
        assert r["output"]["config"]["purpose"] == "p"

    def test_never_raises_on_garbage(self):
        for garbage in [None, 42, [], "x", {"transcript": 5}, {"transcript": {"text": 5}}]:
            r = decide(garbage)
            assert set(r) == {"output", "rationale", "self_metric"}
            assert set(r["output"]) == {"config"}


# --------------------------------------------------------------------------- #
# committed samples run + are pinned
# --------------------------------------------------------------------------- #
class TestSamples:
    def _run(self, name):
        with open(os.path.join(HERE, "samples", name)) as f:
            payload = json.load(f)
        return decide(payload["state"], payload.get("context"))

    def test_all_samples_run(self):
        import glob
        paths = sorted(glob.glob(os.path.join(HERE, "samples", "*.json")))
        assert paths, "expected committed sample files"
        for p in paths:
            with open(p) as f:
                payload = json.load(f)
            r = decide(payload["state"], payload.get("context"))
            assert set(r) == {"output", "rationale", "self_metric"}
            assert set(r["output"]) == {"config"}

    def test_kickoff_valid_sample(self):
        r = self._run("kickoff_valid.json")
        cfg = r["output"]["config"]
        assert cfg["purpose"].startswith("Map how orders")
        assert cfg["success_criteria"] is None  # absent -> normalised
        assert cfg["business_context"].startswith("Mid-size logistics")

    def test_review_valid_sample(self):
        r = self._run("review_valid.json")
        cfg = r["output"]["config"]
        assert cfg["scope"].endswith("returns processing.")
        assert cfg["delivery_timeline"] is None  # absent -> normalised

    def test_wrong_interview_type_sample(self):
        r = self._run("wrong_interview_type.json")
        assert r["output"]["config"] is None
        assert r["self_metric"]["decision_path"] == "wrong_interview_type"

    def test_missing_required_sample(self):
        r = self._run("missing_required.json")
        assert r["output"]["config"] is None
        assert r["self_metric"]["decision_path"] == "missing_required_fields"

    def test_empty_transcript_sample(self):
        r = self._run("empty_transcript.json")
        assert r["output"]["config"] is None
        assert r["self_metric"]["decision_path"] == "empty_transcript"


# --------------------------------------------------------------------------- #
# ports.json conformance — check_ports.py must pass, and must FAIL on tampering
# --------------------------------------------------------------------------- #
class TestPortsConformance:
    def test_check_ports_passes(self):
        proc = subprocess.run(
            [sys.executable, os.path.join(HERE, "check_ports.py")],
            capture_output=True, text=True,
        )
        assert proc.returncode == 0, f"check_ports.py failed:\n{proc.stdout}\n{proc.stderr}"

    def test_ports_json_parses_and_types_known(self):
        with open(os.path.join(HERE, "ports.json")) as f:
            ports = json.load(f)
        with open(os.path.join(HERE, "types.json")) as f:
            vocab = json.load(f)
        known = set(vocab["types"])
        for p in ports["inputs"] + ports["outputs"]:
            assert p["type"] in known

    def test_directive_contract_exact(self):
        # the connection-standard contract the directive mandates
        with open(os.path.join(HERE, "ports.json")) as f:
            ports = json.load(f)
        assert ports["inputs"] == [
            {"name": "transcript", "type": "InterviewTranscript", "required": True}
        ]
        assert ports["outputs"] == [{"name": "config", "type": "ProjectConfig"}]

    def _run_check_ports_with(self, tmp_path, ports_obj):
        """Copy the organ into tmp_path with a tampered ports.json; run check_ports."""
        import shutil
        for fn in ("organ.py", "check_ports.py", "types.json"):
            shutil.copy(os.path.join(HERE, fn), tmp_path / fn)
        os.makedirs(tmp_path / "samples", exist_ok=True)
        with open(tmp_path / "ports.json", "w") as f:
            json.dump(ports_obj, f)
        return subprocess.run(
            [sys.executable, str(tmp_path / "check_ports.py")],
            capture_output=True, text=True,
        )

    def test_negative_unknown_type(self, tmp_path):
        bad = {
            "inputs": [{"name": "transcript", "type": "made_up_type", "required": True}],
            "outputs": [{"name": "config", "type": "ProjectConfig"}],
        }
        proc = self._run_check_ports_with(tmp_path, bad)
        assert proc.returncode != 0
        assert "unknown type" in proc.stdout

    def test_negative_undeclared_input(self, tmp_path):
        # drop 'transcript' -> organ reads it but it's not declared
        bad = {
            "inputs": [],
            "outputs": [{"name": "config", "type": "ProjectConfig"}],
        }
        proc = self._run_check_ports_with(tmp_path, bad)
        assert proc.returncode != 0
        assert "not declared as inputs" in proc.stdout

    def test_negative_phantom_input(self, tmp_path):
        # declare an input the organ never reads from state
        bad = {
            "inputs": [
                {"name": "transcript", "type": "InterviewTranscript", "required": True},
                {"name": "phantom", "type": "string", "required": False},
            ],
            "outputs": [{"name": "config", "type": "ProjectConfig"}],
        }
        proc = self._run_check_ports_with(tmp_path, bad)
        assert proc.returncode != 0
        assert "never read" in proc.stdout

    def test_negative_unproduced_output(self, tmp_path):
        # add a phantom output the organ never writes
        bad = {
            "inputs": [{"name": "transcript", "type": "InterviewTranscript", "required": True}],
            "outputs": [
                {"name": "config", "type": "ProjectConfig"},
                {"name": "phantom", "type": "string"},
            ],
        }
        proc = self._run_check_ports_with(tmp_path, bad)
        assert proc.returncode != 0
        assert "never produced" in proc.stdout
