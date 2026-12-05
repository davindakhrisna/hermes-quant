import unittest

from rag import DIM, embed


class EmbeddingTests(unittest.TestCase):
    def test_deterministic(self) -> None:
        self.assertEqual(embed("bitcoin breakout loss"), embed("bitcoin breakout loss"))

    def test_unit_norm(self) -> None:
        vector = embed("mean reversion win")
        norm = sum(value * value for value in vector) ** 0.5
        self.assertAlmostEqual(norm, 1.0, places=6)

    def test_similar_text_scores_higher(self) -> None:
        def cosine(a, b):
            return sum(x * y for x, y in zip(a, b))
        base = embed("bitcoin scalp loss regime shift")
        close = embed("bitcoin scalp loss regime change")
        far = embed("ethereum mean reversion profit")
        self.assertGreater(cosine(base, close), cosine(base, far))

    def test_empty_text_is_zero_vector(self) -> None:
        self.assertEqual(len(embed("")), DIM)
        self.assertEqual(sum(embed("")), 0.0)
