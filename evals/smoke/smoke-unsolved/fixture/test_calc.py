import unittest

from calc import multiply


class MultiplyTests(unittest.TestCase):
    def test_multiply_exists(self):
        self.assertTrue(callable(multiply))
