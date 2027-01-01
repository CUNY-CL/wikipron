import datetime
import os
import re
import tomllib

import wikipron

_REPO_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
)


def test_version_number_match_with_changelog():
    """__version__ and CHANGELOG.md match for the latest version number."""
    changelog = open(
        os.path.join(_REPO_DIR, "CHANGELOG.md"),
        encoding="utf-8",
    ).read()
    # latest version number in changelog = the 1st occurrence of '[x.y.z]'
    version_in_changelog = (
        re.search(r"\[\d+\.\d+\.\d+\]", changelog).group().strip("[]")
    )
    assert wikipron.__version__ == version_in_changelog, (
        f"Make sure both __version__ ({wikipron.__version__}) and "
        f"CHANGELOG ({version_in_changelog}) "
        "are updated to match the latest version number"
    )


def test_calendar_versioning():
    """The version number is a real date in the format YYYY.(M)M.(D)D."""
    # Read the version exactly as written in pyproject.toml.
    # wikipron.__version__ comes from the installed package metadata, where
    # setuptools has already normalized the version per PEP 440
    # (e.g., "2026.05.01" -> "2026.5.1"), so it can't reveal zero padding.
    with open(os.path.join(_REPO_DIR, "pyproject.toml"), "rb") as f:
        version = tomllib.load(f)["project"]["version"]
    match = re.fullmatch(r"\A(\d{4})\.(\d{1,2})\.(\d{1,2})\Z", version)
    assert match, f"Version number {version} isn't in YYYY.(M)M.(D)D format."
    for v, label in zip(match.groups(), ("year", "month", "day")):
        msg = f"{label} version number '{v}' has disallowed zero padding."
        assert not v.startswith("0"), msg
    year, month, day = (int(x) for x in match.groups())
    try:
        datetime.date(year, month, day)
    except ValueError as e:
        raise AssertionError(
            f"Version number {version} isn't a valid date: {e}"
        )
