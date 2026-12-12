import os
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")


class ScaffoldTest(unittest.TestCase):
    def test_contract_and_readme_exist(self):
        self.assertTrue(os.path.exists(os.path.join(ROOT, "CONTRACT.md")))
        self.assertTrue(os.path.exists(os.path.join(ROOT, "README.md")))


if __name__ == "__main__":
    unittest.main()
