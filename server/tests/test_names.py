import unittest

from microcaption.asr.names import NameMerger

NAMES = ['Byam School', 'Byam', 'Panera Bread', 'Vinal Square', 'Koulas Farm', 'Chelmsford',
         'Bruce Freeman', 'State Police', 'MSBA', 'MSPA', 'Aaron Cunningham',
         'Special Education Parent Advisory Committee', 'Dorr and Whittier']


def words(text):
    return [(' ' + w, float(i), i + 1.0) for i, w in enumerate(text.split())]


class TestNameMerger(unittest.TestCase):
    def _merge(self, plain, favoured):
        merged = NameMerger(NAMES).merge(words(plain), words(favoured))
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
                ('from Dora Whittia today', 'from Dorr and Whittier today'),
                ("the Coolis Farm's stand", "the Koulas Farm's stand")]:
            self.assertEqual(self._merge(plain, favoured), favoured)

    def test_names_that_sound_different_are_refused(self):
        for plain, favoured in [
                ('congratulations to Bruce Byron, and his retirement',
                 'congratulations to Bruce Freeman, his retirement'),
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


if __name__ == '__main__':
    unittest.main()
