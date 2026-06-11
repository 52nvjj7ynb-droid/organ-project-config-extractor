"""
Pytest suite for the project-config-extractor organ.

Covers the two pure operations extracted from discovery-engine
app/services/project_config_extractor.py:
  - gate      (extract_and_update_project_config early-return guards)
  - validate  (_extract_config_with_claude post-json.loads validation/normalisation)
plus dispatch + fail-safe behaviour, and the ports.json conformance contract.
"""

import json
import os
import subprocess
import sys

import pytest

from organ import decide

HERE = os.path.dirname(os.path.abspath(__file__))


def _ok(result):
    """Common shape assertions for every organ return."""
    assert set(result) == {"output", "rationale", "self_metric"}
    assert isinstance(result["rationale"], str)
    assert "confidence" in result["self_metric"]
    assert "decision_path" in result["self_metric"]
    assert 0.0 <= result["self_metric"]["confidence"] <= 1.0


# --------------------------------------------------------------------------- #
# op = gate
# --------------------------------------------------------------------------- #
class TestGate:
    def _gate(self, **kw):
        return decide({"op": "gate", **kw})

    def test_eligible(self):
        r = self._gate(interview_type="kickoff", project_id=1, project_exists=True,
                       transcript="Q: x\nA: y")
        _ok(r)
        assert r["output"] == {"eligible": True, "reason": "ok"}
        assert r["self_metric"]["decision_path"] == "gate_ok"

    def test_review_type_eligible(self):
        r = self._gate(interview_type="review", project_id=1, project_exists=True,
                       transcript="something")
        assert r["output"]["eligible"] is True

    def test_wrong_type_skips(self):
        for t in ("user", "loose_ends", "board_meeting", None, ""):
            r = self._gate(interview_type=t, project_id=1, project_exists=True,
                           transcript="x")
            assert r["output"]["eligible"] is False
            assert r["output"]["reason"] == "wrong_interview_type"
            assert r["self_metric"]["decision_path"] == "gate_wrong_type"

    def test_no_project_id_skips(self):
        for pid in (None, 0):
            r = self._gate(interview_type="kickoff", project_id=pid, project_exists=True,
                           transcript="x")
            assert r["output"]["reason"] == "no_project_id"

    def test_missing_project_id_key_skips(self):
        r = decide({"op": "gate", "interview_type": "kickoff", "project_exists": True,
                    "transcript": "x"})
        assert r["output"]["reason"] == "no_project_id"

    def test_project_not_found_skips(self):
        r = self._gate(interview_type="kickoff", project_id=9, project_exists=False,
                       transcript="x")
        assert r["output"]["reason"] == "project_not_found"
        assert r["self_metric"]["decision_path"] == "gate_project_not_found"

    def test_empty_transcript_skips(self):
        r = self._gate(interview_type="kickoff", project_id=9, project_exists=True,
                       transcript="")
        assert r["output"]["reason"] == "empty_transcript"

    def test_whitespace_transcript_skips(self):
        r = self._gate(interview_type="kickoff", project_id=9, project_exists=True,
                       transcript="   \n\t  ")
        assert r["output"]["reason"] == "empty_transcript"

    def test_missing_transcript_key_skips(self):
        r = decide({"op": "gate", "interview_type": "kickoff", "project_id": 9,
                    "project_exists": True})
        assert r["output"]["reason"] == "empty_transcript"

    def test_guard_order_type_first(self):
        # wrong type wins even when everything else is also bad
        r = self._gate(interview_type="user", project_id=None, project_exists=False,
                       transcript="")
        assert r["output"]["reason"] == "wrong_interview_type"

    def test_guard_order_project_id_before_exists(self):
        r = self._gate(interview_type="kickoff", project_id=None, project_exists=False,
                       transcript="")
        assert r["output"]["reason"] == "no_project_id"

    def test_non_string_transcript_coerced(self):
        r = self._gate(interview_type="kickoff", project_id=1, project_exists=True,
                       transcript=12345)
        assert r["output"]["eligible"] is True


# --------------------------------------------------------------------------- #
# op = validate
# --------------------------------------------------------------------------- #
class TestValidate:
    def _validate(self, cfg):
        return decide({"op": "validate", "extracted_config": cfg})

    def test_valid_all_required(self):
        r = self._validate({"purpose": "p", "scope": "s", "desired_outcomes": "d"})
        _ok(r)
        assert r["output"]["valid"] is True
        assert r["output"]["error"] is None
        cfg = r["output"]["config"]
        assert cfg["purpose"] == "p" and cfg["scope"] == "s" and cfg["desired_outcomes"] == "d"
        assert r["self_metric"]["decision_path"] == "validate_ok"

    def test_optional_fields_normalised_to_none(self):
        r = self._validate({"purpose": "p", "scope": "s", "desired_outcomes": "d"})
        cfg = r["output"]["config"]
        for opt in ("success_criteria", "delivery_timeline", "business_context"):
            assert opt in cfg and cfg[opt] is None

    def test_optional_fields_preserved_when_present(self):
        r = self._validate({
            "purpose": "p", "scope": "s", "desired_outcomes": "d",
            "success_criteria": "ship it", "delivery_timeline": "Q3",
            "business_context": "logistics",
        })
        cfg = r["output"]["config"]
        assert cfg["success_criteria"] == "ship it"
        assert cfg["delivery_timeline"] == "Q3"
        assert cfg["business_context"] == "logistics"

    def test_extra_keys_preserved(self):
        r = self._validate({"purpose": "p", "scope": "s", "desired_outcomes": "d",
                            "extra": "kept"})
        assert r["output"]["config"]["extra"] == "kept"

    def test_missing_required_rejected(self):
        r = self._validate({"purpose": "p", "scope": "s"})  # no desired_outcomes
        assert r["output"]["valid"] is False
        assert r["output"]["config"] is None
        assert r["output"]["error"] == "missing_required_fields"
        assert r["self_metric"]["decision_path"] == "validate_missing_required"

    def test_empty_dict_rejected(self):
        r = self._validate({})
        assert r["output"]["valid"] is False
        assert r["output"]["error"] == "missing_required_fields"

    def test_not_a_dict_rejected(self):
        for bad in ("string", 7, ["list"], None):
            r = self._validate(bad)
            assert r["output"]["valid"] is False
            assert r["output"]["config"] is None
            assert r["output"]["error"] == "not_a_dict"
            assert r["self_metric"]["decision_path"] == "validate_not_dict"

    def test_missing_extracted_config_key_rejected(self):
        r = decide({"op": "validate"})
        assert r["output"]["error"] == "not_a_dict"

    def test_input_dict_not_mutated(self):
        src = {"purpose": "p", "scope": "s", "desired_outcomes": "d"}
        decide({"op": "validate", "extracted_config": src})
        assert "success_criteria" not in src  # organ copies before normalising


# --------------------------------------------------------------------------- #
# dispatch + fail-safe
# --------------------------------------------------------------------------- #
class TestDispatch:
    def test_unknown_op(self):
        r = decide({"op": "frobnicate"})
        _ok(r)
        assert r["output"] is None
        assert r["self_metric"]["decision_path"] == "unknown_op"
        assert r["self_metric"]["confidence"] == 0.0

    def test_missing_op(self):
        r = decide({})
        assert r["output"] is None
        assert r["self_metric"]["decision_path"] == "unknown_op"

    def test_state_not_dict_fail_safe(self):
        r = decide("not a dict")
        assert r["output"] is None
        assert r["self_metric"]["decision_path"] == "error_fallback"

    def test_context_arg_accepted_and_ignored(self):
        r = decide({"op": "validate",
                    "extracted_config": {"purpose": "p", "scope": "s", "desired_outcomes": "d"}},
                   {"anything": True})
        assert r["output"]["valid"] is True

    def test_never_raises_on_garbage(self):
        for garbage in [None, 42, [], "x", {"op": 123}, {"op": "gate", "transcript": 5}]:
            r = decide(garbage)
            assert set(r) == {"output", "rationale", "self_metric"}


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

    def test_gate_eligible_sample(self):
        r = self._run("gate_eligible.json")
        assert r["output"] == {"eligible": True, "reason": "ok"}

    def test_gate_wrong_type_sample(self):
        r = self._run("gate_wrong_type.json")
        assert r["output"]["reason"] == "wrong_interview_type"

    def test_validate_ok_sample(self):
        r = self._run("validate_ok.json")
        assert r["output"]["valid"] is True
        assert r["output"]["config"]["success_criteria"] is None  # absent -> normalised
        assert r["output"]["config"]["business_context"].startswith("Port logistics")

    def test_validate_missing_required_sample(self):
        r = self._run("validate_missing_required.json")
        assert r["output"]["valid"] is False
        assert r["output"]["error"] == "missing_required_fields"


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
            "inputs": [{"name": "op", "type": "string", "required": True}],
            "outputs": [{"name": "eligible", "type": "made_up_type"}],
        }
        proc = self._run_check_ports_with(tmp_path, bad)
        assert proc.returncode != 0
        assert "unknown type" in proc.stdout

    def test_negative_undeclared_input(self, tmp_path):
        # drop 'transcript' -> organ reads it but it's not declared
        bad = {
            "inputs": [
                {"name": "op", "type": "string", "required": True},
                {"name": "interview_type", "type": "string", "required": False},
                {"name": "project_id", "type": "integer", "required": False},
                {"name": "project_exists", "type": "boolean", "required": False},
                {"name": "extracted_config", "type": "object", "required": False},
            ],
            "outputs": [
                {"name": "eligible", "type": "boolean"},
                {"name": "reason", "type": "string"},
                {"name": "valid", "type": "boolean"},
                {"name": "config", "type": "object"},
                {"name": "error", "type": "string"},
            ],
        }
        proc = self._run_check_ports_with(tmp_path, bad)
        assert proc.returncode != 0
        assert "not declared as inputs" in proc.stdout

    def test_negative_unproduced_output(self, tmp_path):
        # add a phantom output the organ never writes
        bad = {
            "inputs": [
                {"name": "op", "type": "string", "required": True},
                {"name": "interview_type", "type": "string", "required": False},
                {"name": "project_id", "type": "integer", "required": False},
                {"name": "project_exists", "type": "boolean", "required": False},
                {"name": "transcript", "type": "string", "required": False},
                {"name": "extracted_config", "type": "object", "required": False},
            ],
            "outputs": [
                {"name": "eligible", "type": "boolean"},
                {"name": "reason", "type": "string"},
                {"name": "valid", "type": "boolean"},
                {"name": "config", "type": "object"},
                {"name": "error", "type": "string"},
                {"name": "phantom", "type": "string"},
            ],
        }
        proc = self._run_check_ports_with(tmp_path, bad)
        assert proc.returncode != 0
        assert "never produced" in proc.stdout
