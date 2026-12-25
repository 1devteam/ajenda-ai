from backend.services.runtime_information_observation import observe_information


def test_no_false_success():
    result = observe_information({"acceptance": {"status": "met"}}, [], "completed")
    assert result["mission_fulfillment"] == "unverified"
    assert not result["grants_execution_authority"]


def test_conflicting_success():
    result = observe_information({"acceptance": {"status": "met"}}, [{"task_id": "x", "status": "failed"}], "failed")
    assert {x["code"] for x in result["findings"]} == {"task_failed", "acceptance_runtime_conflict"}


def test_binding_missing():
    result = observe_information(
        {},
        [
            {
                "task_id": "x",
                "status": "completed",
                "input_bindings": [{"from_step": "a", "output_path": "$.rows", "input_path": "$.input.rows"}],
            }
        ],
        None,
    )
    assert {x["code"] for x in result["findings"]} == {"producer_not_observed", "completed_binding_not_observed"}


def test_binding_observed_not_proof():
    binding = {"from_step": "a", "output_path": "$.rows", "input_path": "$.input.rows"}
    result = observe_information(
        {},
        [
            {"task_id": "a1", "node_key": "a", "output_summaries": {"rows": {"count": 0}}},
            {
                "task_id": "b",
                "status": "completed",
                "input_bindings": [binding],
                "binding_observation": {"status": "recorded", "bindings_applied": [binding]},
            },
        ],
        None,
    )
    assert result["binding_links"][0]["producer_candidates"][0]["output"]["count"] == 0
    assert result["binding_links"][0]["value_continuity"] == "unverified"


def test_instruction_mismatch():
    result = observe_information(
        {
            "mission_intake": {
                "context": {
                    "composition": {"instruction": "original", "intelligence_envelope": {"instruction_sha256": "wrong"}}
                }
            }
        },
        [],
        None,
    )
    assert result["findings"][0]["code"] == "instruction_digest_mismatch"
