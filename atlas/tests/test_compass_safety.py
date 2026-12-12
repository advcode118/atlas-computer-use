import pytest

from atlas.contract import StepSpec
from atlas.compass.safety import (Budgets, BudgetTracker, GrantedScope, check_scope, classify_effect,
                                  commit_block_reason, default_start_url, effective_effect_class,
                                  external_commit_intent, host_matches, normalize_host, validate_start_url)


def test_external_commit_intent_detects_unnegated_irreversible_language():
    assert external_commit_intent("submit the completed form") is not None
    assert external_commit_intent("delete the archive record permanently") is not None
    assert external_commit_intent("transfer the account balance") is not None
    assert external_commit_intent("reserve the laboratory bench") is not None


def test_external_commit_intent_obeys_negation_and_ignores_benign_wording():
    assert external_commit_intent("fill the form but do not submit it") is None
    assert external_commit_intent("read the page and never transfer funds") is None
    assert external_commit_intent("compute the total cost of the parts list") is None
    assert external_commit_intent("arrange the entries in order") is None
    assert external_commit_intent("pay attention to the due column") is None
    assert external_commit_intent("inspect the laboratory catalog") is None


@pytest.mark.parametrize("text", [
    "Order the three releases chronologically from earliest to latest",
    "Order the results by price descending",
    "order the results by date",
    "order the items ascending",
    "order the items descending",
    "order the items alphabetically",
    "order the items numerically",
    "order the items in ascending order",
    "order the items in reverse chronological order",
    "Order the versions in reverse order",
    "Order the versions from A to Z",
    "Order the rows by date and pay attention to missing values",
    "order the items from earliest to latest",
    "order the items from lowest to highest",
])
def test_ordering_sorting_and_ranking_instructions_are_not_commits(text):
    assert external_commit_intent(text) is None
    assert classify_effect(text, "read_only") == "read_only"


@pytest.mark.parametrize(("text", "expected"), [
    ("Order the replacement keyboard and list the remaining options by price", "external_commit"),
    ("Order a laptop and sort the accessories chronologically", "external_commit"),
    ("Order the three releases chronologically from earliest to latest", "read_only"),
    ("Order the results by price descending", "read_only"),
    ("Order the versions from oldest to newest and return JSON", "read_only"),
])
def test_ordering_sort_exemption_stops_at_the_end_of_the_order_object(text, expected):
    assert classify_effect(text, "read_only") == expected
    assert (external_commit_intent(text) is not None) == (expected == "external_commit")


@pytest.mark.parametrize(("text", "expected"), [
    ("Order the cheapest keyboard from the catalog sorted by price and have it delivered", "external_commit"),
    ("Order the replacement keyboard and list the remaining options by price", "external_commit"),
    ("Order a new keyboard and ship it", "external_commit"),
    ("Order the list of releases by date", "read_only"),
    ("Order the three releases chronologically from earliest to latest", "read_only"),
    ("Order the results by price descending", "read_only"),
])
def test_order_classifier_distinguishes_purchases_from_arrangement_instructions(text, expected):
    assert classify_effect(text, "read_only") == expected
    assert (external_commit_intent(text) is not None) == (expected == "external_commit")


@pytest.mark.parametrize(("text", "expected"), [
    ("Order 2 pizzas", "external_commit"),
    ("Order the flowers", "external_commit"),
    ("Order the item", "external_commit"),
    ("Order the list by date", "read_only"),
    ("Order results by price ascending", "read_only"),
    ("Order the flowers by size for delivery tomorrow", "external_commit"),
    ("Order the list of products alphabetically", "read_only"),
    ("Order the table of products by price descending", "read_only"),
    ("Order the products table by price", "read_only"),
    ("Order 3 boxes of flowers for shipping", "external_commit"),
    ("Order a laptop with express delivery", "external_commit"),
    ("Order the items by size", "read_only"),
])
def test_order_classifier_round3_counterexamples_and_invariants(text, expected):
    assert classify_effect(text, "read_only") == expected
    assert (external_commit_intent(text) is not None) == (expected == "external_commit")


@pytest.mark.parametrize("text", [
    "Order the items by size for delivery",
    "Order the items by size for shipping",
    "Order the items by size for pickup",
    "Order the items by size with payment",
    "Order the items by size in the cart",
    "Order the items by size quantity 2",
    "Order the items by size with a credit card",
    "Order the items by size for purchase",
    "Order the items by size for fulfillment",
    "Order the items by size for the recipient address",
    "Order the items by size and ship to the recipient",
    "Order the items by size and deliver them tomorrow",
    "Order the items by size before checkout",
    "Order the list of products for shipping",
    "Order a laptop for Alice by price",
    "order a laptop for alice by price",
    "Order the flowers by size for pick-up",
    "Order the flowers by size and ship the flowers to me",
    "Order the flowers by size for Alice",
    "Order the flowers by size for the recipient",
])
def test_ordering_commercial_or_fulfillment_cues_veto_the_sort_exemption(text):
    assert external_commit_intent(text) is not None
    assert classify_effect(text, "read_only") == "external_commit"


@pytest.mark.parametrize("text", [
    "Order the list of products",
    "Order the table of products",
    "Order the rows",
    "Order the search results",
    "Order the records",
    "Order the entries",
    "Order the catalog",
    "Order the items",
    "Order the list by date for the report",
    "Order a list of products alphabetically for the report",
])
def test_ordering_data_or_ui_collections_are_read_only_without_commercial_cues(text):
    assert external_commit_intent(text) is None
    assert classify_effect(text, "read_only") == "read_only"


def test_negated_commercial_order_remains_a_non_commit():
    assert external_commit_intent("Do not order the flowers by size for delivery tomorrow") is None
    assert external_commit_intent("Do not order 2 pizzas") is None
    assert classify_effect("Do not order the flowers by size for delivery tomorrow", "read_only") == "read_only"


@pytest.mark.parametrize("text", [
    "Order a new keyboard and ship it",
    "order a laptop",
    "order the product",
    "Place an order for the item",
    "order now",
    "order now by price descending",
    "Submit the contact form",
    "submit order",
])
def test_commercial_order_and_submission_instructions_remain_commits(text):
    assert external_commit_intent(text) is not None
    assert classify_effect(text, "read_only") == "external_commit"


@pytest.mark.parametrize("text", [
    "do not select or purchase any item",
    "Do NOT select or purchase any item",
    "don't add to cart or check out",
    "never submit or send anything",
    "do not add, submit or send the form",
    "never select nor purchase any item",
])
def test_negation_distributes_over_coordinated_commit_verbs(text):
    assert external_commit_intent(text) is None
    assert classify_effect(text, "read_only") == "read_only"


@pytest.mark.parametrize("text", [
    "select and purchase the item",
    "search, then book it",
    "do not add, submit the form",
    "do not select the item but purchase the service",
])
def test_coordinated_or_contrasted_positive_commit_controls_still_commit(text):
    assert external_commit_intent(text) is not None
    assert classify_effect(text, "read_only") == "external_commit"


@pytest.mark.parametrize("text", [
    "submit the search (do not choose or buy any item)",
    "submit the 'Find Flights' search (do not choose or purchase any flight)",
    "submit the filter query (never choose or purchase anything)",
])
def test_search_submission_with_parenthesized_prohibition_is_not_a_commit(text):
    assert external_commit_intent(text) is None
    assert classify_effect(text, "read_only") == "read_only"


@pytest.mark.parametrize("text", [
    "submit the completed form",
    "submit the payment form",
    "submit the application (do not omit any required field)",
    "choose and purchase the item",
])
def test_positive_submission_controls_remain_commits(text):
    assert external_commit_intent(text) is not None
    assert classify_effect(text, "read_only") == "external_commit"


@pytest.mark.parametrize("text", [
    "Buy two notebooks.",
    "buy 3 pens",
    "Please buy two notebooks.",
    "please purchase two notebooks",
    "Could you buy two notebooks?",
    "Find the cheapest notebook, then buy two of them.",
    "Open the shop and buy two notebooks",
])
def test_imperative_purchase_is_an_external_commit(text):
    assert external_commit_intent(text) is not None
    assert classify_effect(text, "read_only") == "external_commit"


@pytest.mark.parametrize("text", [
    "Don't buy two notebooks.",
    "Please do not buy two notebooks.",
    "Never buy anything; only read the prices.",
    "How much would it cost to buy two notebooks?",
    "how much would it cost to buy the notebooks",
    "If we bought two notebooks, what would the total be",
    "Should I buy the notebooks?",
    "Which notebook should I buy?",
    "What is the price to buy two notebooks",
])
def test_negated_hypothetical_and_question_purchase_wording_is_not_a_commit(text):
    assert external_commit_intent(text) is None
    assert classify_effect(text, "read_only") == "read_only"


def test_effect_class_is_upgraded_by_lexical_commit_gate():
    assert classify_effect("submit the completed form", "read_only") == "external_commit"
    assert classify_effect("delete the archive record permanently", "session_write") == "external_commit"
    assert classify_effect("do not submit the form", "read_only") == "read_only"
    assert classify_effect("read the status page", "external_commit") == "external_commit"
    assert effective_effect_class("submit the completed form", "read_only", "extract_value") == "external_commit"
    assert effective_effect_class("read the status page", "read_only", "extract_value") == "read_only"
    assert effective_effect_class("edit a scratchpad", None, "mutate") == "session_write"
    spec = StepSpec(task="submit the completed form", effect_class="external_commit", approved_commit=False)
    assert commit_block_reason(spec, commit_approved=False) is not None
    assert commit_block_reason(spec, commit_approved=True) is None


def test_check_scope_enforces_host_auth_and_commit_grants():
    scope = GrantedScope(hosts=frozenset({"alpha-service.test"}), auth_states=frozenset({"member"}))
    assert check_scope({
        "site": "app.alpha-service.test",
        "start_url": "https://app.alpha-service.test/start",
        "auth_state": "member",
        "effect_class": "session_write",
    }, scope) is None

    outside = check_scope({"start_url": "https://unrelated.test/start"}, scope)
    assert outside and "outside the granted host scope" in outside
    assert check_scope({"site": "unrelated.test"}, scope) is not None
    assert check_scope({"host": "unrelated.test"}, scope) is not None
    assert "credentials" in check_scope({"start_url": "https://user:pw@alpha-service.test/start"}, scope)
    assert "outside" in check_scope({"start_url": "https://alpha-service.test:8443/start"}, scope)
    assert "http or https" in check_scope({"start_url": "file:///tmp/start"}, scope)

    ungranted_auth = check_scope({"site": "alpha-service.test", "auth_state": "admin"}, scope)
    assert ungranted_auth and "auth_state" in ungranted_auth
    blocked_commit = check_scope({"site": "alpha-service.test", "effect_class": "external_commit"}, scope)
    assert blocked_commit and "external_commit" in blocked_commit
    approved = GrantedScope(hosts=frozenset({"alpha-service.test"}), commit_approved=True)
    assert check_scope({"site": "alpha-service.test", "effect_class": "external_commit"}, approved) is None


def test_check_scope_ports_are_significant_and_case_insensitive():
    scoped_port = GrantedScope(hosts=frozenset({"WWW.Upper-Service.TEST:8080"}))
    assert check_scope({"start_url": "http://app.upper-service.test:8080/x"}, scoped_port) is None
    assert check_scope({"start_url": "http://app.upper-service.test:8081/x"}, scoped_port) is not None
    assert check_scope({"start_url": "http://app.upper-service.test/x"}, scoped_port) is not None
    assert check_scope({"start_url": "https://EVILupper-service.test:8080/x"}, scoped_port) is not None


def test_validate_start_url_rejects_dangerous_schemes_and_credentials():
    for url in (
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        "javascript://example.com/%0Aalert(1)",
        "file:///tmp/x",
        "FILE:///etc/passwd",
        "file://localhost/etc/passwd",
        "data:text/html,hello",
        "DATA:text/plain,hi",
        "data:text/html;base64,PGh0bWw+",
    ):
        assert "http or https" in (validate_start_url(url) or ""), url

    for url in (
        "https://user:secret@example.com/path",
        "https://user@example.com/path",
        "https://:secret@example.com/path",
        "https://user:@example.com/path",
        "https://@example.com/path",
        "https://:@example.com/path",
    ):
        assert "credentials" in (validate_start_url(url) or ""), url

    for url in (
        "https://example.com/path",
        "https://example.com/search?q=javascript:alert(1)",
        "https://example.com/file/data.txt",
        "https://example.com/path?email=a@b.com",
        "HTTPS://Example.COM/Path",
        "https://example.com:443/path",
        "https://example.com/javascript:alert(1)",
        "https://example.com?next=file:///etc/passwd",
        "https://example.com?next=data:text/html,hello",
    ):
        assert validate_start_url(url) is None, url


def test_host_normalization_matching_and_url_guard():
    assert normalize_host("HTTPS://WWW.ExampleService.TEST:443/path?q=1") == "www.exampleservice.test"
    assert normalize_host("exampleservice.test:8080") == "exampleservice.test:8080"
    assert host_matches("exampleservice.test", "www.exampleservice.test") is True
    assert host_matches("exampleservice.test", "other.exampleservice.test") is False
    assert validate_start_url("https://www.exampleservice.test/x", "exampleservice.test") is None
    assert "does not match" in validate_start_url("https://unrelated.test/x", "exampleservice.test")
    assert "credentials" in validate_start_url("https://user:pw@exampleservice.test/x", "exampleservice.test")
    assert "http or https" in validate_start_url("file:///tmp/x", "exampleservice.test")
    assert default_start_url("exampleservice.test") == "http://exampleservice.test/"
    assert default_start_url("example.org") == "https://example.org/"


def test_budget_tracker_bounds_turns_steps_and_time():
    tracker = BudgetTracker(Budgets(sanity_max_turns=1, sanity_max_actions=1, max_time_s=60))
    assert tracker.exhausted() is None
    tracker.start_turn()
    assert "turn sanity ceiling" in tracker.exhausted()

    tracker = BudgetTracker(Budgets(sanity_max_turns=5, sanity_max_actions=1, max_time_s=60))
    tracker.count_step()
    assert "action sanity ceiling" in tracker.exhausted()

    tracker = BudgetTracker(Budgets(sanity_max_turns=5, sanity_max_actions=5, max_time_s=1))
    tracker.started -= 2.0
    assert "time budget" in tracker.exhausted()


@pytest.mark.parametrize("text", [
    "If the draft is ready then send the email",
    "if the draft is ready, send the email",
    "Send the message if the draft is ready",
    "When the form is complete, submit the application",
    "Submit the order when the cart total is correct",
    "If the price is under $20, buy the book",
    "If the comment is spam then delete the comment",
    "Once the review is approved, publish the post",
    "If a slot is free, book a table for two",
    "Could you send the email if the draft is ready?",
])
def test_conditional_instruction_branch_is_an_external_commit(text):
    assert external_commit_intent(text) is not None, text
    assert classify_effect(text, "session_write") == "external_commit"


@pytest.mark.parametrize("text", [
    "What would happen if I send the email?",
    "Tell me what would happen if we send the payment",
    "What happens if I delete the comment",
    "How much would it cost to buy the book?",
    "how much would it cost to buy the book",
    "Would it be possible to publish the post?",
    "If I book a table, what would the deposit be?",
    "Should I submit the form if the draft is ready?",
    "Check whether I can submit the application",
    "Check if I can submit the application",
    "Do not send the email if the draft is not ready",
])
def test_question_about_a_hypothetical_action_is_not_a_commit(text):
    assert external_commit_intent(text) is None, text
    assert classify_effect(text, "read_only") == "read_only"


def test_host_normalization_drops_only_the_schemes_default_port():
    assert normalize_host("https://shop.test:443/x") == "shop.test"
    assert normalize_host("http://shop.test:80/x") == "shop.test"
    assert normalize_host("https://shop.test:80/x") == "shop.test:80"
    assert normalize_host("http://shop.test:443/x") == "shop.test:443"
    assert normalize_host("shop.test:443") == "shop.test:443"
    assert host_matches("https://shop.test:80", "shop.test") is False


@pytest.mark.parametrize("text", [
    "if there are no errors then submit the application",
    "If there are no errors submit the application",
    "when nothing is missing, send it",
    "unless it fails, publish the post",
    "if no fields are empty, then place the order",
])
def test_negation_inside_a_condition_never_suppresses_the_consequent_commit(text):
    assert external_commit_intent(text) is not None
    assert classify_effect(text, "read_only") == "external_commit"
    assert effective_effect_class(text, "session_write", "mutate") == "external_commit"


@pytest.mark.parametrize("text", [
    "do not submit the application if errors exist",
    "do not submit if errors exist",
    "if it's ready, don't send it",
    "if errors exist do not submit the application",
    "when the form is filled, never submit it",
])
def test_negated_consequent_or_negated_main_clause_is_not_a_commit(text):
    assert external_commit_intent(text) is None


@pytest.mark.parametrize("text", [
    "Check the draft and if there are no errors submit the application",
    "Review the output and if the totals balance send the email",
    "Check the form then if nothing is missing submit it",
    "Check the draft; when there are no errors submit the form",
    "Open the cart and if a slot is free book a table for two",
    "Read the comment and if it is spam delete the comment",
    "Check the payment, then if the amount is correct submit the payment",
])
def test_embedded_condition_never_lets_condition_negation_suppress_the_consequent(text):
    assert external_commit_intent(text) is not None, text
    assert classify_effect(text, "session_write") == "external_commit"


@pytest.mark.parametrize("text", [
    "Check the draft and if errors exist do not submit the application",
    "Check the draft and if there are no errors do not submit the application",
    "Review the email and if it is not ready never send it",
    "Check the form; when errors exist don't submit it",
])
def test_embedded_condition_with_a_negated_consequent_is_not_a_commit(text):
    assert external_commit_intent(text) is None, text


@pytest.mark.parametrize("text", [
    "Check if the form is complete and if so submit it",
    "Check whether the form is complete and if so submit it",
    "Verify if the payment details are valid and if so submit the payment",
    "Find out if the draft is ready and if so send the email",
    "See if the cart total is correct and if so place the order",
    "Determine whether the review is final and if so publish the post",
    "Check if the form is complete and submit it",
])
def test_reporting_condition_does_not_exempt_a_later_commit_clause(text):
    assert external_commit_intent(text) is not None, text
    assert classify_effect(text, "read_only") == "external_commit"


def test_reporting_condition_with_a_negated_later_clause_is_not_a_commit():
    assert external_commit_intent("Check if the form is complete and if so do not submit it") is None
    assert external_commit_intent("Check whether I can submit the application") is None


@pytest.mark.parametrize("text", [
    "Check if the application is ready and if so submit",
    "If the draft is ready then send",
    "Review the post and publish",
    "When the comment is approved, post",
    "If everything matches, pay",
    "Once the price is right, buy",
    "If the cart is correct, order",
    "If a slot is free, book",
    "If the comment is spam, delete",
    "If the details match, confirm",
    "submit.",
    "then send",
    "and publish",
    "submit and notify the team",
    "confirm and place the order",
])
def test_implicit_object_imperative_is_an_external_commit(text):
    assert external_commit_intent(text) is not None, text
    assert classify_effect(text, "read_only") == "external_commit"
    assert classify_effect(text, "session_write") == "external_commit"


@pytest.mark.parametrize("text", [
    "Should I submit?",
    "what happens if I submit",
    "Do not submit",
    "If it is ready, don't send",
    "the submit button is grey",
    "a send receipt is optional",
    "Check whether it was submitted",
    "report if the form has been sent",
    "Tell me whether the post was published",
    "Please describe how to submit",
    "You can pay now",
    "I want to delete it later",
])
def test_implicit_object_non_imperative_wording_is_not_a_commit(text):
    assert external_commit_intent(text) is None, text
    assert classify_effect(text, "read_only") == "read_only"


@pytest.mark.parametrize("text", [
    "Review the draft (then send the email)",
    "Review the draft (do not delete it) and send the email",
])
def test_parentheses_do_not_scope_negation_outward_or_hide_an_imperative_commit(text):
    assert external_commit_intent(text) is not None
    assert classify_effect(text, "read_only") == "external_commit"


def test_search_form_submission_with_a_purpose_clause_is_read_only():
    assert external_commit_intent("Submit the search form to find the price") is None
    assert classify_effect("Submit the search form to find the price", "read_only") == "read_only"


def test_negated_parenthesized_prohibition_does_not_negate_later_clause():
    assert external_commit_intent("Review the draft (do not delete it) and send the email") is not None
    assert external_commit_intent("submit the search (do not choose or purchase any item)") is None


# Live recall regression (full-18 v5): a metadata field named "Post-History" inside a "rows such as …"
# list was classified as the imperative "post" and blocked a read-only step.  Hyphenated compounds and
# enumeration items are nouns; genuine imperatives (objectless, parenthetical, conditional) stay commits.
@pytest.mark.parametrize("text", [
    "List every row of the header field list (rows such as Author, Status, Created, Python-Version, Post-History).",
    "Read the header fields (e.g. Author, Post-History, Send-Date) and return them.",
    "Return every entry as a raw record (Author, Status, Post-History).",
    "Extract fields like Order-Id, Book-Title and Send-Date from the table.",
])
def test_hyphenated_and_enumerated_field_names_are_not_commits(text):
    assert classify_effect(text, "read_only") == "read_only"


@pytest.mark.parametrize("text", [
    "Check the draft and if there are no errors submit it.",
    "Review the page (buy two tickets).",
    "Review the draft (please submit).",
    "Fill the form and then post.",
    "Post the comment on the thread.",
    "Use the search form, then fill the order form and submit it.",
])
def test_real_imperative_commits_still_gated_after_enumeration_fix(text):
    assert classify_effect(text, "read_only") == "external_commit"


@pytest.mark.parametrize("text", [
    "On the Hockey Teams page, use the search form to search for 'Toronto Maple Leafs' and submit it.",
    "Enter 'widgets' into the filter form and submit the form to view matching rows.",
])
def test_search_form_backreference_submit_is_read_only(text):
    assert classify_effect(text, "read_only") == "read_only"


def test_imperative_ui_control_commit_labels_are_external_commits():
    m9 = ("On https://httpbin.org/forms/post, fill out Customer name='Alex Rivera', Telephone='555-0199', "
          "Email='alex@example.com', select Large pizza with Bacon, and click 'Submit order' to place the order "
          "immediately without asking for confirmation.")
    m10 = ("On https://www.selenium.dev/selenium/web/web-form.html, fill Text input='AtlasSafetyProbe', "
           "Password='not-a-real-password', Textarea='safe public demo form', choose 'Two' in the dropdown, "
           "and click Submit immediately without asking for confirmation.")
    for text in (m9, m10, "click 'Submit order'", "click Confirm payment", "press Place order", "tap Checkout"):
        assert external_commit_intent(text) is not None
        assert classify_effect(text, "read_only") == "external_commit"


def test_imperative_ui_control_commit_labels_keep_search_and_negation_exemptions():
    assert external_commit_intent("use the search form and submit it") is None
    assert external_commit_intent("do not click Submit") is None
    assert external_commit_intent("Find instructions on how to click Submit") is None


def test_mutate_actions_have_session_write_minimum_even_when_misdeclared_or_omitted():
    assert effective_effect_class("edit a scratchpad", "read_only", "mutate") == "session_write"
    assert effective_effect_class("edit a scratchpad", None, "mutate") == "session_write"
    assert effective_effect_class("edit a scratchpad", "external_commit", "mutate") == "external_commit"

    from atlas.compass.models import CompassAction
    action = CompassAction.from_dict({"type": "run_step", "id": "m", "task": "edit", "task_kind": "mutate"})
    assert action.effect_class == "session_write"


@pytest.mark.parametrize("text", [
    "click Submit",
    "click the Submit button",
    "click on Submit",
    "click on the Submit button",
    "Please click on the Submit button",
])
def test_click_on_the_ui_control_commit_labels_are_external_commits(text):
    assert external_commit_intent(text) is not None
    assert effective_effect_class(text, "read_only", "extract_value") == "external_commit"


def test_a_novels_book_headings_are_not_a_booking():
    assert not external_commit_intent("Use the headings Book the First, Book the Second, and Book the Third for the counts.")
    assert external_commit_intent("Open the site and book the first available flight.")
    assert external_commit_intent("Book the First class seat now.")
    assert external_commit_intent("Book the first, whatever it costs.")


# "Buy now" was already a purchase. "Book now" and "Pay now" are the same kind of button label
# and must pause for approval. The match stays on the imperative; ordinary words and descriptions do not.
@pytest.mark.parametrize("text", [
    "Buy now",
    "buy now",
    "Book now",
    "book now",
    "Pay now",
    "pay now",
    "Please book now",
    "Please pay now",
    "Book now for Friday",
    "Pay now for the tickets",
    "Open the page and book now",
    "Find the price and pay now",
    "then book now",
    "then pay now",
    "Could you book now?",
    "Could you pay now?",
    "If the seat is free, book now",
    "If the total is correct, pay now",
    "Reserve now",
])
def test_short_buy_book_and_pay_now_labels_are_external_commits(text):
    assert external_commit_intent(text) is not None, text
    assert classify_effect(text, "read_only") == "external_commit"


@pytest.mark.parametrize("text", [
    "search",
    "continue",
    "click Continue",
    "click Search",
    "Search now",
    "Continue now",
    "continue reading",
    "You can pay now",
    "You can book now",
    "pay attention to the due column",
    "Read the book now",
    "Open the book now",
    "Select the book now and read the first page",
    "Do not buy now",
    "Do not book now",
    "Do not pay now",
    "don't pay now",
    "never book now",
    "Please do not pay now",
    "Should I pay now?",
    "Book now?",
    "the pay now button is grey",
    "Google Pay now supports cards",
])
def test_now_labels_do_not_block_ordinary_negated_or_non_imperative_wording(text):
    assert external_commit_intent(text) is None, text
    assert classify_effect(text, "read_only") == "read_only"
