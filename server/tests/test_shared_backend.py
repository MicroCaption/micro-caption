import os
import sys
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import numpy as np

from microcaption.asr.pipeline import SharedASRBackend, _limit_gpu_memory


class _FakeBackend:
    """Controllable stand-in for a real ASR backend (no GPU)."""

    def __init__(self, name, out):
        self.name = name
        self._out = out
        self.fail = False
        self.calls = 0
        self.unloaded = False

    def transcribe_words(self, samples):
        self.calls += 1
        if self.fail or self.unloaded:
            raise RuntimeError(f'{self.name} boom')
        return self._out

    def transcribe(self, samples):
        if self.fail:
            raise RuntimeError(f'{self.name} boom')
        return self.name

    def unload(self):
        self.unloaded = True


_AUDIO = np.zeros(16, dtype=np.float32)


class SupervisedBackendTest(unittest.TestCase):
    def _make(self, fresh_parakeet):
        """SharedASRBackend wired to fakes. `pk0` serves first; on recovery the
        loader hands out `fresh_parakeet`."""
        cfg = {'primary': 'parakeet', 'preload_fallback': True,
               'parakeet': {'recovery_interval_sec': 0.05}}
        sb = SharedASRBackend(cfg)
        pk0 = _FakeBackend('parakeet', [(' hi', 0.0, 0.5)])
        wh = _FakeBackend('whisper', [(' wh', 0.0, 0.5)])
        handed = {'first': True}

        def load_pk():
            if handed['first']:
                handed['first'] = False
                return pk0
            return fresh_parakeet

        sb._load_parakeet = load_pk
        sb._load_whisper = lambda: wh
        return sb, pk0, wh

    def test_primary_serves_then_fails_over_and_recovers(self):
        fresh = _FakeBackend('parakeet', [(' back', 0.0, 0.5)])
        sb, pk0, wh = self._make(fresh)
        sb.load()

        # Parakeet primary serves normally.
        self.assertEqual(sb.active_name, 'parakeet')
        self.assertEqual(sb.transcribe_words(_AUDIO), [(' hi', 0.0, 0.5)])

        # Parakeet breaks → the SAME call is retried on Whisper (no caption lost).
        pk0.fail = True
        self.assertEqual(sb.transcribe_words(_AUDIO), [(' wh', 0.0, 0.5)])
        self.assertEqual(sb.active_name, 'whisper')

        # Recovery thread reloads a healthy Parakeet and switches back.
        deadline = time.time() + 3.0
        while time.time() < deadline and sb.active_name != 'parakeet':
            time.sleep(0.05)
        self.assertEqual(sb.active_name, 'parakeet')
        self.assertEqual(sb.transcribe_words(_AUDIO), [(' back', 0.0, 0.5)])
        sb.unload()

    def test_inference_never_raises_when_both_fail(self):
        # Even if Whisper also fails, calls return safe-empty (worker survives).
        fresh = _FakeBackend('parakeet', [])
        sb, pk0, wh = self._make(fresh)
        sb.load()
        pk0.fail = True
        wh.fail = True
        self.assertEqual(sb.transcribe_words(_AUDIO), [])
        self.assertEqual(sb.transcribe(_AUDIO), '')
        sb._running = False  # stop recovery thread
        sb.unload()

    def _wait_for_parakeet(self, sb):
        deadline = time.time() + 3.0
        while time.time() < deadline and sb.active_name != 'parakeet':
            time.sleep(0.02)
        self.assertEqual(sb.active_name, 'parakeet')

    def test_failed_parakeet_is_freed_before_the_reload(self):
        # A small card can't hold the failed copy and its replacement together.
        sb, pk0, wh = self._make(None)
        fresh = _FakeBackend('parakeet', [(' back', 0.0, 0.5)])
        sb.load()
        freed_at_reload = []

        def reload_pk():
            freed_at_reload.append(pk0.unloaded)
            return fresh
        sb._load_parakeet = reload_pk
        pk0.fail = True
        sb.transcribe_words(_AUDIO)
        self._wait_for_parakeet(sb)
        self.assertEqual(freed_at_reload, [True])
        self.assertFalse(fresh.unloaded)
        sb.unload()

    def test_reload_that_fails_its_check_is_freed(self):
        sb, pk0, wh = self._make(None)
        bad = _FakeBackend('parakeet', [])
        bad.fail = True
        good = _FakeBackend('parakeet', [(' back', 0.0, 0.5)])
        sb.load()
        queue = [bad, good]
        sb._load_parakeet = lambda: queue.pop(0)
        pk0.fail = True
        sb.transcribe_words(_AUDIO)
        self._wait_for_parakeet(sb)
        self.assertTrue(bad.unloaded)
        self.assertFalse(good.unloaded)
        sb.unload()

    def test_captions_resume_when_whisper_cannot_load(self):
        # Preload off and no room for Whisper: calls return empty, not raise,
        # and Parakeet still comes back.
        sb, pk0, _ = self._make(_FakeBackend('parakeet', [(' back', 0.0, 0.5)]))
        sb._preload_fallback = False
        sb._recovery_interval = 0.2
        loads = []

        def no_room():
            loads.append(1)
            raise RuntimeError('out of memory')
        sb._load_whisper = no_room
        sb.load()
        pk0.fail = True
        for _ in range(3):
            self.assertEqual(sb.transcribe_words(_AUDIO), [])
        self.assertEqual(len(loads), 1)
        deadline = time.time() + 3.0
        out = []
        while time.time() < deadline and not out:
            time.sleep(0.02)
            out = sb.transcribe_words(_AUDIO)
        self.assertEqual(out, [(' back', 0.0, 0.5)])
        sb.unload()

    def test_supports_words_is_always_true(self):
        fresh = _FakeBackend('parakeet', [])
        sb, _, _ = self._make(fresh)
        sb.load()
        self.assertTrue(sb.supports_words)
        sb.unload()


class GpuMemoryLimitTest(unittest.TestCase):
    def _torch(self, total_gib):
        cuda = mock.Mock()
        cuda.is_available.return_value = True
        cuda.get_device_properties.return_value.total_memory = total_gib * 1024 ** 3

        def device(name):
            _, _, index = name.partition(':')
            return types.SimpleNamespace(index=int(index) if index else None)

        def set_fraction(fraction, dev):
            # Real torch rejects a device without an index.
            if not isinstance(dev, int):
                raise ValueError(f'Expected an index, but got: {dev}')
        cuda.set_per_process_memory_fraction.side_effect = set_fraction
        return types.SimpleNamespace(cuda=cuda, device=device)

    def _limit(self, limit, total=8, device='cuda'):
        torch = self._torch(total)
        with mock.patch.dict(sys.modules, {'torch': torch}):
            _limit_gpu_memory(limit, device)
        return torch.cuda.set_per_process_memory_fraction

    def test_limit_is_a_share_of_the_card(self):
        self._limit(4.0).assert_called_once_with(0.5, 0)

    def test_limit_above_the_card_is_the_whole_card(self):
        self._limit(12.0).assert_called_once_with(1.0, 0)

    def test_limit_follows_the_configured_card(self):
        self._limit(4.0, device='cuda:1').assert_called_once_with(0.5, 1)

    def test_zero_or_cpu_sets_nothing(self):
        self._limit(0).assert_not_called()
        self._limit(4.0, device='cpu').assert_not_called()


if __name__ == '__main__':
    unittest.main()
