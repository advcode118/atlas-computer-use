from atlas.contract import StepSpec
from atlas.triager.safety import (Budgets, BudgetTracker, commit_block_reason, default_start_url,
                                  effective_effect_class, external_commit_intent, host_matches,
                                  normalize_host, validate_start_url)


def test_external_commit_intent_detects_unnegated_irreversible_language():
    assert external_commit_intent("buy this item") is not None
    assert external_commit_intent("submit the final purchase payment button") is not None
    assert external_commit_intent("place the order now") is not None
    assert external_commit_intent("delete the account record") is not None


def test_external_commit_intent_obeys_negation_and_ignores_benign_order_words():
    assert external_commit_intent("Do NOT select or purchase any flight") is None
    assert external_commit_intent("find the price but do not buy") is None
    assert external_commit_intent("return an ordered list of rows") is None
    assert external_commit_intent("describe the order of operations") is None
    assert external_commit_intent("pay attention to the due column") is None
    assert external_commit_intent("search flights") is None
    assert external_commit_intent("compute the total cost of buying all three cheapest items") is None


def test_effect_class_is_upgraded_by_lexical_commit_gate():
    assert effective_effect_class("buy this item", "read_only", "extract_value") == "external_commit"
    assert effective_effect_class("read the price", "read_only", "extract_value") == "read_only"
    assert effective_effect_class("fill a cart form", None, "mutate") == "session_write"
    spec = StepSpec(task="buy this item", effect_class="external_commit", approved_commit=False)
    assert commit_block_reason(spec, commit_approved=False) is not None
    assert commit_block_reason(spec, commit_approved=True) is None


def test_host_normalization_matching_and_url_guard():
    assert normalize_host("HTTPS://WWW.Example.COM:443/path?q=1") == "www.example.com"
    assert normalize_host("example.test:8080") == "example.test:8080"
    assert host_matches("example.com", "www.example.com") is True
    assert host_matches("example.com", "other.example.com") is False
    assert validate_start_url("https://www.example.com/x", "example.com") is None
    assert "does not match" in validate_start_url("https://other.test/x", "example.com")
    assert "credentials" in validate_start_url("https://user:pw@example.com/x", "example.com")
    assert "http or https" in validate_start_url("file:///tmp/x", "example.com")
    assert default_start_url("example.com") == "https://example.com/"
    assert default_start_url("example.test") == "http://example.test/"


def test_budget_tracker_bounds_turns_steps_and_time():
    tracker = BudgetTracker(Budgets(max_turns=1, max_steps=1, max_time_s=60))
    assert tracker.exhausted() is None
    tracker.start_turn()
    assert "turn budget" in tracker.exhausted()

    tracker = BudgetTracker(Budgets(max_turns=5, max_steps=1, max_time_s=60))
    tracker.count_step()
    assert "step budget" in tracker.exhausted()

    tracker = BudgetTracker(Budgets(max_turns=5, max_steps=5, max_time_s=1))
    tracker.started -= 2.0
    assert "time budget" in tracker.exhausted()
