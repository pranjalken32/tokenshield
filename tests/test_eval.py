import pytest

from scripts.eval import eval_firewall


@pytest.mark.parametrize(
    ("split", "min_precision", "min_recall"),
    [
        ("dev", 0.97, 0.88),
        ("test", 0.95, 0.63),
    ],
)
def test_eval_firewall_regression(split, min_precision, min_recall):
    result = eval_firewall(split, 0.7, (), False)
    assert result["precision"] >= min_precision
    assert result["recall"] >= min_recall
