"""Environment/cache independence, validation boundaries and bounded operations."""
import contextlib
import io
import json
import os
import re
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
REMOTE_LIMITS = ('PHP_MEMORY=1g\nPHP_CPUS=1\nDATABASE_MEMORY=2g\nDATABASE_CPUS=1\n'
                 'WEBSERVER_MEMORY=256m\nWEBSERVER_CPUS=1\nPROXY_MEMORY=128m\nPROXY_CPUS=0.5\n')
sys.path[:0] = [str(ROOT), str(ROOT/'docker'), str(ROOT/'tests')]
from project_scaffold import scaffold
from project import Project
from project_policy import resolve_policy, validate_configuration
from project_health import start_project
from project_storage import require_space, prune_backups
from project_commands import composer, logs, restart


class PolicyTest(unittest.TestCase):
    def setUp(self):
        scratch=ROOT/'.test-work';scratch.mkdir(exist_ok=True)
        tmp=tempfile.TemporaryDirectory(dir=scratch);self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/'shop'
        scaffold(self.root, {'env/common.env': 'PROJECT_NAME=shop\nSERVICES=pma mailpit redis\n'})
        self.app=self.root/'app'
        for env in ('local','test','stage','prod'):
            remote = 'ALLOWED_IPS=203.0.113.10\n' if env in ('stage','prod') else ''
            (self.app/f'env/{env}.env').write_text(REMOTE_LIMITS + 'DOMAIN=shop.localhost\nDATABASE_NAME=shop\nDATABASE_USER=shop\nDATABASE_ROOT_PASSWORD=root-test-only\nDATABASE_PASSWORD=secret-only\nLOCALHOST_PORT=32001\nLOCALHOST_PORT_SSL=32002\nCOMPOSE_PROFILES=\n'+remote)

    def test_defaults_and_hybrids_do_not_change_identity_mail_or_images(self):
        for env in ('local','test','stage','prod'):
            policy=resolve_policy({'PHP_MEMORY':'1g','PHP_CPUS':'1','DATABASE_MEMORY':'2g','DATABASE_CPUS':'1','WEBSERVER_MEMORY':'256m','WEBSERVER_CPUS':'1','PROXY_MEMORY':'128m','PROXY_CPUS':'0.5'} if env in ('stage','prod') else {},env)
            self.assertEqual(policy['CACHE_MODE'], 'off' if env == 'local' else 'on')
            self.assertEqual(policy['PHP_OPCACHE_VALIDATE_TIMESTAMPS'], 'on' if env == 'local' else 'off')
            self.assertEqual(policy['PHP_REALPATH_CACHE_SIZE'], '16M' if env == 'test' else '4096K')
            self.assertEqual(policy['MAIL_MODE'], 'preserve' if env=='prod' else 'off')
            self.assertEqual(policy['PRODUCT_IMAGE_FALLBACK'], 'on' if env in ('local','test') else 'off')
        # ENV=test defaults to full caching with Xdebug off, while allowing explicit CACHE_MODE=off override.
        test_default = resolve_policy({}, 'test')
        self.assertEqual((test_default['CACHE_MODE'], test_default['PHP_OPCACHE'], test_default['PHP_APCU'],
                          test_default['PS_SMARTY_CACHE'], test_default['PS_SMARTY_COMPILE'], test_default['PS_ASSET_CACHE'],
                          test_default['PHP_OPCACHE_VALIDATE_TIMESTAMPS'],
                          test_default['PHP_REALPATH_CACHE_SIZE'], test_default['XDEBUG_MODE']),
                         ('on', 'on', 'on', 'on', 'never', 'on', 'off', '16M', 'off'))
        test_uncached = resolve_policy({'CACHE_MODE': 'off'}, 'test')
        self.assertEqual((test_uncached['CACHE_MODE'], test_uncached['PHP_OPCACHE'], test_uncached['PHP_APCU'],
                          test_uncached['PS_SMARTY_CACHE'], test_uncached['PS_SMARTY_COMPILE'], test_uncached['PS_ASSET_CACHE']),
                         ('off', 'off', 'off', 'off', 'check', 'off'))
        self.assertEqual(resolve_policy({'SERVICES':'pma mailpit'},'local')['MAIL_MODE'],'mailpit')
        self.assertEqual(resolve_policy({},'test')['WEBSERVICE_TIMEOUT'],'330')
        from project_policy import derived_buffer_pool
        for memory, pool in ((2048, 1024), (1664, 1024), (1024, 640), (3072, 2048), (8192, 5120), (256, 128), (64, 64)):
            self.assertEqual(derived_buffer_pool(memory), pool, f'{memory}M: never rounded up past the container')
        self.assertEqual(resolve_policy({},'local')['WEBSERVICE_TIMEOUT'],'90')
        self.assertEqual(resolve_policy({'WEBSERVICE_TIMEOUT':'120'},'test')['WEBSERVICE_TIMEOUT'],'120')
        for wrong in ('0','90s','3601'):
            with self.assertRaisesRegex(ValueError,'WEBSERVICE_TIMEOUT must be seconds'):
                resolve_policy({'WEBSERVICE_TIMEOUT':wrong},'local')
        self.assertEqual(resolve_policy({'PRODUCT_IMAGE_FALLBACK':'off'},'test')['PRODUCT_IMAGE_FALLBACK'],'off')
        with self.assertRaisesRegex(ValueError,'PRODUCT_IMAGE_FALLBACK must be one of'):
            resolve_policy({'PRODUCT_IMAGE_FALLBACK':'yes'},'local')
        with self.assertRaisesRegex(ValueError,'requires mailpit in SERVICES'):
            resolve_policy({'MAIL_MODE':'mailpit'},'local')
        with self.assertRaisesRegex(ValueError,'INTEGRATIONS_ENABLED'):
            resolve_policy({'INTEGRATIONS_ENABLED':'gtm;rm'},'local')
        for env, seconds in (('local','90'),('test','330'),('stage','90')):
            proxy=Project(self.app,env).model()['services']['nginx-proxy']
            self.assertEqual(proxy['command'][-1] if isinstance(proxy['command'],list) else proxy['command'].split()[-1].strip("'"),seconds,env)
        local=Project(self.app);before=local.model()
        with (self.app/'env/local.env').open('a') as file: file.write('CACHE_MODE=on\nCOMPOSE_PROFILES=redis\n')
        hybrid=Project(self.app);after=hybrid.model()
        self.assertEqual(hybrid.name,local.name)
        self.assertEqual(hybrid.web_directory,local.web_directory)
        self.assertEqual(hybrid.data_directory,local.data_directory)
        self.assertEqual(after['services']['php-fpm']['image'],before['services']['php-fpm']['image'])
        php=after['services']['php-fpm']['environment']
        self.assertEqual((php['CACHE_MODE'],php['PHP_OPCACHE'],php['MAIL_MODE']),('on','on','mailpit'))
        self.assertEqual(php['DATABASE_PASSWORD'],'secret-only')
        self.assertEqual(hybrid.process_env['BUILD_ENV'],'local')
        self.assertIn('redis',json.loads(hybrid.capture(['config','--format','json']))['services'])
        stage=Project(self.app,'stage')
        self.assertEqual((stage.settings['PHP_OPCACHE'],stage.settings['MAIL_MODE']),('on','mailpit'))

    def test_test_tmpfs_is_opt_in_and_only_ever_reaches_env_test(self):
        limits={'PHP_MEMORY':'1g','PHP_CPUS':'1','DATABASE_MEMORY':'2g','DATABASE_CPUS':'1','WEBSERVER_MEMORY':'256m','WEBSERVER_CPUS':'1','PROXY_MEMORY':'128m','PROXY_CPUS':'0.5'}
        self.assertEqual(resolve_policy({},'test')['TEST_TMPFS'],'off')
        for env in ('local','stage','prod'):
            for mode in ('cache','on','all'):
                policy=resolve_policy({**(limits if env in ('stage','prod') else {}),'TEST_TMPFS':mode},env)
                self.assertEqual((policy['TEST_TMPFS'],policy['TEST_TMPFS_DB_SIZE'],policy['TEST_TMPFS_CACHE_SIZE']),('off','',''),(env,mode))
        cache=resolve_policy({'TEST_TMPFS':'cache'},'test')
        self.assertEqual((cache['TEST_TMPFS'],cache['TEST_TMPFS_DB_SIZE'],cache['TEST_TMPFS_CACHE_SIZE']),('cache','','512m'))
        full=resolve_policy({'TEST_TMPFS':'all','DATABASE_MEMORY':'3g'},'test')
        self.assertEqual((full['TEST_TMPFS'],full['TEST_TMPFS_DB_SIZE']),('on','6144m'),'twice DATABASE_MEMORY')
        self.assertEqual(resolve_policy({'TEST_TMPFS':'on','DATABASE_MEMORY':'256m'},'test')['TEST_TMPFS_DB_SIZE'],'1024m','at least 1g')
        self.assertEqual(resolve_policy({'TEST_TMPFS':'on','TEST_TMPFS_DB_SIZE':'8g','TEST_TMPFS_CACHE_SIZE':'1g'},'test')['TEST_TMPFS_DB_SIZE'],'8g')
        with self.assertRaisesRegex(ValueError,'TEST_TMPFS must be one of'):
            resolve_policy({'TEST_TMPFS':'yes'},'test')
        with self.assertRaisesRegex(ValueError,'TEST_TMPFS_DB_SIZE must be at least 64m'):
            resolve_policy({'TEST_TMPFS':'on','TEST_TMPFS_DB_SIZE':'32m'},'test')
        with self.assertRaisesRegex(ValueError,'Invalid size'):
            resolve_policy({'TEST_TMPFS':'cache','TEST_TMPFS_CACHE_SIZE':'lots'},'test')

    def test_test_tmpfs_overlay_moves_the_cache_and_the_test_database_into_memory_with_their_caps(self):
        from project_test_tmpfs import overlay_text
        model={'services':{
            'php-fpm':{'mem_limit':str(1536*2**20),'volumes':[{'type':'bind','source':'/w/app','target':'/var/www/html/'}]},
            'cron':{'mem_limit':str(512*2**20),'volumes':[{'type':'bind','source':'/w/app','target':'/var/www/html'}]},
            'webserver':{'mem_limit':str(256*2**20),'volumes':[{'type':'bind','source':'/w/app','target':'/var/www/html/'}]},
            'database':{'mem_limit':str(2048*2**20),'user':'1000:1001','volumes':[
                {'type':'bind','source':'/w/data/mysql/','target':'/var/lib/mysql'},
                {'type':'bind','source':'/w/config/mysql/','target':'/etc/mysql/project.d','read_only':True}]}}}
        self.assertIsNone(overlay_text(model,{'TEST_TMPFS':'off'},'shop-test'))
        cache=overlay_text(model,{'TEST_TMPFS':'cache','TEST_TMPFS_CACHE_SIZE':'512m'},'shop-test')
        self.assertNotIn('"database"',cache,'cache: the database stays on disk')
        self.assertNotIn('"webserver"',cache,'only the services that run the shop\'s PHP')
        self.assertIn('{"type": "volume", "source": "test_tmpfs_cache", "target": "/var/www/html/var/cache"}',cache)
        self.assertIn(f'    mem_limit: {(1536+512)*2**20}',cache)
        self.assertIn(f'    mem_limit: {(512+512)*2**20}',cache)
        self.assertIn('    name: "shop-test-tmpfs-cache"',cache)
        self.assertIn('      o: "size=512m,mode=1777"',cache)
        full=overlay_text(model,{'TEST_TMPFS':'on','TEST_TMPFS_CACHE_SIZE':'512m','TEST_TMPFS_DB_SIZE':'4g'},'shop-test')
        database=full.split('  "database":\n')[1].split('\n  "')[0]
        self.assertNotIn('/var/lib/mysql"',database.split('tmpfs')[0],'the data bind mount is left out')
        self.assertIn('/etc/mysql/project.d',database)
        self.assertIn('tmpfs: !override ["/var/lib/mysql:size=4096m,uid=1000,gid=1001,mode=0700", "/tmp:size=512m,mode=1777"]',database)
        self.assertIn(f'mem_limit: {(2048+4096+512)*2**20}',database)

    def test_test_tmpfs_reaches_the_env_test_model_and_never_local(self):
        with (self.app/'env/common.env').open('a') as file: file.write('TEST_TMPFS=on\n')
        local=Project(self.app).model()['services']['database']
        self.assertFalse(local.get('tmpfs'))
        self.assertIn('/var/lib/mysql',[v['target'].rstrip('/') for v in local['volumes']])
        model=Project(self.app,'test').model()
        database=model['services']['database']
        self.assertNotIn('/var/lib/mysql',[v['target'].rstrip('/') for v in database.get('volumes',[])])
        self.assertTrue(any(t.startswith('/var/lib/mysql:size=4096m,') for t in database['tmpfs']))
        self.assertEqual(int(database['mem_limit']),(2048+4096+512)*2**20)
        php=model['services']['php-fpm']
        self.assertIn('/var/www/html/var/cache',[v['target'] for v in php['volumes'] if v.get('type')=='volume'])
        self.assertEqual(model['volumes']['test_tmpfs_cache']['driver_opts']['type'],'tmpfs')

    def test_import_and_test_switches_reach_the_settings(self):
        with (self.app/'env/local.env').open('a') as file:
            file.write('INTEGRATIONS_ENABLED="gtm tecdoc"\nPS_SSL=off\nPS_DATABASE_PREFIX=fs_\nTEST_COPY_EXCLUDE=/modules/x/cache\n')
        settings=Project(self.app).settings
        self.assertEqual((settings['INTEGRATIONS_ENABLED'],settings['PS_SSL'],settings['PS_DATABASE_PREFIX'],settings['TEST_COPY_EXCLUDE']),
                         ('gtm tecdoc','off','fs_','/modules/x/cache'))

    def test_individual_cache_overrides_and_explicit_debug_validation(self):
        policy=resolve_policy({'CACHE_MODE':'on','PHP_OPCACHE':'off','PS_SMARTY_COMPILE':'check'},'local')
        self.assertEqual(policy['PHP_OPCACHE'],'off')
        self.assertEqual(policy['PHP_APCU'],'on')
        self.assertEqual(policy['PS_SMARTY_COMPILE'],'check')
        for settings in ({'CACHE_MODE':'prod'},{'PHP_CPUS':'0'},{'PHP_MEMORY':'oops'},
                         {'MIN_FREE_DISK_MB':'-1'},{'PROFILE':'ps','PS_DEBUG_MODE':'ip'},
                         {'PROFILE':'ps','PS_DEBUG_MODE':'ip','PS_DEBUG_IPS':'10.0.0.0/8'}):
            with self.subTest(settings=settings), self.assertRaises(ValueError): resolve_policy(settings,'local')
        self.assertEqual(resolve_policy({'PROFILE':'akeneo','PS_DEBUG_MODE':'invalid'},'local')['PS_DEBUG_MODE'],'invalid')

    def test_new_prod_paths_and_optional_proxy_routes(self):
        project=Project(self.app,'prod');model=project.model()
        db=model['services']['database']
        mount=next(v for v in db['volumes'] if v['target']=='/var/lib/mysql')
        self.assertEqual(Path(mount['source']),self.root/'data/prod/mysql')
        redis=next(v for v in model['services']['redis']['volumes'] if v['target']=='/data')
        self.assertEqual(Path(redis['source']),self.root/'data/prod/redis')
        # SERVICES selects both web tools; neither needs a profile.
        for selected in ('', 'cron'):
            values=Project(self.app,profiles=selected).model()['services']['nginx-proxy']['environment']
            self.assertEqual((values['SETUP_ENABLE_PMA'],values['SETUP_ENABLE_MAILPIT']),('1','1'))
        self.assertEqual(db['logging']['options'],{'max-size':'10m','max-file':'3'})
        self.assertEqual(int(db['mem_limit']),2*1024**3)

    def test_project_contract_rejects_values_without_printing_secrets(self):
        contract=self.app/'config/environment.json'
        contract.parent.mkdir();(self.app/'compose').mkdir()
        contract.write_text(json.dumps({'php-fpm':{'TOKEN':{'required':True},'API':{'type':'url','required':True}}}))
        project=Project(self.app)
        with self.assertRaisesRegex(ValueError,'TOKEN'): validate_configuration(project)
        (self.app/'compose/local.yaml').write_text('services:\n  php-fpm:\n    environment:\n      TOKEN: private-only\n      API: secret-only\n')
        with self.assertRaises(ValueError) as failure: validate_configuration(Project(self.app))
        self.assertIn('php-fpm/API',str(failure.exception));self.assertNotIn('secret-only',str(failure.exception))

    def test_up_prepares_new_runtime_directories_and_replaces_an_empty_root_one(self):
        root = Path(tempfile.mkdtemp(dir=self.app.parent))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        data = root / "data"
        data.mkdir()
        missing, kept = data / "metrics", data / "mysql"
        kept.mkdir()
        (kept / "ibdata1").write_text("keep")
        model = {"services": {"metrics": {"volumes": [{"type": "bind", "source": str(missing)}, {"type": "bind", "source": str(kept)}]}}}
        project = SimpleNamespace(run=Mock(), root=root, directory=root / "app", model=lambda: model, active_model=lambda: model)
        with patch('project_policy.preflight_php'), patch('project_prestashop.ensure_htaccess'), \
                patch('project_images.missing_images', return_value=[]), patch('project_health.check_engine_memory'), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            start_project(project)
        self.assertTrue(missing.is_dir())
        self.assertEqual(missing.stat().st_uid, os.getuid())
        self.assertEqual((kept / "ibdata1").read_text(), "keep")
        self.assertIn("data/metrics", output.getvalue())
        project.run.assert_called_once()
        # Docker's root-owned empty directory (simulated: a root owner the account cannot write) is made again.
        real_stat, real_access = Path.stat, os.access
        def stat(path, *args, **kwargs):
            result = real_stat(path, *args, **kwargs)
            return SimpleNamespace(st_uid=0, st_mode=result.st_mode) if Path(path) == missing else result
        with patch.object(Path, 'stat', stat), patch('os.access', lambda path, mode: Path(path) != missing and real_access(path, mode)), \
                patch('project_policy.preflight_php'), patch('project_prestashop.ensure_htaccess'), \
                patch('project_images.missing_images', return_value=[]), patch('project_health.check_engine_memory'), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            start_project(project)
        self.assertTrue(missing.is_dir())
        self.assertIn("data/metrics", output.getvalue())
        # The service bound to it is recreated, so it uses the new directory.
        self.assertEqual(project.run.call_args.args[0][-3:], ['--force-recreate', '--no-deps', 'metrics'])

    def test_failed_preflight_never_stops_existing_containers(self):
        project=SimpleNamespace(run=Mock())
        with patch('project_policy.preflight_php',side_effect=ValueError('bad config')), patch('project_images.require_images'):
            with self.assertRaisesRegex(ValueError,'bad config'): start_project(project)
        project.run.assert_not_called()

    def test_disk_and_backup_pruning_keep_other_projects_and_explicit_files(self):
        project=Project(self.app);project.settings.update(MIN_FREE_DISK_MB='10',BACKUP_KEEP_LAST='1')
        with patch('project_storage.shutil.disk_usage',return_value=SimpleNamespace(free=9*1024**2)):
            with self.assertRaisesRegex(ValueError,'free disk'): require_space(project,self.root)
        directory=self.app/'.generated/backups';directory.mkdir(parents=True)
        old=directory/'shop-local-20260101T120000000000.sql.gz';old.write_bytes(b'old')
        newest=directory/'shop-local-20260102T120000000000.sql.gz';newest.write_bytes(b'new')
        other=directory/'shop-test-20260101T120000000000.sql.gz';other.write_bytes(b'other')
        named=directory/'important.sql.gz';named.write_bytes(b'keep')
        with contextlib.redirect_stdout(io.StringIO()): prune_backups(project)
        self.assertTrue(old.exists())
        with contextlib.redirect_stdout(io.StringIO()): prune_backups(project,True)
        self.assertFalse(old.exists())
        self.assertTrue(all(p.exists() for p in (newest,other,named)))

    def test_daily_commands_keep_arguments_and_reject_unknown_service(self):
        project=Project(self.app);project.run=Mock()
        composer(project, 'run-script "name with spaces"')
        self.assertEqual(project.run.call_args.args[0][-2:],['run-script','name with spaces'])
        logs(project,'php-fpm',True,25)
        self.assertEqual(project.run.call_args.args[0],['logs','--tail','25','--follow','php-fpm'])
        with self.assertRaisesRegex(ValueError,'not enabled'): restart(project,'not-a-service')

    def test_env_test_web_and_database_speed_tuning_leaves_stage_and_prod_safe(self):
        apache = (ROOT / 'docker/docker/apache/conf/httpd.custom.conf').read_text()
        self.assertIn("%{ENV:ENV_PROFILE} != 'local' && %{ENV:ENV_PROFILE} != 'test'", apache)
        self.assertIn("%{ENV:CACHE_MODE} == 'off' && %{ENV:ENV_PROFILE} == 'local'", apache)
        self.assertNotIn('proxy-initial-not-pooled', apache)

        sites = (ROOT / 'docker/docker/nginx-proxy/conf/sites.conf').read_text()
        self.assertIn('http2 on;', sites)
        self.assertEqual(sites.count('proxy_buffering on;'), 2)
        self.assertNotIn('proxy_buffering off;', sites)

        nginx_init = (ROOT / 'docker/docker/nginx-proxy/conf/init.sh').read_text()
        self.assertIn('if [[ "${SETUP_ENV:-}" == test ]]; then', nginx_init)
        self.assertIn('gzip off;', nginx_init)
        self.assertRegex(nginx_init, r'keepalive_requests.*100000;')
        nginx = (ROOT / 'docker/docker/nginx-proxy/conf/nginx.conf').read_text()
        self.assertRegex(nginx, r'(?m)^    keepalive_requests\s+1000;')
        # The proxy drops an idle upstream connection before Apache does, or a POST meets a closing one (502).
        upstream = int(re.search(r'(?m)^    keepalive_timeout (\d+)s;', sites).group(1))
        self.assertLess(upstream, int(re.search(r'(?m)^KeepAliveTimeout\s+(\d+)', apache).group(1)))

        php_ini = (ROOT / 'docker/runtime/php-policy/90-cache.ini').read_text()
        self.assertIn('opcache.enable_file_override = 0', php_ini)
        self.assertIn('realpath_cache_size = ${PHP_REALPATH_CACHE_SIZE}', php_ini)

        db_entry = (ROOT / 'docker/runtime/database-entrypoint.sh').read_text()
        self.assertIn('if [ "${SETUP_ENV:-}" = test ]; then', db_entry)
        for directive in ('innodb_doublewrite = OFF', 'innodb_flush_log_at_trx_commit = 0',
                          'tmp_table_size = 128M', 'max_heap_table_size = 128M'):
            self.assertIn(directive, db_entry)
        self.assertIn('rm -f /etc/mysql/setup.r/zz-test.cnf', db_entry)
