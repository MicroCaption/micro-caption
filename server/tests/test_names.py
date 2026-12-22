import json
import os
import tempfile
import unittest

from microcaption.asr.names import NameFixer, fixer_from_config
from microcaption.asr.pipeline import ASRPipeline

KNOWN = set('''about abutter and are at biome bread building city code coolest crystal
dale farm for have here how if in is it lime main middle now or pan queens red
right road roof school second so square state street that the thing thorne to today tonight
town turn valley vinyl voted was we well were with you your Adam Carl Chelsea Christina Dale
David Dennis Erin Evelyn Jack Lime Max Susan'''.split())
RARE = ['Byam School', 'Byam', 'Panera Bread', 'Vinal Square', 'Koulas Farm', 'State Police',
        'Aaron Cunningham', 'Evelyn Thoren', 'Dennis Ready', 'Lime Quarry', 'Daley', 'Adams',
        'Coolidge Street', 'Commissioner of Revenue', 'David Andrade', 'Davidson', 'Curley',
        'Right-To-Know', 'Dennis Kane', 'MSPCA', 'Abbott', 'Mann Road', 'Tewksbury',
        'Chris Garrahan', 'Billerica', 'Dennison Road', 'Jackson']
COMMON = {'Chelmsford': 0.9, 'MSBA': 0.2, 'Kurland': 0.2, 'DPW': 0.3}


def words(text):
    return [(float(i), i + 1.0, ' ' + w) for i, w in enumerate(text.split())]


class TestNameFixer(unittest.TestCase):
    def _fix(self, text, agenda=()):
        fixer = NameFixer({**dict.fromkeys(RARE, 0.01), **COMMON}, list(agenda), KNOWN)
        fixed = fixer.fix(words(text))
        times = [t for w in fixed for t in w[:2]]
        self.assertEqual(times, sorted(times))
        return ''.join(w[2] for w in fixed).strip()

    def test_misheard_names_are_corrected(self):
        for heard, right in [
                ('at the Biome School tonight.', 'at the Byam School tonight.'),
                ('at Pan or Bread, tonight', 'at Panera Bread, tonight'),
                ('in Vinyl Square now', 'in Vinal Square now'),
                ('with Erin Cunningham here', 'with Aaron Cunningham here'),
                ('is Evelyn Thorne here', 'is Evelyn Thoren here'),
                ('is Dennis Reddy here', 'is Dennis Ready here'),
                ('the Lime Corry road', 'the Lime Quarry road'),
                ('is Chris Garahan here', 'is Chris Garrahan here'),
                ('in Tuxbury now', 'in Tewksbury now'),
                ('in Bill Rica now', 'in Billerica now'),
                ("town of Chelmstrot's school", "town of Chelmsford's school"),
                ('town of Chelmson voted', 'town of Chelmsford voted'),
                ('is Curlin here?', 'is Kurland here?'),
                ('the MSPA voted', 'the MSBA voted'),
                ('the DBW building', 'the DPW building')]:
            self.assertEqual(self._fix(heard), right)

    def test_ordinary_words_and_other_names_stay(self):
        for text in ['David and I were here', 'Right, and now it is', 'Right. You know that',
                     'so Dennis and I', 'Dennis. Can I have a second', 'an abutter is here',
                     'thank you Dale, we have', 'and Adam is here', "it is David's turn",
                     'if the commission votes', 'the coolest thing', 'Jack, when is it',
                     'the State Building Code', 'the main road is', 'city of Chelsea voted',
                     'the MSBA and the MSPCA', 'Main road is here']:
            self.assertEqual(self._fix(text), text)

    def test_agenda_names_need_less_proof(self):
        self.assertEqual(self._fix('at Coolis tonight'), 'at Coolis tonight')
        self.assertEqual(self._fix('at Coolis tonight', ['Koulas Farm', 'Koulas']),
                         'at Koulas tonight')
        self.assertEqual(self._fix('is Matthew Hammer here', ['Matthew Hamor']),
                         'is Matthew Hamor here')


class TestPipeline(unittest.TestCase):
    def setUp(self):
        self.pipeline = ASRPipeline({}, shared_backend=object())
        self.pipeline._names = NameFixer({'Koulas Farm': 0.01}, [], KNOWN)

    def _show(self, ready, tail, hold):
        spoken = words(ready + ' ' + tail)
        count = len(ready.split())
        shown, kept = self.pipeline._with_names(spoken[:count], spoken[count:], hold)
        return ''.join(w[2] for w in shown), ''.join(w[2] for w in kept)

    def test_name_is_corrected_when_all_its_words_are_final(self):
        self.assertEqual(self._show('the Coolis Farm', 'is', True), (' the Koulas Farm', ''))

    def test_half_a_name_waits_once(self):
        self.assertEqual(self._show('the Coolis', 'Farm is', True), (' the', ' Coolis'))
        self.assertEqual(self._show('the Coolis', 'Farm is', False), (' the Coolis', ''))

    def test_a_failure_never_stops_the_captions(self):
        self.pipeline._names = 'broken'
        self.assertEqual(self._show('the Coolis Farm', 'is', True), (' the Coolis Farm', ''))
        self.assertIsNone(self.pipeline._names)


class TestLoading(unittest.TestCase):
    def test_unset_missing_or_broken_file_never_raises(self):
        self.assertIsNone(fixer_from_config({}))
        self.assertIsNone(fixer_from_config({'lexicon': '/no/such/file'}))
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'town.json')
            for bad in ('{', '[]', '{"terms": []}', json.dumps({'terms': [{}], 'documents': []})):
                with open(path, 'w') as f:
                    f.write(bad)
                self.assertIsNone(fixer_from_config({'lexicon': path}))


if __name__ == '__main__':
    unittest.main()
