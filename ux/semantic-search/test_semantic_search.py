import math
import unittest

from verify import chunk, quantize, verify


def word(text, i, speaker="A"):
    return dict(text=text, startMs=i, endMs=i+1, speaker=speaker)


class SearchContractTests(unittest.TestCase):
    def test_portable_cases(self):
        verify()

    def test_word_limit_and_original_indices_on_long_transcript(self):
        words = [word("word", i) for i in range(100_000)]
        result = chunk(words, lambda text: 10 + text.count(" "))
        sizes = [len(p["positions"]) for p in result]
        self.assertEqual(sizes, [120] * 833 + [40])
        self.assertEqual([i for p in result for i in p["positions"]], list(range(len(words))))

    def test_sentence_boundary_on_overflow_and_empty_turn_barrier(self):
        items = [word(w, i) for i, w in enumerate(["one", "two。", "three", "four", "five"])]
        items.extend([word(" ", 5, "B"), word("six", 6)])
        result = chunk(items, lambda text: 510 + text.count(" "))
        self.assertEqual([p["text"] for p in result], ["one two。", "three four five", "six"])
        self.assertEqual([p["turns"] for p in result], [[0], [0], [6]])

    def test_word_and_token_limits_are_inclusive(self):
        items = [word("w", i) for i in range(121)]
        for overhead, size in [(392, 120), (393, 119)]:
            result = chunk(items, lambda text: overhead + len(text.split()))
            self.assertEqual([len(p["positions"]) for p in result], [size, 121-size])

    def test_invalid_embedding(self):
        for row in ([1] * 256, [1] * 767 + [math.nan], [math.inf] * 768):
            self.assertIsNone(quantize(row))
