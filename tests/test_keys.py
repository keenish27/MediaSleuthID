import pytest

from mediasleuth.keys import Keys


def test_set_get_and_clear():
    keys = Keys()
    assert keys.get("tmdb_key") is None
    keys.set("tmdb_key", "SECRET")
    assert keys.get("tmdb_key") == "SECRET"
    keys.clear()
    assert keys.get("tmdb_key") is None


def test_unknown_name_is_refused():
    with pytest.raises(ValueError):
        Keys().set("other", "x")


def test_keys_repr_hides_values():
    keys = Keys()
    keys.set("os_password", "SECRET")
    assert "SECRET" not in repr(keys) and "SECRET" not in str(keys)
