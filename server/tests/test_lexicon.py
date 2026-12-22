import unittest
from datetime import date

from tools.lexicon.build import _allowed, _plain, verify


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


class TestMenus(unittest.TestCase):
    def test_a_name_in_every_menu_does_not_count_as_common(self):
        docs = {f'https://town.gov/{i}': 'Oak School\nPage %d' % i for i in range(12)}
        docs['https://town.gov/news'] = 'Oak School\nThe Oak School roof'
        kept = verify([{'term': 'Oak School', 'kind': 'school'}], docs, set())
        self.assertEqual(kept[0]['documents'], 1)


if __name__ == '__main__':
    unittest.main()
