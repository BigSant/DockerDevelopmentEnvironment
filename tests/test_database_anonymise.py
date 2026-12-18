import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'docker'))

from database_anonymise import MODES, update_sql  # noqa: E402
from database_dataset import anonymised  # noqa: E402


class Project:
    def __init__(self, value):
        self.settings = {'TEST_ANONYMIZE': value}


class AnonymiseTest(unittest.TestCase):
    columns = [('id_customer', 'int', False, False), ('email', 'varchar', False, False),
               ('firstname', 'varchar', False, False), ('passwd', 'varchar', False, False),
               ('phone_area', 'varchar', True, False), ('ip_registration_newsletter', 'varchar', True, False)]

    def test_modes_default_off(self):
        from database_anonymise import mode
        self.assertEqual(MODES, ('off', 'contacts', 'full'))
        self.assertEqual(mode(Project('')), 'off')
        self.assertEqual(mode(Project('CONTACTS')), 'contacts')
        with self.assertRaises(ValueError):
            mode(Project('some'))

    def test_contacts_keeps_names_full_rewrites_them(self):
        contacts = update_sql('ps_customer', self.columns, ['id_customer'], 'faker', 'contacts', None)
        full = update_sql('ps_customer', self.columns, ['id_customer'], 'faker', 'full', None)
        self.assertIn("CONCAT('customer', `id_customer`, '@example.test')", contacts)
        self.assertNotIn('`firstname` =', contacts)
        self.assertIn('`firstname` =', full)

    def test_a_replacement_is_clipped_to_its_column(self):
        sql = update_sql('ps_courier_order_phone', [('id', 'int', False, False), ('phone_area', 'varchar', True, False)],
                         ['id'], 'faker', 'full', None, {('ps_courier_order_phone', 'phone_area'): 4})
        self.assertIn('LEFT(', sql)
        self.assertIn(', 4)', sql)

    def test_an_ip_address_column_stays_an_ip(self):
        self.assertIn('127.0.0.1', anonymised('ps_customer_message', 'ip_address', 'varchar', True, '`id`', None))

    def test_an_unclassified_table_is_faker_or_empty_as_suggested(self):
        from database_anonymise import table_rule
        entries = [('ps_brand_line', 'config', 'full', 'import')]
        self.assertEqual(table_rule(entries, 'ps_brand_line', {'email'}), 'full')
        self.assertEqual(table_rule(entries, 'ps_faq_question', {'id', 'question'}), 'faker')
        self.assertEqual(table_rule(entries, 'ps_parcel_history_log', {'id_order'}), 'empty')

    def test_configuration_secrets_are_cleared(self):
        sql = update_sql('ps_configuration', [('id_configuration', 'int', False, False), ('name', 'varchar', False, False),
                                               ('value', 'text', True, False)], ['id_configuration'], 'full', 'off', None)
        self.assertIn('REGEXP', sql)


if __name__ == '__main__':
    unittest.main()
