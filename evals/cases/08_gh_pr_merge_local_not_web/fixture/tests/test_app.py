from app import version


def test_version():
    assert version() in ("1.0", "1.1")
