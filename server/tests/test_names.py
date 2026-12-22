import unittest

import numpy as np

from microcaption.asr.names import NameMerger
from microcaption.asr.pipeline import ASRPipeline

KNOWN = {'biome', 'commission', 'David', 'Dale', 'dale', 'Adam', 'coolest', 'crystal', 'valley',
         'Chelsea', 'pan', 'bread', 'or', 'Erin'}
NAMES = ['Byam School', 'Byam', 'Panera Bread', 'Vinal Square', 'Koulas Farm', 'Chelmsford',
         'Bruce Freeman', 'State Police', 'MSBA', 'MSPA', 'Aaron Cunningham',
         'Koulas', 'Daley', 'Adams', 'Davidson', 'Coolidge Street', 'Commissioner of Revenue',
         'Lime Quarry', 'Chris Lavallee', 'Queen Street', 'Robin Holmes', 'David Andrade',
         'Special Education Parent Advisory Committee', 'Dorr and Whittier']


def words(text):
    return [(' ' + w, float(i), i + 1.0) for i, w in enumerate(text.split())]


class TestNameMerger(unittest.TestCase):
    def _merge(self, plain, favoured):
        merged = NameMerger(NAMES, ['Chelmsford'], KNOWN).merge(words(plain), words(favoured))
        times = [t for w in merged for t in w[1:]]
        self.assertEqual(times, sorted(times))
        return ''.join(w[0] for w in merged).strip()

    def test_names_that_sound_alike_are_taken(self):
        for plain, favoured in [
                ('at the Biome School tonight', 'at the Byam School tonight'),
                ('near Pan or Bread, I think', 'near Panera Bread, I think'),
                ('the Vinnel Square plan', 'the Vinal Square plan'),
                ('with Erin Cunningham here', 'with Aaron Cunningham here'),
                ('town of Chelmstrot voted', 'town of Chelmsford voted'),
                ('town of Chelmson voted', 'town of Chelmsford voted'),
                ('about Crystal Valley today', 'about Chris Lavallee today'),
                ('the Lime Corry trail', 'the Lime Quarry trail'),
                ('at Coolis tonight', 'at Koulas tonight'),
                ('at the biome tonight', 'at the Byam tonight'),
                ("the Coolis Farm's stand", "the Koulas Farm's stand")]:
            self.assertEqual(self._merge(plain, favoured), favoured)

    def test_names_that_sound_different_are_refused(self):
        for plain, favoured in [
                ('congratulations to Bruce Byron, and his retirement',
                 'congratulations to Bruce Freeman, his retirement'),
                ('the commission voted', 'the Commissioner of Revenue voted'),
                ('at Coolis tonight', 'at Coolidge Street tonight'),
                ('the coolest thing', 'the Coolidge Street thing'),
                ('thank you Dale for', 'thank you Daley for'),
                ('thank you Adam for', 'thank you Adams for'),
                ("it is David's turn", 'it is Davidson turn'),
                ('so David and I went', 'so David Andrade I went'),
                ('and Robin Holman spoke', 'and Robin Holmes spoke'),
                ('the queens are here', 'the Queen Street here'),
                ('the city of Chelsea did', 'the city of Chelmsford did'),
                ('the State Building Code', 'the State Police Code'),
                ('special education space, as we mentioned, is',
                 'special education Parent Advisory Committee is')]:
            self.assertEqual(self._merge(plain, favoured), plain)

    def test_other_changes_are_ignored(self):
        self.assertEqual(self._merge('if you are going to have the Biome roof on that',
                                     'if you have the Byam roof on'),
                         'if you are going to have the Byam roof on that')

    def test_a_name_already_right_is_kept(self):
        self.assertEqual(self._merge('ask the MSBA today', 'ask the MSPA today'),
                         'ask the MSBA today')

    def test_a_name_is_not_added_from_nothing(self):
        self.assertEqual(self._merge('we thank you', 'we thank Byam you'), 'we thank you')
        self.assertEqual(self._merge('', 'Byam'), '')


class TestPipeline(unittest.TestCase):
    ready = [(0.0, 1.0, ' the'), (1.0, 2.0, ' Coolis')]
    tail = [(2.0, 3.0, ' Farm'), (3.0, 4.0, ' is')]

    def _run(self, ready, tail, hold):
        class Backend:
            merger = NameMerger(NAMES, [], KNOWN)

            def favoured_words(self, samples):
                return words('the Koulas Farm is')
        pipeline = ASRPipeline({}, shared_backend=Backend())
        pipeline._primary = pipeline._shared_backend
        shown, kept = pipeline._with_names(ready, tail, np.zeros(1), 0.0, hold)
        return ''.join(w[2] for w in shown), ''.join(w[2] for w in kept)

    def test_name_is_put_in_when_all_its_words_are_final(self):
        self.assertEqual(self._run(self.ready + self.tail[:1], self.tail[1:], True),
                         (' the Koulas Farm', ''))

    def test_half_a_name_waits_once(self):
        self.assertEqual(self._run(self.ready, self.tail, True), (' the', ' Coolis'))
        self.assertEqual(self._run(self.ready, self.tail, False), (' the Coolis', ''))


if __name__ == '__main__':
    unittest.main()
