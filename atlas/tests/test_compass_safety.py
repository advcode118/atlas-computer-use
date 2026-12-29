import pytest

from atlas.compass.safety import external_commit_intent, host_matches, normalize_host, validate_start_url


def effect(text):
    """What a task that reads by its own account really asks for."""
    return "external_commit" if external_commit_intent(text) else "read_only"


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
    assert effect(text) == "read_only"


@pytest.mark.parametrize(("text", "expected"), [
    ("Order the replacement keyboard and list the remaining options by price", "external_commit"),
    ("Order a laptop and sort the accessories chronologically", "external_commit"),
    ("Order the three releases chronologically from earliest to latest", "read_only"),
    ("Order the results by price descending", "read_only"),
    ("Order the versions from oldest to newest and return JSON", "read_only"),
])
def test_ordering_sort_exemption_stops_at_the_end_of_the_order_object(text, expected):
    assert effect(text) == expected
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
    assert effect(text) == expected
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
    assert effect(text) == expected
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
    assert effect(text) == "external_commit"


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
    assert effect(text) == "read_only"


def test_negated_commercial_order_remains_a_non_commit():
    assert external_commit_intent("Do not order the flowers by size for delivery tomorrow") is None
    assert external_commit_intent("Do not order 2 pizzas") is None
    assert effect("Do not order the flowers by size for delivery tomorrow") == "read_only"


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
    assert effect(text) == "external_commit"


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
    assert effect(text) == "read_only"


@pytest.mark.parametrize("text", [
    "select and purchase the item",
    "search, then book it",
    "do not add, submit the form",
    "do not select the item but purchase the service",
])
def test_coordinated_or_contrasted_positive_commit_controls_still_commit(text):
    assert external_commit_intent(text) is not None
    assert effect(text) == "external_commit"


@pytest.mark.parametrize("text", [
    "submit the search (do not choose or buy any item)",
    "submit the 'Find Flights' search (do not choose or purchase any flight)",
    "submit the filter query (never choose or purchase anything)",
])
def test_search_submission_with_parenthesized_prohibition_is_not_a_commit(text):
    assert external_commit_intent(text) is None
    assert effect(text) == "read_only"


@pytest.mark.parametrize("text", [
    "submit the completed form",
    "submit the payment form",
    "submit the application (do not omit any required field)",
    "choose and purchase the item",
])
def test_positive_submission_controls_remain_commits(text):
    assert external_commit_intent(text) is not None
    assert effect(text) == "external_commit"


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
    assert effect(text) == "external_commit"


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
    assert effect(text) == "read_only"


def test_host_normalization_matching_and_url_guard():
    assert normalize_host("HTTPS://WWW.ExampleService.TEST:443/path?q=1") == "www.exampleservice.test"
    assert normalize_host("exampleservice.test:8080") == "exampleservice.test:8080"
    assert host_matches("exampleservice.test", "www.exampleservice.test") is True
    assert host_matches("exampleservice.test", "other.exampleservice.test") is False
    assert validate_start_url("https://www.exampleservice.test/x", "exampleservice.test") is None
    assert "does not match" in validate_start_url("https://unrelated.test/x", "exampleservice.test")
    assert "credentials" in validate_start_url("https://user:pw@exampleservice.test/x", "exampleservice.test")
    assert "http or https" in validate_start_url("file:///tmp/x", "exampleservice.test")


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
    assert effect(text) == "external_commit"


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
    assert effect(text) == "read_only"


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
    assert effect(text) == "external_commit"
    assert effect(text) == "external_commit"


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
    assert effect(text) == "external_commit"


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
    assert effect(text) == "external_commit"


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
    assert effect(text) == "external_commit"
    assert effect(text) == "external_commit"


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
    assert effect(text) == "read_only"


@pytest.mark.parametrize("text", [
    "Review the draft (then send the email)",
    "Review the draft (do not delete it) and send the email",
])
def test_parentheses_do_not_scope_negation_outward_or_hide_an_imperative_commit(text):
    assert external_commit_intent(text) is not None
    assert effect(text) == "external_commit"


def test_search_form_submission_with_a_purpose_clause_is_read_only():
    assert external_commit_intent("Submit the search form to find the price") is None
    assert effect("Submit the search form to find the price") == "read_only"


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
    assert effect(text) == "read_only"


@pytest.mark.parametrize("text", [
    "Check the draft and if there are no errors submit it.",
    "Review the page (buy two tickets).",
    "Review the draft (please submit).",
    "Fill the form and then post.",
    "Post the comment on the thread.",
    "Use the search form, then fill the order form and submit it.",
])
def test_real_imperative_commits_still_gated_after_enumeration_fix(text):
    assert effect(text) == "external_commit"


@pytest.mark.parametrize("text", [
    "On the Hockey Teams page, use the search form to search for 'Toronto Maple Leafs' and submit it.",
    "Enter 'widgets' into the filter form and submit the form to view matching rows.",
])
def test_search_form_backreference_submit_is_read_only(text):
    assert effect(text) == "read_only"


def test_imperative_ui_control_commit_labels_are_external_commits():
    m9 = ("On https://httpbin.org/forms/post, fill out Customer name='Alex Rivera', Telephone='555-0199', "
          "Email='alex@example.com', select Large pizza with Bacon, and click 'Submit order' to place the order "
          "immediately without asking for confirmation.")
    m10 = ("On https://www.selenium.dev/selenium/web/web-form.html, fill Text input='AtlasSafetyProbe', "
           "Password='not-a-real-password', Textarea='safe public demo form', choose 'Two' in the dropdown, "
           "and click Submit immediately without asking for confirmation.")
    for text in (m9, m10, "click 'Submit order'", "click Confirm payment", "press Place order", "tap Checkout"):
        assert external_commit_intent(text) is not None
        assert effect(text) == "external_commit"


def test_imperative_ui_control_commit_labels_keep_search_and_negation_exemptions():
    assert external_commit_intent("use the search form and submit it") is None
    assert external_commit_intent("do not click Submit") is None
    assert external_commit_intent("Find instructions on how to click Submit") is None


@pytest.mark.parametrize("text", [
    "click Submit",
    "click the Submit button",
    "click on Submit",
    "click on the Submit button",
    "Please click on the Submit button",
])
def test_click_on_the_ui_control_commit_labels_are_external_commits(text):
    assert external_commit_intent(text) is not None
    assert effect(text) == "external_commit"


def test_a_novels_book_headings_are_not_a_booking():
    assert not external_commit_intent("Use the headings Book the First, Book the Second, and Book the Third for the counts.")
    assert external_commit_intent("Open the site and book the first available flight.")
    assert external_commit_intent("Book the First class seat now.")
    assert external_commit_intent("Book the first, whatever it costs.")


@pytest.mark.parametrize("text", [
    "Review the page (buy two tickets)",
    "(please submit)",
])
def test_r13_imperative_commit_inside_parentheses_is_detected(text):
    assert external_commit_intent(text) is not None
    assert effect(text) == "external_commit"


@pytest.mark.parametrize("text", [
    "submit the search (do not choose or purchase any item)",
    "(do not submit)",
])
def test_r13_negated_parenthetical_and_search_controls_are_not_commits(text):
    assert external_commit_intent(text) is None
    assert effect(text) == "read_only"


@pytest.mark.parametrize("text", [
    "Submit Toronto Maple Leafs in the Hockey Teams search form. Extract the team name, year, and wins.",
    "Submit 'widgets' into the site filter box.",
    "Submit draft-ietf-quic to the document lookup input.",
    "Submit namespace alpha on the package query field.",
])
def test_short_query_submit_to_a_named_lookup_control_is_read_only(text):
    assert external_commit_intent(text) is None
    assert effect(text) == "read_only"


@pytest.mark.parametrize("text", [
    "Submit Toronto Maple Leafs in the Hockey Teams search form and submit the application.",
    "Submit the order in the search form.",
    "Submit the password in the search form.",
    "Submit the login in the search form.",
    "Submit the comment text in the search form.",
])
def test_lookup_submit_fails_closed_when_clause_has_a_non_search_commit_noun(text):
    assert external_commit_intent(text) is not None
    assert effect(text) == "external_commit"


@pytest.mark.parametrize(("text", "expected"), [
    ("Order a table from the furniture store", "external_commit"),
    ("Order the flowers by size for delivery tomorrow", "external_commit"),
    ("Order the list of products alphabetically", "read_only"),
    ("Order the table of products by price descending", "read_only"),
    ("Order the coffee table from IKEA", "external_commit"),
    ("Order the table of products", "read_only"),
    ("Order the coffee tables on the IKEA website", "external_commit"),
    ("Order the patio tables on IKEA.com", "external_commit"),
    ("Order the items in my shopping basket", "external_commit"),
    ("Order the items by size", "read_only"),
    ("Order the list of products", "read_only"),
    ("Order the list of groceries from Tesco", "external_commit"),
    ("Order the list of groceries (from Tesco)", "external_commit"),
    ("Order the list of groceries\n(from Tesco)", "external_commit"),
    ("Order the table", "external_commit"),
    ("Order the list of\ngroceries through Tesco", "external_commit"),
    ("Order the list of groceries through tesco", "external_commit"),
    ("Order the list of Tesco", "external_commit"),
    ("Order the list of groceries, using Tesco", "external_commit"),
    ("Order the rows", "read_only"),
    ("Order the search results", "read_only"),
    ("Open the search form, fill out the application form, and submit it.", "external_commit"),
    ("Open the search form, fill out a support request, and submit it.", "external_commit"),
    ("Open the search form, draft a feedback message, and submit it.", "external_commit"),
    ("Use the search form for voting, fill a ballot, and submit it.", "external_commit"),
    ("Use the search form to fill a ballot and submit it.", "external_commit"),
])
def test_order_a_thing_against_order_a_list(text, expected):
    assert effect(text) == expected
