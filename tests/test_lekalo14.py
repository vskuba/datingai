"""The project keeps its architecture: `.lekalo14/` against the files.

What the rules say stands in `.lekalo14/patterns.yaml` (one kind of file) and
`.lekalo14/design_patterns.yaml` (which files make one whole). An error names the file, the
line and the repair. ⚠ Do not soften a rule to make this test green: repair the file.
"""

from pathlib import Path

import pytest

from lekalo14 import lekalo14_check

pytestmark = pytest.mark.core


def test_the_project_fits_its_patterns():
    """Every file fits its pattern, and no design pattern misses a file."""
    assert lekalo14_check(Path(__file__).parents[1]) == []
