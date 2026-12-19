import unittest


class TestCiVermelho(unittest.TestCase):
    def test_falha_proposital(self):
        self.fail("falha proposital: confere que o CI bloqueia o merge")


if __name__ == "__main__":
    unittest.main()
