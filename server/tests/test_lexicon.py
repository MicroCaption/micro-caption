import json
import os
import tempfile
import unittest
from datetime import date

from microcaption.asr.lexicon import live_from_config
from tools.lexicon.build import _allowed, _plain, verify
from tools.lexicon.hear import candidates, compare
from tools.lexicon.measure import differences


class TestLoading(unittest.TestCase):
    def _load(self, content):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'town.json')
            with open(path, 'w') as f:
                f.write(content)
            return live_from_config({'lexicon': path})

    def test_live_part_only(self):
        live = {'phrases': ['Byam'], 'strength': 0.5}
        self.assertEqual(self._load(json.dumps({'terms': [], 'live': live})), live)

    def test_unset_missing_untested_or_broken_file_never_raises(self):
        self.assertEqual(live_from_config({}), {})
        self.assertEqual(live_from_config({'lexicon': '/no/such/file'}), {})
        for bad in ('{', '[]', '{"terms": []}', '{"live": {"phrases": 3, "strength": 1}}'):
            self.assertEqual(self._load(bad), {})


class TestHearing(unittest.TestCase):
    before = {'Vinal Square': ['We have an update tonight on vinnel square, and then we will move on.',
                               'Thank you. The next item is about Vinal Square.'],
              'Select Board': ['We have an update tonight on select board, and then we will move on.',
                               'Thank you. The next item is about the select board.']}

    def test_repairs_and_breaks(self):
        after = {'Vinal Square': [self.before['Vinal Square'][0].replace('vinnel', 'Vinal'),
                                  self.before['Vinal Square'][1]],
                 'Select Board': ['We have an update tonight on Select Board of Transp',
                                  'Thank you. The next item is about Select Bored.']}
        self.assertEqual(compare(self.before, after),
                         {'fixed': 1, 'name_lost': 1, 'sentence_cut': 1, 'gain': -9})

    def test_word_list_has_only_the_unusual_missed_words(self):
        lists = candidates(self.before, {'square', 'select', 'board'})
        self.assertEqual(lists['missed'], ['Vinal Square'])
        self.assertEqual(lists['words'], ['Vinal'])


class TestVerify(unittest.TestCase):
    docs = {'u1': 'Meeting at the BYAM School, 25 Maple Rd.', 'u2': 'Byam School roof.'}

    def _names(self, terms, docs=None, streets=()):
        return [(k['term'], k['documents']) for k in verify(
            [{'term': t, 'kind': k} for t, k in terms], docs or self.docs, set(streets))]

    def test_invented_names_are_dropped(self):
        self.assertEqual(self._names([('Byam School', 'school'), ('Biome School', 'school')]),
                         [('Byam School', 2)])

    def test_part_of_a_word_is_not_a_match(self):
        self.assertEqual(self._names([('Bya', 'place')]), [])

    def test_street_spellings_merge_and_must_be_on_the_map(self):
        terms = [('Maple Rd', 'street'), ('Maple Road', 'street')]
        self.assertEqual(self._names(terms, streets=['maple road']), [('Maple Road', 1)])
        self.assertEqual(self._names(terms), [])

    def test_a_business_needs_two_documents(self):
        docs = {'u1': 'Panera Bread and Joe Plumbing', 'u2': 'Panera Bread'}
        terms = [('Panera Bread', 'business'), ('Joe Plumbing', 'business')]
        self.assertEqual(self._names(terms, docs), [('Panera Bread', 2)])

    def test_payroll_and_former_people_are_dropped(self):
        year = date.today().year
        docs = {'pay': f'Report {year}\nPat Doe  Clerk  $51,200.00',
                'old': 'Members in 2009\nLee Roe, Chair',
                'now': f'Members in {year}\nSam Poe, Chair'}
        people = [(n, 'official') for n in ('Pat Doe', 'Lee Roe', 'Sam Poe')]
        self.assertEqual(self._names(people, docs), [('Sam Poe', 1)])

    def test_forms_use_only_characters_the_model_can_write(self):
        self.assertEqual(_plain('Weston & Sampson’s Café'), "Weston and Sampson's Cafe")

    def test_middle_initial_is_the_same_person(self):
        docs = {'u1': 'Sam Q. Poe', 'u2': 'Sam Poe'}
        self.assertEqual(self._names([('Sam Q. Poe', 'official'), ('Sam Poe', 'official')], docs),
                         [('Sam Q. Poe', 2)])

    def test_spoken_forms(self):
        known, ordinary = {'byam', 'school', 'hope', 'street'}, {'hope', 'school', 'street'}
        self.assertTrue(_allowed('Byam', known, ordinary))
        self.assertTrue(_allowed('Hope Street', known, ordinary))
        self.assertFalse(_allowed('Hope', known, ordinary))
        self.assertFalse(_allowed('Byam Academy', known, ordinary))


class TestDifferences(unittest.TestCase):
    def test_wording_only(self):
        before = [[0.0, 1.0, 'The Biome School roof.'], [5.0, 6.0, 'Thank you.']]
        after = [[0.0, 1.0, 'The Byam School roof'], [5.0, 6.0, 'thank you.']]
        diffs = differences(before, after)
        self.assertEqual([(d['before'], d['after']) for d in diffs], [('Biome', 'Byam')])


if __name__ == '__main__':
    unittest.main()
