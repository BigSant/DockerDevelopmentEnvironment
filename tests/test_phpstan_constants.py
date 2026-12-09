"""php-phpstan's prestashop-constants.php: a shop's run-time constants become dynamic constants with a placeholder."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'docker/docker/php-phpstan/prestashop-constants.php'


@unittest.skipUnless(shutil.which('php'), 'php is not installed')
class PrestashopConstants(unittest.TestCase):
    def test_literals_keep_their_value_and_run_time_ones_get_a_placeholder(self):
        with tempfile.TemporaryDirectory() as shop, tempfile.TemporaryDirectory() as out:
            (Path(shop) / 'config').mkdir()
            (Path(shop) / 'config/bootstrap.php').write_text(
                "<?php define('_DB_PREFIX_', $config['parameters']['database_prefix']);\n"
                "define('PS_ROUND_UP', 0);\ndefine('_PS_PRICE_COMPUTE_PRECISION_', $x);\ndefine('_PS_CACHE_ENABLED_', $y);\n")
            done = subprocess.run(['php', str(SCRIPT), shop, out], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            constants = (Path(out) / 'constants.php').read_text()
            self.assertIn("define('_DB_PREFIX_', '')", constants)
            self.assertIn("define('PS_ROUND_UP', 0)", constants)
            self.assertIn("define('_PS_PRICE_COMPUTE_PRECISION_', 6)", constants)
            self.assertIn("define('_PS_CACHE_ENABLED_', false)", constants)
            neon = (Path(out) / 'constants.neon').read_text()
            self.assertIn(f'- {out}/constants.php', neon)
            self.assertIn('- _DB_PREFIX_', neon)
            lint = subprocess.run(['php', '-l', str(Path(out) / 'constants.php')], capture_output=True, text=True)
            self.assertEqual(lint.returncode, 0, lint.stdout)


if __name__ == '__main__':
    unittest.main()
