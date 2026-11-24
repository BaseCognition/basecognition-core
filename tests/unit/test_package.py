import basecognition


def test_version_is_exposed() -> None:
    assert basecognition.__version__ == "0.1.0"
    assert basecognition.RUNTIME_VERSION.startswith("basecognition-core/")
