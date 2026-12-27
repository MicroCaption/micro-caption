import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import time
import unittest

import numpy as np

from microcaption.asr.pipeline import ASRPipeline, HypothesisBuffer
from microcaption.io.base import AudioChunk


def _texts(words):
    """Extract just the word strings from a list of (start, end, text) tuples."""
    return [w[2] for w in words]


def _hyp(*pairs, dur=0.5):
    """Build a hypothesis [(text, start, end), ...] with sequential timestamps."""
    out = []
    t = 0.0
    for text in pairs:
        out.append((text, t, t + dur))
        t += dur
    return out


class TestHypothesisBuffer(unittest.TestCase):
    """LocalAgreement-2: commit a word only once two hypotheses agree on it."""

    def test_nothing_commits_on_first_hypothesis(self):
        h = HypothesisBuffer()
        h.insert(_hyp('Hello', 'there'), offset=0.0)
        self.assertEqual(_texts(h.flush()), [])  # no prior hypothesis to agree with

    def test_commits_agreed_prefix_only(self):
        h = HypothesisBuffer()
        h.insert(_hyp('Hello', 'there'), offset=0.0)
        h.flush()
        # Second hypothesis extends the first — the shared prefix is now stable.
        h.insert(_hyp('Hello', 'there', 'world'), offset=0.0)
        self.assertEqual(_texts(h.flush()), ['Hello', 'there'])
        # 'world' is still unconfirmed (only seen once).
        self.assertEqual(_texts(h.buffer), ['world'])

    def test_append_only_never_recommits(self):
        h = HypothesisBuffer()
        committed = []
        # Three growing hypotheses of the same utterance.
        for n in range(2, 5):
            words = _hyp(*['Hello', 'there', 'world', 'now'][:n])
            h.insert(words, offset=0.0)
            committed += _texts(h.flush())
        committed += _texts(h.flush_final())
        # Each word committed exactly once, in order, with no duplicates.
        self.assertEqual(committed, ['Hello', 'there', 'world', 'now'])

    def test_disagreement_holds_the_tail(self):
        h = HypothesisBuffer()
        h.insert(_hyp('the', 'cat'), offset=0.0)
        h.flush()
        # The model revised the last word (cat -> hat): only the stable 'the' commits.
        h.insert(_hyp('the', 'hat'), offset=0.0)
        self.assertEqual(_texts(h.flush()), ['the'])
        self.assertEqual(_texts(h.buffer), ['hat'])

    def test_commit_before_holds_recent_words(self):
        # Words at 0-0.5, 0.5-1.0, 1.0-1.5; agreed across two hypotheses.
        h = HypothesisBuffer()
        h.insert(_hyp('Hello', 'there', 'world'), offset=0.0)
        h.flush(commit_before=1.0)
        h.insert(_hyp('Hello', 'there', 'world'), offset=0.0)
        # With a cutoff at 1.0, 'world' (ends 1.5) is held back as look-ahead.
        self.assertEqual(_texts(h.flush(commit_before=1.0)), ['Hello', 'there'])
        self.assertEqual(_texts(h.buffer), ['world'])
        # Once the cutoff advances past it, 'world' is released.
        h.insert(_hyp('Hello', 'there', 'world'), offset=0.0)
        self.assertEqual(_texts(h.flush(commit_before=2.0)), ['world'])

    def test_flush_final_force_commits_tail(self):
        h = HypothesisBuffer()
        h.insert(_hyp('end', 'of', 'sentence'), offset=0.0)
        h.flush()  # nothing agreed yet -> all three sit in buffer
        forced = h.flush_final()
        self.assertEqual(_texts(forced), ['end', 'of', 'sentence'])
        self.assertEqual(h.buffer, [])

    def test_offset_makes_timestamps_absolute(self):
        h = HypothesisBuffer()
        h.insert(_hyp('Hello', 'there'), offset=10.0)
        h.flush()
        h.insert(_hyp('Hello', 'there', 'world'), offset=10.0)
        committed = h.flush()
        self.assertAlmostEqual(committed[0][0], 10.0)   # start shifted by offset
        self.assertAlmostEqual(committed[-1][1], 11.0)  # end of 'there'

    def test_committed_words_are_filtered_from_later_hypotheses(self):
        h = HypothesisBuffer()
        h.insert(_hyp('Hello', 'there'), offset=0.0)
        h.flush()
        h.insert(_hyp('Hello', 'there', 'world'), offset=0.0)
        h.flush()  # commits Hello, there -> last_committed_time = 1.0
        # A later hypothesis still re-emits the committed words (left-context);
        # they must be filtered so only the new word can commit.
        h.insert(_hyp('Hello', 'there', 'world', 'today'), offset=0.0)
        committed = h.flush()
        self.assertNotIn('Hello', _texts(committed))
        self.assertNotIn('there', _texts(committed))
        self.assertEqual(_texts(committed), ['world'])


class _FakeBackend:
    """Hears one word per second of audio, but only up to speech_until.

    The samples carry their own clock (value = stream time), so the backend can
    tell which part of the stream it was given.
    """
    supports_words = True
    name = 'fake'

    def __init__(self, speech_until):
        self.speech_until = speech_until
        self.lengths = []

    def transcribe_words(self, samples):
        self.lengths.append(len(samples) / 16000)
        start = float(samples[0])
        first = int(np.ceil(start - 1e-3))
        last = int(min(float(samples[-1]) - 0.5, self.speech_until - 1))
        return [(f' w{n}', n - start, n - start + 0.5) for n in range(first, last + 1)]


class TestStreamingBufferLimit(unittest.TestCase):
    """No pass may see much more than max_buffer_duration, whatever the sound."""

    def _run(self, speech_until, seconds=60, chunk=0.1):
        config = {
            'chunk_duration': 2.0, 'step_duration': 0.7, 'min_chunk_duration': 0.6,
            'max_buffer_duration': 14.0, 'context_duration': 2.0, 'review_delay': 4.0,
        }
        backend = _FakeBackend(speech_until)
        pipe = ASRPipeline(config, shared_backend=backend)
        captions = []
        pipe.set_caption_callback(lambda r: captions.append(r.text))
        pipe.start()
        try:
            for i in range(int(seconds / chunk)):
                n = int(chunk * 16000)
                # +1 keeps every sample well above the silence threshold.
                t = i * chunk + np.arange(n) / 16000
                pipe._audio_q.put(AudioChunk(
                    samples=t.astype(np.float32) + 1.0, timestamp=(i + 1) * chunk))
            deadline = time.monotonic() + 10
            while not pipe._audio_q.empty() and time.monotonic() < deadline:
                time.sleep(0.01)
        finally:
            pipe.stop()
        return backend.lengths, ' '.join(captions).lower().split()

    def test_sound_without_words_stays_bounded(self):
        lengths, words = self._run(speech_until=0)
        self.assertGreater(len(lengths), 50)
        self.assertLess(max(lengths), 15.0)
        self.assertEqual(words, [])

    def test_music_after_speech_stays_bounded(self):
        lengths, words = self._run(speech_until=20)
        self.assertLess(max(lengths), 15.0)
        self.assertEqual(len(words), len(set(words)))

    def test_steady_speech_loses_and_repeats_nothing(self):
        lengths, words = self._run(speech_until=10_000)
        self.assertLess(max(lengths), 15.0)
        heard = [int(w.strip('.,').lstrip('w')) for w in words]
        self.assertEqual(heard, list(range(heard[0], heard[0] + len(heard))))
        self.assertGreater(len(heard), 50)


if __name__ == '__main__':
    unittest.main(verbosity=2)
