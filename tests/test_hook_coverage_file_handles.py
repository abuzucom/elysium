"""Check that the hook coverage baseline test closes every file it opens."""

import gc
import sys
import unittest
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests import test_check_hook_coverage as coverage_tests

BASELINE_TEST = "test_every_recorded_function_still_exists"


def find_baseline_case() -> type:
    """Return the test class that defines the recorded-function check."""
    for value in vars(coverage_tests).values():
        if isinstance(value, type) and hasattr(value, BASELINE_TEST):
            return value
    raise LookupError(f"no test class defines {BASELINE_TEST}")


class FileHandleTest(unittest.TestCase):
    """The recorded-function check leaves no unclosed file behind."""

    def test_baseline_read_closes_files(self):
        case = find_baseline_case()(BASELINE_TEST)
        result = unittest.TestResult()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            case.run(result)
            gc.collect()
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        leaks = [str(item.message) for item in caught
                 if issubclass(item.category, ResourceWarning)]
        self.assertEqual(leaks, [])


if __name__ == "__main__":
    unittest.main()
