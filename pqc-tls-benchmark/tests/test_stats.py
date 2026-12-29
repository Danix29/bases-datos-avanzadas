import pytest

from stats import compare, percentile


def test_percentile_interpolates() -> None:
    assert percentile([4.0, 1.0, 3.0, 2.0], 50) == 2.5
    assert percentile([1.0, 2.0], 100) == 2.0
    assert percentile([7.0], 99) == 7.0


def test_percentile_rejects_empty_input() -> None:
    with pytest.raises(ValueError):
        percentile([], 50)


def test_compare_uses_paired_rounds() -> None:
    result = compare([10.0, 20.0, 30.0], [11.0, 21.0, 31.0])
    assert result.baseline == 20.0
    assert result.candidate == 21.0
    assert result.delta == 1.0
    assert result.low == result.high == 1.0
    assert result.percent == pytest.approx(5.0)


def test_compare_is_reproducible_and_brackets_the_median() -> None:
    a, b = [5.0, 5.2, 4.9, 5.1, 5.0], [5.4, 5.3, 5.5, 5.2, 5.6]
    first = compare(a, b)
    assert first == compare(a, b)
    assert first.low <= first.delta <= first.high


@pytest.mark.parametrize("a, b", [([], []), ([1.0], [1.0, 2.0])])
def test_compare_rejects_unpaired_input(a: list[float], b: list[float]) -> None:
    with pytest.raises(ValueError):
        compare(a, b)
