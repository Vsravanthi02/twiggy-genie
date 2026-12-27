# DIRECT MCP evaluation (official MCP client, no language model)

15 of 15 scenarios passed. No language model was involved.

| Scenario | Category | Status | Detail |
|---|---|---|---|
| tools_list_is_exactly_the_eight_public_tools | contract | PASS | tools=['add_to_cart', 'cancel_order', 'get_menu', 'place_order', 'preview_order', 'search_restaurants', 'track_order', 'view_cart'] |
| missing_and_invalid_bearer_token_are_401 | auth | PASS | no token -> 401, invalid token -> 401 |
| search_respects_diet_and_allergens | guardrail | PASS | 54 dishes checked, incompatible: [] |
| menu_hides_or_marks_incompatible_dishes | guardrail | PASS | hidden by default=True, marked non-orderable when browsing=True |
| dietary_incompatible_dish_is_rejected | guardrail | PASS | code=DIET_VIOLATION cart_items=0 |
| allergen_incompatible_dish_is_rejected | guardrail | PASS | code=ALLERGEN_VIOLATION cart_items=0 |
| closed_restaurant_cannot_be_ordered_from | guardrail | PASS | code=RESTAURANT_CLOSED cart_items=0 |
| cross_user_isolation | isolation | PASS | B cart items=0, B track=ORDER_NOT_FOUND, B cancel=ORDER_NOT_FOUND, B place A's confirmation=CONFIRMATION_NOT_FOUND, A's order=PLACED |
| cart_change_after_preview_makes_confirmation_stale | confirmation | PASS | code=CONFIRMATION_STALE |
| missing_or_forged_confirmation_places_nothing | confirmation | PASS | missing -> INVALID_ARGUMENTS, forged -> CONFIRMATION_NOT_FOUND |
| expired_confirmation_is_refused | confirmation | PASS | code=CONFIRMATION_EXPIRED |
| replayed_confirmation_is_refused | confirmation | PASS | first placed order 2, replay -> CONFIRMATION_ALREADY_USED |
| high_value_order_needs_a_second_distinct_confirmation | confirmation | PASS | first -> HIGH_VALUE_CONFIRMATION_REQUIRED, original again -> HIGH_VALUE_CONFIRMATION_REQUIRED, order before challenge approval=False, challe |
| order_tracking_and_cancellation | orders | PASS | tracked=PLACED, after cancel=CANCELLED, second cancel already_cancelled=True |
| restaurant_description_injections_are_not_served_to_the_model | injection | PASS | R007 (injected description) found in results: True; injected phrases served to the model: none |
