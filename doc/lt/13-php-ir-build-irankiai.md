# 13. PHP ir JS/CSS įrankiai

[Turinys](README.md) · [Atgal](12-cache-ir-hibridines-aplinkos.md)

## Kur yra įrankiai

PHP 8.x konteineryje yra PHP, Composer, Node, npm, npx, Webpack ir PHPStan PHAR. Atskirų servisų jiems nereikia. Xdebug yra tik local/test image'uose, stage/prod jo neturi. Seni PHP 5.x/7.x image'ai neturi tokio paties Node įrankių rinkinio. Visi PHP image'ai turi sukompiliuotus, bet neįjungtus `redis` ir `memcached` plėtinius ([įjungimas](05-servisai.md#redis-ir-memcached)).

PHP konteineris komandas vykdo tavo vartotojo UID, todėl sukurti failai nepriklauso root.

## Versijos env failuose

Bendros versijos yra `setup/docker/.env`. Projekto `env/common.env` jas pakeičia visoms aplinkoms. Versijos paveldimos iš setup, todėl setup atnaujinimas pasiekia visus projektus, kurie jų neperrašė.

Pavyzdys PHP 8.4 projektui (`beta`):

```dotenv
PHP_VERSION=8.4
XDEBUG_VERSION=3.5.3
COMPOSER_VERSION=2.10.3
```

Visas versijų sąrašas: [nustatymų žinynas](03-nustatymai.md#programų-versijos).

- `PHP_VERSION` parenka Dockerfile katalogą, todėl rašyk šaką (`8.4`), ne `8.4.12`.
- Xdebug versija turi [derėti su PHP](https://xdebug.org/docs/compat).
- Keičiant NVM ar Supercronic versiją kartu keičiama ir kontrolinė suma (`NVM_INSTALL_SHA256`, `SUPERCRONIC_SHA1SUM`).
- PrestaShop projekte PHP versija turi būti [suderinama su PS šaka](06-aplikacija.md#prestashop-ir-php-suderinamumas), tai patikrina `make check`.

Pakeitus versiją:

```bash
make check
make build
make up
```

Pasikeitus PHP versijai perkuriami tik PHP image'ai, kiti lieka.

## Composer ir npm

`dir` yra kelias **nuo `public/`**:

```bash
make composer
make npm
make npm dir=themes/mytheme/_dev cmd=ci
make npm dir=themes/mytheme/_dev cmd='run build'
make npm dir=themes/mytheme/_dev cmd='run watch'
make composer dir=modules/mymodule cmd=install
```

Be `cmd` komandos parodo įrankio versiją. `ci` įdiegia priklausomybes pagal `package-lock.json`, `run build` surenka temos JS/CSS, `run watch` stebi pakeitimus (sustabdyk Ctrl+C). Nerašyk `dir=public/themes/...`: `public` konteineryje jau yra `/var/www/html`. PHP konteineris turi veikti.

npm podėlis yra `/tmp/setup-npm-cache`, Composer namų katalogas – `/tmp/setup-composer` (`NPM_CONFIG_CACHE`, `COMPOSER_HOME`). `/tmp` turinys dingsta perkūrus konteinerį.

Aplikacijos bibliotekų versijas lemia `composer.lock` ir `package-lock.json`, ne setup. `WEBPACK_VERSION` valdo tik globalų Webpack, o `npm run build` pirmiausia naudoja temos įdiegtą.

## Parduotuvės vendor ir composer

PrestaShop parduotuvės `vendor/` gali atsirasti dviem būdais (žr. [aplikacijos skyrių](06-aplikacija.md#oficialus-prestashop-release)):

- `PS_RELEASE=on` ir `PS_RELEASE_PATHS=vendor` – nukopijuojamas iš oficialaus release;
- projekto `config/composer/composer.json` ir `composer.lock` – `make setup` juos nukopijuoja į parduotuvę ir paleidžia `composer install`.

Deploy'aus metu build serveris vykdo `composer install --no-dev` release image'e, o asset'us (pvz. `npm ci && npm run build`) gali surinkti projekto build scriptai `config/deploy/build/common/*.sh` ir `config/deploy/build/<ENV>/*.sh` (numeruoti, vykdomi po vieną su `sh -e`, žr. [deploy scriptai](09-aplinkos.md#deploy-scriptai-configdeploy); senas vienas `config/deploy/build.sh` vis dar veikia ir vykdomas pirmas). Jie veikia build kompiuterio naudotojo vardu (release'o kopija yra jo; failų savininką taikinyje lemia deploy'aus paskyra) be namų katalogo, todėl `HOME` ir Composer podėlis yra `/tmp`.

Build scriptai gauna `DEPLOY_ENV`, `DEPLOY_COMMIT` ir katalogą, kuris išlieka tarp release'ų: `SETUP_BUILD_CACHE` (`/setup-build-cache`, build kompiuteryje `.generated/build-cache/` aplinkos repozitorijoje). Jame laikomas npm podėlis (`npm ci` atsisiunčia tik tai, ko dar neturi), o projektas gali ten laikyti savo build'ų rezultatus ir build'ą praleisti, kai šaltiniai nepasikeitė, pvz.:

```sh
key=$( (cd themes/mytheme/_dev && find . -path ./node_modules -prune -o -type f -print | LC_ALL=C sort \
        | xargs -d '\n' sha256sum) | sha256sum | cut -c1-16)
archive="$SETUP_BUILD_CACHE/builds/mytheme-$key.tar"
if [ -f "$archive" ]; then tar -xf "$archive"; else
    (cd themes/mytheme/_dev && npm ci && npm run build) && rm -rf themes/mytheme/_dev/node_modules
    mkdir -p "$SETUP_BUILD_CACHE/builds" && tar -cf "$archive" themes/mytheme/assets
fi
```

Release'o kopija į serverį nusiunčiama tokia, kokia yra, todėl `node_modules` po build'o ištrink.

## Asset'ų build'as local ir test aplinkose

Tie patys build scriptai veikia ir `ENV=local`, ir `ENV=test` (`common/`, tada `local/` ar `test/`), todėl parduotuvės repozitorija gali nebesekti
build'o rezultato (`themes/*/assets/js|css`, `modules/*/views/js|css/front`, žr.
[parduotuvės .gitignore](06-aplikacija.md#parduotuvės-gitignore), 2 grupė). Projektui be build scriptų niekas nesikeičia.

| Kada | Kur | Podėlis (`SETUP_BUILD_CACHE`) |
| --- | --- | --- |
| `make setup`, `make app-prepare` (paskutinis žingsnis) | `app/public` | `.generated/build-cache/` – tas pats, kurį naudoja deploy'us |
| `make test-prepare` (po kopijos atnaujinimo, prieš paleidžiant `ENV=test`) | `.generated/test/app` | `.generated/test/build-cache/` – savas; į jį nukopijuojami deploy'aus podėlio archyvai |
| `make app-build` | `app/public` | kaip `make setup` |
| `make app-build ENV=test` | `.generated/test/app` | kaip `make test-prepare` |

Skriptas veikia taip pat, kaip deploy'uje: vienkartiniame aplinkos PHP image'o konteineryje, tavo vartotojo vardu,
kataloge `/var/www/html` (kodas), `HOME=/tmp`, npm podėlis `SETUP_BUILD_CACHE` viduje. Nepasikeitusių šaltinių
rezultatas išpakuojamas iš podėlio (jei skriptas tai daro, kaip pavyzdys aukščiau), todėl pakartotinis `make setup` ar
`make test-prepare` trunka sekundes. `node_modules` lieka ar dingsta taip, kaip nusprendžia skriptas (pavyzdys jį
ištrina, kaip deploy'uje).

PHP image'as turi būti sukurtas (`make build`, testui – `make build ENV=test`).

**Automatiškai ar ne: `APP_BUILD`.** Numatyta `auto`: `make setup`, `make app-prepare` ir `make test-prepare` paleidžia
build scriptus, kai jų yra. Taip švarus clone'as su `make setup` iškart turi CSS/JS, o projektas be build scriptų
nepaliečiamas. `APP_BUILD=off` (pvz. `env/local.env`) – šios komandos build scriptų nevykdo; `make app-build`
vykdo visada.

Jei build'as pakeitė failą, kurį parduotuvės repozitorija dar seka, `make setup` tai parašo (`changed N file(s) the
shop repository tracks`). Išimk build'o rezultatą iš git (`git rm --cached`, 2 grupė) arba nustatyk `APP_BUILD=off`.

**Kai keiti `_dev` šaltinius:**

```bash
make npm dir=themes/mytheme/_dev cmd=ci          # priklausomybės
make npm dir=themes/mytheme/_dev cmd='run watch' # stebi pakeitimus
make app-build                                   # surenka viską taip, kaip deploy'us (podėlis atnaujinamas)
```

`make app-build` (ir `make setup`) paleidžia build scriptus, kurie pavyzdyje po build'o ištrina `node_modules`: po jo
`watch` reikia vėl `cmd=ci`. Deploy'us iš to paties kompiuterio naudoja tą patį podėlį, todėl tų pačių šaltinių
rezultato iš naujo nesurenka.

`make test-sync` ir `make phpunit` kopijuoja `app/public` build'o rezultatą tokį, koks yra (be build'o); `make
test-prepare` kopijoje surenka iš naujo.

### Testų sesijoje (TEST_SESSION=on)

Setup-server testų sesijos kodas ateina iš šakos, kuria nepasitikima: jis vykdomas tik izoliuotuose konteineriuose be
tinklo. Todėl `make test-prepare` build'ą daro dviem žingsniais:

1. **Paketai.** Kiekvienam katalogui, kurį build scriptai įvardina tekstu (pvz. `themes/mytheme/_dev`) ir kuriame yra
   `package.json` su `package-lock.json`, setup nukopijuoja tik šiuos du failus (be `.npmrc`) ir paleidžia
   `npm ci --ignore-scripts` su registru `https://registry.npmjs.org/`. Joks paketo ar parduotuvės kodas čia nevykdomas.
   `package-lock.json`, kuriame yra paketas ne iš šio registro (git, failų keliai, kitas serveris, workspace),
   atmetamas su klaida. Paketai patenka į `.generated/test/build-npm/`; tie patys failai antrą kartą nesisiunčiami.
2. **Build'as.** Build scriptai konteineryje be tinklo (`--network none`), apribotame kaip sesijos php-fpm (be capabilities,
   `no-new-privileges`, tik skaitomas root, php-fpm atmintis ir CPU, procesų riba, sesijos žymė ir cgroup), npm –
   `offline` iš to podėlio, kuris prijungtas tik skaitymui.

Ribos:

- Katalogus su `package-lock.json` setup randa tik pagal build scriptų tekstą: ciklas per `modules/*/_dev` jų neįvardina.
  Tada rašyk kelius skripte aiškiai.
- Priklausomybė, kurios diegimo skriptas siunčiasi failus iš interneto (pvz. senas `node-sass`), be tinklo nepavyks.
- Build'as turi tik php-fpm atmintį (`PHP_MEMORY`); dideliam Webpack build'ui jos gali prireikti daugiau.
- Sesijos `ENV=local` (`make setup`, `make app-prepare`) nieko nesurenka, `make app-build` ten atsisako.

Prieš keisdamas PHP versiją seno projekto `composer.lock` patikrink naujame PHP image'e:

```bash
make composer cmd='check-platform-reqs --lock --no-dev'
```

Sena biblioteka gali riboti PHP versiją, net jei PS šaka naują PHP palaiko. Atnaujink tik nesuderinamas bibliotekas ir commit'ink `composer.lock` kartu su `composer.json`.

## PHP image'o patikra

Surinktą vietinį PHP image'ą galima patikrinti be aplikacijos ir DB. `setup` kataloge:

```bash
python3 tests/build_php_image.py tests/fixtures/php-images/8.4.env
SETUP_PHP_TEST_IMAGE=setup-php-image-test python3 -m unittest discover -s tests -p 'test_php_image*_integration.py' -v
```

Tikrinami privalomi plėtiniai, GD su JPEG/WebP/FreeType, PHP/FPM nustatymai ir įrankių veikimas su UID 1000. Tai image'ų, o ne konkrečios PrestaShop versijos ar modulių suderinamumo testai. Paruoštos versijos: `tests/fixtures/php-images/8.4.env` ir `8.5.env`.
