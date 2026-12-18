"""PRODUCT_IMAGE_FALLBACK: the PrestaShop profile's Apache answers a missing product image with the shop's own
"no picture" image of that type, without PrestaShop's index.php; an existing image is served as it is."""
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
APACHE = os.environ.get('SETUP_APACHE_PRESTASHOP_TEST_IMAGE')  # built with --build-arg PROFILE=prestashop
CLIENT = os.environ.get('SETUP_NGINX_TEST_IMAGE')  # any image with curl

# The product image rules of a PrestaShop .htaccess (one and two digit ids) and its last rule, which sends every
# request for a missing file to index.php (no php-fpm runs here, so index.php would answer 500).
HTACCESS = '''RewriteEngine on
RewriteRule ^(([\\d])(?:\\-[\\w-]*)?)/.+(\\.(?:jpe?g|webp|png|avif))$ img/p/$2/$1$3 [L]
RewriteRule ^(([\\d])([\\d])(?:\\-[\\w-]*)?)/.+(\\.(?:jpe?g|webp|png|avif))$ img/p/$2/$3/$1$4 [L]
RewriteCond %{REQUEST_FILENAME} -s [OR]
RewriteCond %{REQUEST_FILENAME} -l [OR]
RewriteCond %{REQUEST_FILENAME} -d
RewriteRule ^.*$ - [NC,L]
RewriteRule ^.*$ index.php [NC,L]
'''
FILES = {
    '.htaccess': HTACCESS,
    'index.php': '<?php\n',
    'img/p/en-default-home_default.jpg': 'no picture home\n',
    'img/p/en.jpg': 'no picture original\n',
    'img/p/1/2/12-home_default.jpg': 'real 12 home\n',
    'img/p/5/index.php': '<?php\n',
    # PrestaShop's img/.htaccess: nothing but image files is served from img/.
    'img/.htaccess': '''<IfModule mod_authz_core.c>
    Require all denied
    <Files ~ "(?i)^.*\\.(jpg|jpeg|gif|png|bmp|tiff|svg|pdf|mov|mpeg|mp4|avi|mpg|wma|flv|webm|ico|webp|avif)$">
        Require all granted
    </Files>
</IfModule>
''',
}


@unittest.skipUnless(APACHE and CLIENT, 'Set SETUP_APACHE_PRESTASHOP_TEST_IMAGE and SETUP_NGINX_TEST_IMAGE (curl client)')
class ProductImageFallbackIntegrationTest(unittest.TestCase):
    def start(self, fallback, files=FILES, media_set_exclude=''):
        scratch = ROOT / '.test-work'
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        docroot = Path(temporary.name) / 'html'
        for relative, content in files.items():
            (docroot / relative).parent.mkdir(parents=True, exist_ok=True)
            (docroot / relative).write_text(content)
        for path in Path(temporary.name).rglob('*'):
            os.chmod(path, 0o755 if path.is_dir() else 0o644)
        os.chmod(temporary.name, 0o755)
        name = 'setup-apache-' + uuid.uuid4().hex[:8]
        subprocess.run(['docker', 'run', '-d', '--rm', '--name', name, '-v', f'{docroot}:/var/www/html:ro',
                        '-e', 'TZ=UTC', '-e', 'SETUP_ENV=local', '-e', 'PROJECT_NAME=demo', '-e', 'DOMAIN=demo.local',
                        '-e', f'PRODUCT_IMAGE_FALLBACK={fallback}', '-e', f'MEDIA_SET_EXCLUDE={media_set_exclude}', APACHE,
                        '/usr/local/bin/init.sh', 'demo.local', '/', 'local'], check=True, capture_output=True)
        self.addCleanup(subprocess.run, ['docker', 'rm', '-f', name], capture_output=True)
        return name

    def get(self, name, path):
        """(status, body) of a request to the container."""
        for _ in range(30):
            result = subprocess.run(['docker', 'run', '--rm', '--network', f'container:{name}', '--entrypoint', 'sh',
                                     CLIENT, '-c', f'curl -s -o /tmp/body -w "%{{http_code}}" "http://127.0.0.1{path}"; '
                                     'echo; cat /tmp/body'], capture_output=True, text=True)
            status, _, body = result.stdout.partition('\n')
            if status not in ('', '000'):
                return status, body
            time.sleep(.5)
        self.fail(subprocess.run(['docker', 'logs', name], capture_output=True, text=True).stderr)

    def test_on_answers_a_missing_image_with_the_no_picture_image_of_its_type(self):
        name = self.start('on')
        self.assertEqual(self.get(name, '/12-home_default/a-product.jpg'), ('200', 'real 12 home\n'))
        self.assertEqual(self.get(name, '/34-home_default/a-product.jpg'), ('200', 'no picture home\n'))
        self.assertEqual(self.get(name, '/34-home_default/a-product.webp'), ('200', 'no picture home\n'))
        self.assertEqual(self.get(name, '/img/p/3/4/34.jpg'), ('200', 'no picture original\n'))
        self.assertEqual(self.get(name, '/34-large_default/a-product.jpg')[0], '404')
        # img/p/5 exists, img/p/5/6 does not: the request maps to img/p/5 with path info, which the shop's
        # img/.htaccess alone would deny (403) before the rewrite.
        self.assertEqual(self.get(name, '/56-home_default/a-product.jpg'), ('200', 'no picture home\n'))
        self.assertEqual(self.get(name, '/img/p/5/notes.txt')[0], '403')

    def test_on_uses_the_language_that_has_no_picture_images_when_en_has_none(self):
        # A shop without English (BEINITAS: lt, lv, ru) has only its own languages' "no picture" images.
        files = {k: v for k, v in FILES.items() if not k.startswith('img/p/en')}
        files.update({'img/p/lt-default-home_default.jpg': 'lt home\n', 'img/p/lt-default-large_default.jpg': 'lt large\n',
                      'img/p/lt.jpg': 'lt original\n', 'img/p/ru-default-home_default.jpg': 'ru home\n'})
        name = self.start('on', files)
        self.assertEqual(self.get(name, '/34-home_default/a-product.jpg'), ('200', 'lt home\n'))
        self.assertEqual(self.get(name, '/34-large_default/a-product.jpg'), ('200', 'lt large\n'))
        self.assertEqual(self.get(name, '/img/p/3/4/34.jpg'), ('200', 'lt original\n'))
        self.assertEqual(self.get(name, '/12-home_default/a-product.jpg'), ('200', 'real 12 home\n'))

    def test_on_answers_a_missing_image_in_a_folder_the_media_set_leaves_out(self):
        files = {**FILES, 'img/cms/kept.jpg': 'real cms\n', 'img/c/3.jpg': 'real category\n'}
        exclude = 'invoices/ img/cms/ img/prlookbook/ modules/*/images/ img/*.png trans.php'
        name = self.start('on', files, exclude)
        self.assertEqual(self.get(name, '/img/cms/kept.jpg'), ('200', 'real cms\n'))
        self.assertEqual(self.get(name, '/img/cms/Blog/gone.webp'), ('200', 'no picture original\n'))
        # The folder itself is not in the copy.
        self.assertEqual(self.get(name, '/img/prlookbook/0c84.jpg'), ('200', 'no picture original\n'))
        self.assertEqual(self.get(name, '/modules/primageslider/images/slider-1-2.png'), ('200', 'no picture original\n'))
        # Not a folder the media set leaves out, or not an image: the shop's own rules as before.
        self.assertEqual(self.get(name, '/img/c/3.jpg'), ('200', 'real category\n'))
        self.assertNotEqual(self.get(name, '/img/c/4.jpg')[1], 'no picture original\n')
        self.assertNotEqual(self.get(name, '/img/cms/notes.txt')[1], 'no picture original\n')

    def test_on_answers_404_in_a_left_out_folder_when_the_shop_has_no_original_no_picture_image(self):
        files = {k: v for k, v in FILES.items() if k != 'img/p/en.jpg'}
        name = self.start('on', files, 'img/cms/')
        self.assertEqual(self.get(name, '/img/cms/gone.jpg')[0], '404')

    def test_off_leaves_a_missing_image_to_the_shop(self):
        name = self.start('off', media_set_exclude='img/cms/')
        self.assertNotEqual(self.get(name, '/img/cms/gone.jpg')[1], 'no picture original\n')
        self.assertEqual(self.get(name, '/12-home_default/a-product.jpg'), ('200', 'real 12 home\n'))
        # Left to the shop's own rules: its img/.htaccess denies the folder a missing image maps to (403), as on a
        # server without the fallback; an existing image is served.
        self.assertEqual(self.get(name, '/34-home_default/a-product.jpg')[0], '403')

    def test_an_unknown_value_stops_apache(self):
        result = subprocess.run(['docker', 'run', '--rm', '-e', 'PRODUCT_IMAGE_FALLBACK=yes', APACHE,
                                 '/usr/local/bin/init.sh', 'demo.local', '/', 'local'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('PRODUCT_IMAGE_FALLBACK must be on or off', result.stderr)


if __name__ == '__main__':
    unittest.main()
