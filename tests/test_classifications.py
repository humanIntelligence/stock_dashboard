import unittest
from scripts.classifications import parse_concepts

class ClassificationsTest(unittest.TestCase):
    def test_only_precise_concepts_and_identity_verified(self):
        rows=[dict(SECURITY_CODE='000158',BOARD_NAME='人工智能',IS_PRECISE='1'),
              dict(SECURITY_CODE='000158',BOARD_NAME='河北板块',IS_PRECISE='0'),
              dict(SECURITY_CODE='000158',BOARD_NAME='计算机',IS_PRECISE=None)]
        self.assertEqual(parse_concepts({'ssbk':rows},'SZ000158'),['人工智能'])
        with self.assertRaises(ValueError):parse_concepts({'ssbk':rows},'SZ000001')
        with self.assertRaises(ValueError):parse_concepts({'ssbk':[]},'SZ000158')
