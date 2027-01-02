from verify_model_evolution import verify


def test_recorded_real_models_complete_synthetic_cycle():
    result = verify()
    assert result["ok"]
    assert result["actual_tests"] == 6
    assert result["metrics"]["independent_reviews"] == 2
    assert result["metrics"]["scorecards"] == 1
    assert result["metrics"]["human_interventions"] == 2
    assert result["scorecard"]["dimensions"]["performance"]["score"] is None
    assert result["first_requirement"] != result["next_requirement"]
    assert result["evidence_worker"] == "local-fixture-verifier"
