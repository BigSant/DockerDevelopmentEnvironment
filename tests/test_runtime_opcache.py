"""PHP applies setup's OPcache size from runtime/php-policy/90-cache.ini (CI: every php-config image, 5.6 to 8.5).

PHP_TEST_IMAGE=php:5.6-cli python3 -m unittest tests.test_runtime_opcache -v
"""
import json
import os
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / 'docker/runtime/php-policy'
KEYS = ('TZ', 'PHP_OPCACHE', 'PHP_APCU', 'PHP_OPCACHE_VALIDATE_TIMESTAMPS', 'PHP_OPCACHE_REVALIDATE_FREQ',
        'PHP_OPCACHE_MEMORY_MB', 'PHP_OPCACHE_INTERNED_STRINGS_MB', 'PHP_INI_SCAN_DIR')
REPORT = '''
$status = function_exists('opcache_get_status') ? opcache_get_status(false) : false;
$keys = array('opcache.memory_consumption', 'opcache.interned_strings_buffer', 'opcache.max_accelerated_files',
              'opcache.max_wasted_percentage');
$ini = array();
foreach ($keys as $key) { $ini[$key] = ini_get($key); }
echo json_encode(array('ini' => $ini, 'enabled' => is_array($status) && $status['opcache_enabled'],
    'max_cached_keys' => is_array($status) ? $status['opcache_statistics']['max_cached_keys'] : null,
    'interned_buffer' => is_array($status) && isset($status['interned_strings_usage'])
        ? $status['interned_strings_usage']['buffer_size'] : null,
    'memory' => is_array($status) ? array_sum(array_intersect_key($status['memory_usage'],
        array('used_memory' => 1, 'free_memory' => 1, 'wasted_memory' => 1))) : null));
'''


class OpcachePolicyTest(unittest.TestCase):
    def php(self, memory, interned):
        env = {key: value for key, value in os.environ.items() if key not in KEYS}
        env.update(TZ='UTC', PHP_OPCACHE='on', PHP_APCU='off', PHP_OPCACHE_VALIDATE_TIMESTAMPS='on',
                   PHP_OPCACHE_REVALIDATE_FREQ='0', PHP_OPCACHE_MEMORY_MB=str(memory),
                   PHP_OPCACHE_INTERNED_STRINGS_MB=str(interned), PHP_INI_SCAN_DIR=f':{POLICY}')
        command = ['php']
        if env.get('PHP_TEST_IMAGE'):
            command = ['docker', 'run', '--rm', '--network', 'none', '-v', f'{POLICY}:{POLICY}:ro']
            for key in KEYS:
                command += ['-e', key]
            command += [env['PHP_TEST_IMAGE'], 'php']
        # Official images before 8.x build OPcache without loading it (setup's images install it).
        loaded = subprocess.run(command + ['-r', 'echo extension_loaded("Zend OPcache") ? 1 : 0;'], env=env,
                                capture_output=True, text=True, check=True).stdout.strip()
        extension = [] if loaded.endswith('1') else ['-d', 'zend_extension=opcache.so']
        result = subprocess.run(command + extension + ['-d', 'opcache.enable_cli=1', '-r', REPORT], env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.strip(), '')
        return json.loads(result.stdout)

    def assertInterned(self, report, megabytes):
        # PHP 7.3 to 8.0 report the buffer without its hash table (a quarter of it).
        self.assertGreaterEqual(report['interned_buffer'], megabytes * 1024 ** 2 * 3 // 4 - 1024)
        self.assertLessEqual(report['interned_buffer'], megabytes * 1024 ** 2)

    def test_the_policy_sizes_opcache(self):
        report = self.php(512, 64)
        self.assertEqual(report['ini'], {'opcache.memory_consumption': '512', 'opcache.interned_strings_buffer': '64',
                                         'opcache.max_accelerated_files': '100000', 'opcache.max_wasted_percentage': '10'})
        self.assertTrue(report['enabled'])
        # PHP rounds max_accelerated_files up to its next prime.
        self.assertEqual(report['max_cached_keys'], 130987)
        self.assertEqual(report['memory'], 512 * 1024 ** 2)
        self.assertInterned(report, 64)

    def test_the_smallest_size_starts(self):
        report = self.php(64, 8)
        self.assertTrue(report['enabled'])
        self.assertEqual(report['memory'], 64 * 1024 ** 2)
        self.assertInterned(report, 8)


if __name__ == '__main__':
    unittest.main()
