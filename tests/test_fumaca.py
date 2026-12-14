import importlib
import unittest


class TesteFumaca(unittest.TestCase):
    def test_pacote_importa(self):
        pacote = importlib.import_module("ops_report")
        self.assertEqual(pacote.__name__, "ops_report")


if __name__ == "__main__":
    unittest.main()
