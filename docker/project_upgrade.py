"""Checks before a PHP or PrestaShop upgrade: make php-lint [php=x.y] and make phpstan ps=<version>.

make php-lint runs two containers one after the other (docker/docker/php-lint): php-lint-compat walks
config/php-lint/scope.txt into .generated/php-lint/targets.txt, php-lint runs php -l over it with the PHP the code
must run on, and php-lint-compat runs PHPCompatibility for the same version and writes one report against the
baseline (config/php-lint/baseline.json). Both read the shop read-only and have no network.

make phpstan ps=<version> runs the project's own PHPStan configuration with another PrestaShop release as the core:
the php-phpstan-ps image holds that release in /var/www/html (the official prestashop/prestashop:<version> image's
files, or the GitHub release zip for 1.6), and the shop's own code (modules/, override/, themes/) is mounted over it
read-only, so every /var/www/html path of phpstan.neon (paths, bootstrapFiles, scanDirectories) resolves against the
target release. The default make phpstan is untouched.
"""
from pathlib import Path
import re
import shlex

from project_prestashop import is_prestashop

PHP_VERSION = re.compile(r'\d+\.\d+')
PRESTASHOP_VERSION = re.compile(r'\d+\.\d+\.\d+(\.\d+)?(-[0-9A-Za-z][0-9A-Za-z.]*)?')
# The shop's own code laid over the release; everything else of /var/www/html is the release's.
PRESTASHOP_OWN = ('modules', 'override', 'themes')


def require_service(project, service):
    if service not in getattr(project, 'services', [service]):
        raise ValueError(f'Add {service} to SERVICES in env/common.env first')


def php_lint(project, php=None, paths=None, baseline=False):
    """make php-lint [php=x.y] [paths="..."] / make php-lint-baseline [php=x.y]: php -l and PHPCompatibility for the
    project's PHP_VERSION or php=; fails (CalledProcessError) on a new error or an accepted finding without a reason."""
    require_service(project, 'php-lint')
    version = php or str(project.settings.get('PHP_VERSION') or '')
    if not PHP_VERSION.fullmatch(version):
        raise ValueError(f'php= takes a PHP version such as 8.4, not "{version}"')
    selected = shlex.split(paths or '')
    if baseline and selected:
        raise ValueError('make php-lint-baseline accepts the findings of the whole scope: leave out paths=')
    for path in selected:
        if path.startswith('/') or '..' in Path(path).parts:
            raise ValueError(f'{path}: paths= are relative to the shop root, without ..')
    if php:
        # Both halves' image and target version follow PHP_LINT_VERSION (docker-compose.yml).
        project.process_env['PHP_LINT_VERSION'] = version
    # The reports: the developer's directory, not one Compose creates for root.
    qa = project.process_env.get('PROJECT_QA_DIRECTORY') or Path(project.process_env['PROJECT_DOCKER_DIRECTORY']) / '.generated'
    (Path(qa) / 'php-lint').mkdir(parents=True, exist_ok=True)
    run = lambda service, *arguments: project.run(['run', '--rm', '--no-deps', '--entrypoint', arguments[0], service,
                                                   *arguments[1:]], profiles='php-lint')
    run('php-lint-compat', 'setup-php-lint', 'scope', *selected)
    run('php-lint', 'setup-php-syntax')
    run('php-lint-compat', 'setup-php-lint', 'report', *(['--baseline'] if baseline else []))


def phpstan_prestashop(project, version, command=None):
    """make phpstan ps=<version> [cmd=...]: the project's phpstan.neon against the core of PrestaShop <version>."""
    if not is_prestashop(project):
        raise ValueError('make phpstan ps= checks a PrestaShop shop against another PrestaShop release; '
                         'this project is not PROFILE=prestashop')
    if not PRESTASHOP_VERSION.fullmatch(version or ''):
        raise ValueError(f'ps= takes a PrestaShop release such as 9.0.2 or 8.2.3, not "{version}"')
    require_service(project, 'php-phpstan')
    arguments = shlex.split(command or 'prestashop')
    if not arguments or not arguments[0]:
        raise ValueError('QA command cannot be empty')
    project.process_env['PHPSTAN_PS_VERSION'] = version
    # 1.7 and later: the official image holds the release in /var/www/html (as PS_RELEASE=on uses it). Its 1.6 images
    # do not, so 1.6 takes the GitHub release zip (the Compose default image passes no files).
    project.process_env['PHPSTAN_PS_IMAGE'] = '' if version.startswith('1.6.') else f'prestashop/prestashop:{version}'
    shop = Path(project.process_env['PROJECT_WEB_DIRECTORY'])
    mounts = []
    for name in PRESTASHOP_OWN:
        if (shop / name).is_dir():
            if ':' in str(shop) or ',' in str(shop):
                raise ValueError(f'{shop}: a path with ":" or "," cannot be mounted with docker compose run -v')
            mounts += ['-v', f'{shop / name}:/var/www/html/{name}:ro']
    project.run(['run', '--rm', '--no-deps', *mounts, '--entrypoint', 'make', 'php-phpstan-ps', *arguments],
                profiles='phpstan-prestashop')
