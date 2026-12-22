import numpy as np


class ParakeetBackend:
    """
    NVIDIA NeMo Parakeet-TDT ASR backend — the primary engine.

    Runs in-process via NeMo (torch). See CLAUDE.md "ASR Environment" for the
    install requirements (torch cu128 + vendored cuDNN 9.19). Whisper is the
    hot-standby fallback when this backend raises (handled by SharedASRBackend).

    Default model is ``nvidia/parakeet-tdt-0.6b-v2`` (public). The older
    ``parakeet-tdt_ctc-0.6b`` is gated on Hugging Face (401 without a token).
    """

    name = 'parakeet'
    # Exposes word-level timestamps, which the streaming LocalAgreement loop in
    # ASRPipeline relies on. Must match WhisperBackend so the pipeline can fail
    # over between the two without changing inference mode.
    supports_words = True

    def __init__(self, config: dict) -> None:
        self._model_name: str = config.get('model', 'nvidia/parakeet-tdt-0.6b-v2')
        self._device: str = config.get('device', 'cuda')
        # Fallback seconds-per-frame if NeMo doesn't return 'start'/'end' in
        # seconds (older versions only give integer offsets). 0.08 s = 10 ms
        # window stride × 8× subsampling for the 0.6b conformer encoder.
        self._time_stride: float = config.get('time_stride', 0.08)
        # Local names to favour while decoding (see lexicon.py).
        self._phrases: list[str] = list(config.get('phrases') or [])
        self._common: list[str] = list(config.get('common') or [])
        # NeMo's faster GPU decoding loop. Off = the plain loop, a little slower.
        self._cuda_graphs: bool = bool(config.get('cuda_graphs', True))
        self._strength: float = float(config.get('strength', 0.0))
        self._plain = self._favoured = self.merger = None   # set by boost()
        self._model = None

    def load(self) -> None:
        import logging
        # NeMo is extremely chatty at INFO; quiet it so it doesn't drown the logs.
        logging.getLogger('nemo_logger').setLevel(logging.ERROR)
        import nemo.collections.asr as nemo_asr  # type: ignore
        # Load through system memory: loading straight to the GPU briefly holds
        # two copies there, which can starve whatever else is using it.
        import torch
        self._model = nemo_asr.models.ASRModel.from_pretrained(
            model_name=self._model_name, map_location=torch.device('cpu'))
        self._model = self._model.to(self._device)
        self._model.eval()
        if not self._cuda_graphs:
            from omegaconf import open_dict  # type: ignore
            decoding = self._model.cfg.decoding
            with open_dict(decoding):
                decoding.greedy.use_cuda_graph_decoder = False
                decoding.compute_timestamps = True
            self._model.change_decoding_strategy(decoding, verbose=False)
        if self._phrases and self._strength > 0:
            try:
                self.boost(self._phrases, self._strength, self._common)
            except Exception as exc:
                # Captions without local names beat no captions.
                print(f'[Parakeet] ⚠ cannot listen for local names ({exc!r})')
        print(f'[Parakeet] Loaded {self._model_name} on {self._device}')

    def boost(self, phrases: list[str], strength: float, common: list[str]) -> None:
        """
        Listen for these names: favoured_words() then decodes with them favoured
        (NeMo GPU phrase boosting), and `merger` tells which names to take from
        it. transcribe_words() is not affected.

        Both decoders are built once here. Turning timestamps on in the same
        call matters: otherwise the first transcribe_words() would rebuild them.
        """
        import copy
        from omegaconf import open_dict  # type: ignore
        from .names import NameMerger, dictionary
        if self._plain is None:
            decoding = copy.deepcopy(self._model.cfg.decoding)
            with open_dict(decoding):
                decoding.compute_timestamps = True
            self._model.change_decoding_strategy(decoding, verbose=False)
            self._plain = self._model.decoding
        decoding = copy.deepcopy(self._model.cfg.decoding)
        with open_dict(decoding):
            decoding.strategy = 'greedy_batch'
            decoding.greedy.boosting_tree = {
                'key_phrases_list': phrases,
                'context_score': 1.0,
                'depth_scaling': 2.0,
            }
            decoding.greedy.boosting_tree_alpha = strength
        try:
            self._model.change_decoding_strategy(decoding, verbose=False)
            merger = NameMerger(phrases, common, dictionary())
            self._favoured, self.merger = self._model.decoding, merger
        finally:
            self._model.decoding = self._plain
        print(f'[Parakeet] Listening for {len(phrases)} names at strength {strength}')

    def transcribe(self, samples: np.ndarray) -> str:
        if self._model is None:
            raise RuntimeError('ParakeetBackend.load() has not been called')
        results = self._model.transcribe([samples], verbose=False)
        if not results:
            return ''
        r = results[0]
        text = r.text if hasattr(r, 'text') else str(r)
        return (text or '').strip()

    def transcribe_words(self, samples: np.ndarray) -> list[tuple[str, float, float]]:
        """
        Transcribe with word-level timestamps for the streaming pipeline.

        Returns a list of (word, start, end) tuples in order. Each word is
        prefixed with a leading space so callers can join the fragments
        directly (matching WhisperBackend's contract). Timestamps are in
        seconds relative to the start of ``samples``.
        """
        if self._model is None:
            raise RuntimeError('ParakeetBackend.load() has not been called')
        return self._decode(samples)

    def favoured_words(self, samples: np.ndarray) -> list[tuple[str, float, float]]:
        """Like transcribe_words(), with the names favoured; [] without names."""
        if self.merger is None:
            return []
        self._model.decoding = self._favoured
        try:
            return self._decode(samples)
        finally:
            self._model.decoding = self._plain

    def _decode(self, samples: np.ndarray) -> list[tuple[str, float, float]]:
        results = self._model.transcribe([samples], timestamps=True, verbose=False)
        if not results:
            return []
        hyp = results[0]
        ts = getattr(hyp, 'timestamp', None) or {}
        entries = ts.get('word') or []
        words: list[tuple[str, float, float]] = []
        for e in entries:
            # NeMo returns dicts; prefer seconds, fall back to offset × stride.
            word = (e.get('word') or '').strip()
            if not word:
                continue
            start = e.get('start')
            end = e.get('end')
            if start is None:
                start = float(e.get('start_offset', 0)) * self._time_stride
            if end is None:
                end = float(e.get('end_offset', 0)) * self._time_stride
            words.append((' ' + word, float(start), float(end)))
        return words

    def unload(self) -> None:
        if self._model is not None:
            self._plain = self._favoured = self.merger = None
            del self._model
            self._model = None
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:
                pass
