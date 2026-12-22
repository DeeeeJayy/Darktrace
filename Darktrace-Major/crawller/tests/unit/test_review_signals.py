from src.pipeline.runner import _review_signals


def test_review_signals_flag_illicit_trade_categories_for_analyst_review():
    signals = _review_signals(
        "Marketplace page",
        "Listings mention firearms for sale, child trafficking and fentanyl for sale.",
    )
    by_category = {signal["category"]: signal for signal in signals}
    assert {"weapons_trade", "human_trafficking", "drug_trade"}.issubset(by_category)
    assert all(signal["confidence"] == "low" and signal["requires_analyst_review"] for signal in signals)


def test_review_signals_use_word_boundaries_to_reduce_substring_false_positives():
    assert _review_signals("Drugstore directory", "A firearmsafety guide for hunters.") == []
