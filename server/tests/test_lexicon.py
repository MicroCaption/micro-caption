import json
import os
import tempfile
import unittest

from microcaption.asr.lexicon import phrases_from_config
from tools.lexicon.build import _allowed, verify
from tools.lexicon.measure import differences


class TestLoading(unittest.TestCase):
    def _load(self, content):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'town.json')
            with open(path, 'w') as f:
                f.write(content)
            return phrases_from_config({'lexicon': path})

    def test_only_boosted_forms_once_each(self):
        say = [{'text': 'Byam School', 'boost': True}, {'text': 'North Road', 'boost': False}]
        self.assertEqual(self._load(json.dumps({'terms': [{'say': say}, {'say': say}]})),
                         ['Byam School'])

    def test_unset_missing_or_broken_file_never_raises(self):
        self.assertEqual(phrases_from_config({}), [])
        self.assertEqual(phrases_from_config({'lexicon': '/no/such/file'}), [])
        for bad in ('{', '[]', '{"terms": [{"say": ["x"]}]}'):
            self.assertEqual(self._load(bad), [])


class TestVerify(unittest.TestCase):
    docs = {'u1': 'Meeting at the BYAM School, 25 Maple Road.', 'u2': 'Byam School roof.'}

    def test_invented_names_are_dropped(self):
        terms = [{'term': 'Byam School', 'kind': 'school'},
                 {'term': 'Biome School', 'kind': 'school'}]
        kept = verify(terms, self.docs)
        self.assertEqual([(k['term'], k['documents']) for k in kept], [('Byam School', 2)])

    def test_part_of_a_word_is_not_a_match(self):
        self.assertEqual(verify([{'term': 'Bya', 'kind': 'place'}], self.docs), [])

    def test_spoken_form_needs_known_words(self):
        self.assertTrue(_allowed('Byam', {'byam', 'school'}))
        self.assertFalse(_allowed('Byam Academy', {'byam', 'school'}))


class TestDifferences(unittest.TestCase):
    def test_wording_only(self):
        before = [[0.0, 1.0, 'The Biome School roof.'], [5.0, 6.0, 'Thank you.']]
        after = [[0.0, 1.0, 'The Byam School roof'], [5.0, 6.0, 'thank you.']]
        diffs = differences(before, after)
        self.assertEqual([(d['before'], d['after']) for d in diffs], [('Biome', 'Byam')])


if __name__ == '__main__':
    unittest.main()
