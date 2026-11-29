import pytest

from mycilinder.config import ConfigError, Loader, parse_duration


def test_defaults_when_unset_or_blank() -> None:
    env = Loader.from_mapping({"BLANK": "   "})
    assert env.string("MISSING", "d") == "d"
    assert env.string("BLANK", "d") == "d"
    assert env.integer("MISSING", 7) == 7
    assert env.boolean("MISSING", True) is True
    assert env.duration("MISSING", 1.5) == 1.5
    assert env.string_list("MISSING", ["a"]) == ["a"]
    env.raise_if_errors()


def test_parsed_values() -> None:
    env = Loader.from_mapping({"S": " x ", "I": "42", "B": "TRUE", "D": "1m30s", "L": "a, ,b,"})
    assert env.string("S") == "x"
    assert env.integer("I", 0) == 42
    assert env.boolean("B", False) is True
    assert env.duration("D", 0) == 90
    assert env.string_list("L", []) == ["a", "b"]
    env.raise_if_errors()


def test_collects_every_error() -> None:
    env = Loader.from_mapping({"I": "x", "B": "maybe", "D": "5 minutes", "R": "9"})
    env.required("NEEDED")
    env.integer("I", 1)
    env.boolean("B", False)
    env.duration("D", 1)
    env.integer("R", 1, maximum=5)
    with pytest.raises(ConfigError) as exc:
        env.raise_if_errors()
    keys = [e.split(":")[0] for e in exc.value.errors]
    assert keys == ["NEEDED", "I", "B", "D", "R"]


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("30", 30), ("2.5", 2.5), ("250ms", 0.25), ("45s", 45), ("15m", 900), ("1h30m", 5400)],
)
def test_parse_duration(text: str, seconds: float) -> None:
    assert parse_duration(text) == pytest.approx(seconds)


@pytest.mark.parametrize("text", ["", "m", "1d", "1m x", "-3", "s1"])
def test_parse_duration_rejects(text: str) -> None:
    with pytest.raises(ValueError):
        parse_duration(text)
