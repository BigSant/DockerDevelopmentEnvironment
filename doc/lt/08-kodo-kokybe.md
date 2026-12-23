# 8. Testai ir kodo kokybė

[Turinys](README.md) · [Atgal](07-duomenu-baze.md) · [Toliau: aplinkos ir deploy](09-aplinkos.md)

## Testai tik izoliuotoje ENV=test aplinkoje

Testai **niekada nepasileidžia automatiškai** ir **niekada neliečia tavo darbinės DB**. PHPUnit ir e2e testai vykdomi tik `ENV=test` aplinkoje, kuri turi atskirą kodo kopiją, DB, konteinerius ir domeną. Priežastis: buvo atvejis, kai integracinis testas ant vietinės DB ištrynė tikrą tiekėją.

| | `ENV=local` | `ENV=test` |
| --- | --- | --- |
| Kodas | `app/public` | `app/.generated/test/app` (kopija) |
| Duomenys | `data/` | `app/.generated/test/data/` |
| DB | `DATABASE_NAME` | `<DATABASE_NAME>_test`, vartotojas `test` |
| Domenas | `demo.local` | `demo.test.local` |
| Env | `env/local.env` | `env/test.env` (sukuriamas automatiškai) |

## A. Paruošti testinę aplinką

```bash
make test-prepare
```

Komanda vykdoma iš įprastos (local) aplinkos ir:

1. Sukuria arba atnaujina kodo kopiją `.generated/test/app` (rsync). Nekopijuojami `.git`, `node_modules`, `var/cache`, `var/logs`, `cache` ir `TEST_COPY_EXCLUDE` keliai. Jei projektas turi build scriptų (`config/deploy/build/`), kopijoje juos paleidžia (JS/CSS, su savo podėliu; testų sesijoje – be tinklo), žr. [asset'ų build'as](13-php-ir-build-irankiai.md#assetų-buildas-local-ir-test-aplinkose).
2. Pirmą kartą sukuria `env/test.env` su atskiru DB vardu, slaptažodžiais, portais ir domenu, paruošia domeną ir TLS.
3. Paleidžia testinę DB ir į ją užkelia [bazinį rinkinį](07-duomenu-baze.md#f-bazinis-rinkinys) (`set=dev` pagal nutylėjimą) su after-import ir migracijomis.
4. Paleidžia visą `ENV=test` ir parašo jos adresą.

Kitas rinkinys: `make test-prepare set=<rinkinys>` (katalogas `database/data/<rinkinys>/` turi egzistuoti). Testinė DB kiekvieną kartą perrašoma iš naujo, todėl testai visada pradeda nuo žinomos būsenos.

Vietoj rinkinio – dump'as: `make test-prepare dump=/kelias/backup.sql.gz` importuoja jį į testinę DB (kaip `make db-import ENV=test`: lentelės patikrinamos be klausimų, po to `common/` ir `test/` after-import SQL). Rinkinys tada nekeliamas. `set=` ir `dump=` kartu – klaida.

Pilnai kopijai įkelti naudokite `make test-prepare backup=/kelias/full-stage.sql.gz backup_kind=db`. Tada įkeliamos ir registro `skip` lentelių eilutės. Pasirinkus `backup_kind=db-short` arba praleidus šį parametrą, galioja registro filtras. Abiem atvejais lieka projekto anonimizavimas ir SQL veiksmai po importo.

Iš serverio kopijos: `make test-prepare backup=/kelias/worker-stage-….sql.gz` importuoja ją kaip `dump=` (registro `skip` lentelių duomenys neįkeliami) ir įrašo, kas įkelta (`.generated/test/database-source.json`). Rinkinio git'e nereikia: testai mato parduotuvę tokią, kokia ji serveryje, o BO pakeitimai juos pasiekia su kita kopija. Server OPS sesija tą patį daro su `--db=backup:<aplinka>` (naujausia tos aplinkos kopija).

`TEST_ANONYMIZE` (`env/common.env`) nusprendžia, ar kopija anonimizuojama: `off` (numatyta) – įkeliama kaip yra; izoliacija, imitatorius ir Mailpit neleidžia jai nieko pasiekti, raktus išvalo projekto after-import/integrations SQL (įrodo `make autotest-check`), bet ataskaitose, trace'uose ir juos skaitantiems agentams gali matytis tikri klientų vardai; `contacts` – el. paštai, telefonai, slaptažodžiai ir registro `empty` lentelės; `full` – kaip rinkinys (registro `faker` taisyklės). Abiem testų paskyroms (BO ir FO) `@example.test` adresus visada įrašo `make autotest-prepare` (ir sesijoje – profilio `after-import/test` SQL).

**Paveikslėliai ir kiti failai (media rinkinys).** Git'e nėra prekių paveikslėlių, kalbų paketų ir modulių serveryje įrašytų failų, todėl be jų testinės parduotuvės puslapiai rodo tuščias vietas. `make media-set ENV=stage|prod|<aplinka> [set=dev] [file=media.tar.gz]` juos nukopijuoja iš tos aplinkos (tik skaitymas, rsync kaip `files-backup`; failų taikinio `DEPLOY_MODE=files` – per `DEPLOY_SSH` iš jo kodo šaknies) į tar.gz, o `make test-prepare … media=media.tar.gz` išskleidžia į `ENV=test` kopiją – ir su `set=`, ir su `dump=`, ir su `backup=`.

- Yra rinkinys `database/data/<set>/`: tik rinkinio prekių, kategorijų, gamintojų paveikslėliai, kalbų vėliavos ir `translations/<locale>/`, plius `MEDIA_SET_PATHS` ir `DEPLOY_PROTECTED_PATHS`.
- Rinkinio tokiu vardu nėra (projektas testuoja su serverio kopija, pvz. `set=stage`): tik keliai iš `MEDIA_SET_PATHS` ir `DEPLOY_PROTECTED_PATHS`. Nėra nei rinkinio, nei kelių – klaida.

```dotenv
# env/common.env: projektas be rinkinio, testai su naujausia STAGE kopija
MEDIA_SET_PATHS="img/p/ img/c/ img/m/ img/su/ img/st/ img/cms/ img/l/ img/os/"
MEDIA_SET_MB=3072
```

**Be prekių paveikslėlių.** Didelio katalogo `img/p/` (originalai ir visi tipai) į rinkinį netelpa ir testams nereikalingas: `PRODUCT_IMAGE_FALLBACK=on` (local/test numatyta) kiekvieną kopijoje trūkstamą prekės paveikslėlį Apache pakeičia parduotuvės „nėra nuotraukos“ to paties tipo paveikslėliu, be PHP. Rinkinyje lieka tik tie paveikslėliai (`img/p/*.jpg` – kalbų „nėra nuotraukos“ failai šaknyje, be pakatalogių):

```dotenv
MEDIA_SET_PATHS="img/p/*.jpg img/c/ img/m/ img/su/ img/st/ img/cms/ img/l/ img/os/ img/s/ img/logo*.jpg"
```

**Išimtys (`MEDIA_SET_EXCLUDE`).** Ko iš `MEDIA_SET_PATHS` (ir `DEPLOY_PROTECTED_PATHS`) nereikia – dideli vaizdo įrašai, blogo įrašų paveikslėliai, šaknyje įkelti baneriai – išimama, ne surašoma po vieną: įrašas su `/` yra kelias nuo kodo šaknies (`img/cms/Blog/` – katalogas, `img/*.png` – vieno katalogo failai), be `/` – failo vardas bet kuriame gylyje (`*.mp4`). Kaip ir `MEDIA_SET_PATHS`, leidžiami tik `A-Z a-z 0-9 . _ * -` (`*` – viename varde, taip pat vietoj tarpo: `img/cms/Paulinos*blogpost/`). Naujas serverio turinys patenka į rinkinį pats, išimtys galioja ir jau esamam veidrodžiui (`--delete-excluded`), `.json` jas rašo `excluded`. Kopijoje išimto katalogo (įrašas su `/` gale) paveikslėlio nėra: su `PRODUCT_IMAGE_FALLBACK=on` Apache jį atsako parduotuvės originaliu „nėra nuotraukos“ paveikslėliu (`img/p/en.jpg`, kaip prekėms), be PrestaShop `index.php` (kitaip – visas 404 puslapis kiekvienam paveikslėliui); be tokio paveikslėlio – `404`.

```dotenv
MEDIA_SET_PATHS="img/p/*.jpg img/c/ img/m/ img/su/ img/st/ img/cms/ img/l/ img/os/ img/s/ img/*.jpg img/*.png"
MEDIA_SET_EXCLUDE="*.mp4 img/cms/Blog/ img/cms/Blogposts/ img/Website-banner-*"
```

Puslapiai, nuorodos, išdėstymas ir CLS nesikeičia (adresai sudaromi iš `id_image`, paveikslėlis to paties dydžio). Kodas, kuris tikrina patį failą diske (pvz. feed'as praleidžia prekę be failo, grąžinimo forma nerodo paveikslėlio, prekės kopijavimas BO kopijuoja tik esamus failus), be jo elgiasi kitaip: tokį atvejį testas paruošia pats – prekę su įkeltu paveikslėliu.

```bash
make media-set ENV=stage set=stage      # .generated/media/stage.tar.gz ir stage.tar.gz.json
make test-prepare backup=/kelias/worker-stage-….sql.gz media=.generated/media/stage.tar.gz
```

Niekada nekopijuojama: PHP ir kiti vykdomi ar konfigūracijos failai (`*.php`, `.htaccess`, `.env*`, raktai, `config/`, `app/config/`, `var/`), nuorodos (link'ai). Daugiausia `MEDIA_SET_MB` (numatyta 1024) MB, kitaip nieko neįrašoma (sumažinti – `MEDIA_SET_EXCLUDE`). Server OPS backup sesijai (`--db=backup:stage`) naudoja aplinkos vardo media rinkinį (`stage`) ir jį pats atnaujina iš tos aplinkos (reikia setup su `media-set-v2`).

**Server OPS rinkinys savo kompiuteryje.** Prieigos prie parduotuvės serverio nereikia: `make media-pull` parsisiunčia rinkinį, kurį Server OPS jau turi, – tas pats serveris, raktas ir leidimas (`db`) kaip [`make db-pull`](07-duomenu-baze.md#serverio-kopija-db-pull). Failas privatus (0600), jame gali būti klientų įkeltų failų; ištrink, kai nebereikia.

```bash
make media-pull from=prod               # .generated/backups/media-prod-…Z.tar.gz; jau parsisiųstas antrą kartą nesiunčiamas
make test-prepare backup=.generated/backups/worker-prod-….sql.gz media=.generated/backups/media-prod-….tar.gz
```

Naujo rinkinio ši komanda neužsako: jis atnaujinamas Server OPS projekto *Tests* puslapyje (*Refresh from LIVE*).

Serveryje (setup-server testų sesija) nėra mkcert CA ir sudo hosts įrašui ar host Nginx. Tam `env/test.env`:

```dotenv
TEST_TLS=self-signed      # savo pasirašytas sertifikatas (openssl), be root diegimo; Playwright ignoreHTTPSErrors jį priima
TEST_HOST_ROUTE=off       # be /etc/hosts įrašo ir host Nginx: domenas pasiekiamas tik projekto tinkle (kaip Playwright jį pasiekia)
```

Jei `env/test.env` jau yra (pvz. setup-server įrašė tik šiuos du raktus), `make test-prepare` papildo tik trūkstamas sugeneruotas reikšmes (domeną, portus, DB vardą ir slaptažodžius).

Dideli ne kodo katalogai (tiekėjų failų cache, media) kopijavimą sulėtina. Juos praleisk `env/common.env`:

```dotenv
TEST_COPY_EXCLUDE=/modules/genericsync/cache
```

## B. PHPUnit

```bash
make phpunit
make phpunit module=genericsync
make phpunit module=genericsync filter=ImportTest
```

`make phpunit` pats randa rinkinius: `phpunit.xml` arba `phpunit.xml.dist` kiekviename modulyje (`modules/<modulis>/` arba `modules/<modulis>/tests/`) ir parduotuvės šaknyje (vardas `shop`). Generic projekte (`PROFILE` ne `prestashop`) `modules/` – paprastas katalogas: rinkinys ieškomas tik aplikacijos šaknyje arba jos `tests/` (vardas `app`). `module=` paleidžia vieną rinkinį, `filter=` perduodamas PHPUnit `--filter`.

**Projekto rinkinys** laikomas aplinkos repozitorijoje, už document root ribų: `tests/phpunit.xml(.dist)` ir testai šalia (`tests/playwright/` lieka e2e). Testinėje kopijoje jis atsiduria `.setup-tests/project/`, todėl parduotuvės failus pasieki per `../../` (pvz. `bootstrap="../../config/config.inc.php"`). Paleidimas: `make phpunit module=project`.

Prieš paleidžiant kodo kopija atnaujinama iš tavo darbinio katalogo, todėl testai mato naujausius pakeitimus. `sync=0` šį žingsnį praleidžia.

PHPUnit versija imama iš rinkinio ar modulio `.tools/phpunit.phar`, modulio `vendor/bin/phpunit` arba parduotuvės `vendor/bin/phpunit`. Jei niekur nėra, setup atsisiunčia PHPUnit PHAR, tinkantį `PHP_VERSION` (pvz. PHP 8.1+ – 10.5).

Komanda atsisako veikti, jei `ENV=test` neparuošta (`run make test-prepare first`) arba jei jos DB vardas sutampa su vietine.

Atnaujinti tik kodo kopiją, be testų:

```bash
make test-sync
```

PhpStorm tai daro automatiškai prieš kiekvieną PHPUnit paleidimą, žr. [IDE](10-kasdienis-darbas.md#testai-iš-phpstorm).

## C. E2e testai su Playwright

E2e testai rašo užsakymus ir klientus, todėl jie irgi vykdomi tik `ENV=test`. `make e2e` pats nukreipia į testinę aplinką.

Paruošimas (vieną kartą):

1. `env/common.env`: `SERVICES` pridėk `playwright`.
2. Aplinkos repozitorijoje: konfigūracija `config/playwright/playwright.config.cjs`, testai `tests/playwright/`. Setup abu katalogus prijungia tik skaitymui (`/e2e/config`, `/e2e/tests`), papildomo Compose failo nereikia.
3. `env/common.env`:

```dotenv
PLAYWRIGHT_COMMAND=npx playwright test --config=/e2e/config/playwright.config.cjs
```

`config/playwright/playwright.config.cjs` (testų katalogą, duomenų katalogą ir `BASE_URL` duoda setup):

```javascript
const path = require('node:path');
const { defineConfig } = require('@playwright/test');

const dataDirectory = process.env.PLAYWRIGHT_DATA_DIR;

module.exports = defineConfig({
  testDir: process.env.PLAYWRIGHT_TEST_DIR,
  outputDir: path.join(dataDirectory, 'test-results'),
  reporter: [
    ['list'],
    ['html', { outputFolder: path.join(dataDirectory, 'report'), open: 'never' }],
  ],
  use: {
    baseURL: process.env.BASE_URL,
    ignoreHTTPSErrors: true,
    trace: 'retain-on-failure',
  },
});
```

`ignoreHTTPSErrors: true` reikalingas, nes testinė aplinka naudoja vietinį sertifikatą. Rezultatai visada rašomi į testinės aplinkos duomenų katalogą.

Testo pavyzdys `tests/playwright/homepage.spec.cjs`:

```javascript
const { test, expect } = require('@playwright/test');

test('pagrindinis puslapis pasiekiamas', async ({ page }) => {
  const response = await page.goto('/');
  expect(response.status()).toBe(200);
});
```

```bash
make build
make test-prepare
make e2e
```

### Bendras testų framework'as (setup'o e2e paleidiklis)

Setup'o e2e paleidiklis leidžia projekto testus **tik per bendrą testų framework'ą** – atskirą repo, git submodulį
`tests/test-framework` (šalia `tests/playwright`). Paleidiklį duoda setup, projektas jo nekopijuoja: jį gauna projektas,
kuris **neturi savo `config/playwright/`** (arba jis tuščias) – tada setup prijungia `docker/runtime/e2e/` kaip
`/e2e/config`, o `PLAYWRIGHT_COMMAND` numatyta `sh /e2e/config/run-e2e.sh --server-ops-session`. Projektas su savo
`config/playwright/` failais (kaip aukščiau) naudoja juos – visas katalogas pakeičia setup'o.

Be framework'o sutarties failo `tests/test-framework/runner/contract.json` (`tf-runner/1`, setup galimybė
`test-framework-v2`) paleidimas atmetamas dar prieš Docker: „this project has no tests/test-framework (git submodule
update --init tests/test-framework); setup runs e2e only through the shared test framework“. Senasis
`tests/playwright/framework` nebeleidžiamas.

Projekte lieka tik tai, kas jo:

- `env/common.env`: `SERVICES` su `playwright`; `E2E_SHOP=<parduotuvės raktas>`, jei jis ne `PROJECT_NAME`;
- `tests/test-framework/` – framework'o submodulis;
- `tests/playwright/` – aplinkos repo laiko tik savo parduotuvės testus, todėl katalogo parduotuvės vardu nėra:

  ```text
  tests/playwright/
    shop.ts                parduotuvės nustatymai testų aplinkai (BO kelias, isolatedSentinels, isolatedModules),
                           eksportuoja default (arba E2E_SHOP vardu) ShopConfig
    tf.config.ts           projekto Playwright konfigūracija (ant framework'o kit/playwright.config.ts); be jos – kit'o
    tsconfig.json          kelias "@tf/*": ["../test-framework/*"]
    specs/**/*.spec.ts     projekto savi testai; framework'ą importuoja per @tf/* (pvz. @tf/kit/fixtures)
    package.json, package-lock.json   dotenv, mysql2 (ko reikalauja framework'o sutartis)
  ```

  Projekto testai – tik iš `specs/`: `ENV=test` paleidiklis juos leidžia kaip framework'o Playwright projektą
  `project` (`PROJECT_TEST_DIR`), tik skaitymui, su tais pačiais `grep` / `grep_invert` / `files` filtrais;
- `tests/mocks/<paslauga>/` – projekto imitatoriaus rinkiniai (žr. žemiau);
- `config/autotest/egress-allow.txt` (Server OPS jį skaito), `database/after-import/test/*.sql` (tik projekto: modulių išjungimas, raktai, `shop_url`), `config/after-load/test/*.php`. Projekte patikrų scriptų (`tests/autotest/`) nebėra – jas daro `make autotest-check`.

Kaip paleidžiama:

- framework'as prijungiamas tik skaitymui kaip `/e2e/framework` (Server OPS sesijoje – privalomas
  `E2E_FRAMEWORK_DIRECTORY`), darbinėje kopijoje šalia guli `playwright/` (projekto testai) ir `test-framework/`,
  todėl `@tf/*` keliai veikia kaip hoste; `.env` failai ir `fixtures/.auth` į kopiją nepatenka;
- konfigūracija – projekto `tests/playwright/tf.config.ts`, jei jis yra, kitaip framework'o `kit/playwright.config.ts`;
  vienetiniai vartai (unit gates), `run-target` ir ataskaitų reporteris imami iš sutarties; nežinomos versijos sutartis
  atmetama (išeities kodas 2);
- jei kit'o higienos vartai (`networkHygiene`, `mailSafety`) krenta tik dėl spec failų (bendrų rinkinių `core/`,
  `theme/`, `modules/`, `archetypes/` ar projekto `specs/`), sustabdomas ne visas paleidimas: tie failai išimami iš
  darbinės kopijos, vartai paleidžiami dar kartą, o likę testai vykdomi. Kiekvienas išimtas failas su pažeista taisykle
  parašomas išvestyje („left out of this run: …“) ir bendroje ataskaitoje (būsena `excluded`, su priežastimi). Kit'o
  failas, `shop.ts`, spec'ų pagalbinis failas ar kitokia vartų klaida (pvz. izoliacijos testai) paleidimą stabdo kaip
  anksčiau;
- vartų testams duodama po 120 s (lėtame ar apkrautame kompiuteryje Chromium startas viršydavo 30 s), o vartų
  ataskaita rašoma savo reporteriu (`gate-report.cjs`, `TF_GATE_JSON`), ne per `PLAYWRIGHT_JSON_OUTPUT_FILE`, kurį
  paveldėtų vartų testų vidiniai Playwright paleidimai;
- `make autotest-e2e` paleidimo leidimas (`tests/playwright/.autotest-run/<run id>`) galioja 120 s nuo Playwright
  konteinerio starto: `make e2e` atnaujina jo laiką prieš pat `docker compose run`, todėl ilgas `tf resolve` lėtame
  kompiuteryje jo nebepasendina. Leidimas lieka vienkartinis, skirtas tik tam paleidimui, ir atnaujinamas tik esamas
  taisyklingas failas (ne nuoroda);
- sėkmingai praėję vartai įsimenami pagal įvesčių SHA-256 (`$DATA/.gate-cache/`: režimas, node, Playwright, darbo
  kopija, paketai ir aplinka): vėlesnis paleidimas su tomis pačiomis įvestimis rašo `[gate-cache] hit <sha8>` ir vartų
  nebeleidžia (testų sesijos pakartotiniai paleidimai). Nepavykę vartai ar vartai, po kurių specas buvo praleistas,
  neįsimenami; `env="AUTOTEST_GATE_CACHE=off"` (arba `TF_SKIP_GATE_CACHE=1`) vartus paleidžia visada;
- `SHOP_CONFIG_DIR` visada `<work>/playwright` – ir STAGE/LIVE (`url=`) paleidimuose;
- `make autotest-e2e` sukuria bendrą paleidimo ataskaitą `.generated/test/data/playwright/report/` (`tf report`, hoste
  reikia `python3`). Nepavykus įrašyti rezultatų komanda grąžina klaidą. Kol vyksta testai arba rezultatų
  importas, kitas to paties projekto paleidimas atmetamas. Valdomas paleidimas atmeta `test.only`.
  Kūrėjo filtrams `area`, `module`, `asana`, `changed` ir `case` reikia `tf tags --project . select --json` palaikančios
  versijos. Keli skirtingi filtrai taikomi kartu. Tuščia atranka sustabdo komandą.
  Paruoštoje „PrestaShop“ sesijoje prieš ir po rinkinio tikrinami aktyvūs vežėjai bei atsiskaitymo nustatymai.
  Pasikeitus būsenai patikrink DB kopiją prieš tęsiant eilę.
  `make e2e cpus=N` leidžia vienam paleidimui nustatyti 1–64 CPU ribą;
- `make autotest-e2e report=add [args=...]` naujos ataskaitos nekuria, o paleidimą prideda prie esamos – pvz., po
  pataisymų iš naujo paleistus nepavykusius atvejus (`args='--grep "CHK-1\b|CHK-7\b"'`). Atvejis išlaiko savo id,
  naujas rezultatas tampa jo rezultatu, o ankstesnis su klaida ir priedais lieka atvejo istorijoje
  (`cases/<atvejis>/history/<n>/`). Taip galutinė ataskaita turi visą paleidimą ir sėkmingus pakartojimus, o santrauka
  rodo, kiek atvejų praėjo tik pakartojus. Be esamos ataskaitos, su `url=` arba su framework'u, kurio sutartyje nėra
  `report.rerun`, paleidimas sustabdomas prieš Docker. Be `report=add` kiekvienas paleidimas pradeda naują ataskaitą,
  kaip anksčiau;
- kūrėjo prisijungimų patikra (`.env`, `fixtures/.auth`) apima `tests/playwright` ir `tests/test-framework`; PHPUnit
  kopija `tests/test-framework/` praleidžia.

Projekto `E2E_STAGE_HOSTS` (`env/common.env`: bendri STAGE hostai, kuriuos paleidimas gali laikyti ne produkcija)
pasiekia Playwright konteinerį kiekviename režime – `make autotest-e2e`, Server OPS sesijoje ir `url=`.
`AUTOTEST_MAIL_CHECK_URL` ir `AUTOTEST_MAIL_CHECK_KEY` perduodami framework'ui, jei nustatyti (kūrėjo kompiuteryje – iš
aplinkos per `make autotest-prepare`, Server OPS – per `make e2e env=...`).

**Bendras testinės DB SQL** (setup'o `docker/database-profile/prestashop/after-import/test/`, vykdomas tik `ENV=test` po profilio saugių numatytųjų – ir `make test-prepare`, ir Server OPS sesijoje): parduotuvė įjungta, geolokacija išjungta, pirmo tinkamo FO kliento pavardė – atsitiktinis žymeklis, jo privalomi `gdpr` sutikimai (jei yra `gdpr` modulio lentelės), pirmo aktyvaus SuperAdmin `gauthenticator` kodas išvalytas (jei yra `gatoken` stulpelis), skaitymo vartotojas `autotest_gate`. Projektas šių SQL nebekopijuoja.

**`make autotest-check`** (be Docker, DB ir tinklo; `make test-prepare` jį paleidžia pirmą ir sustoja ties klaida):

1. nustatymai: `shop.ts` eksportuoja `E2E_SHOP`, nėra senų paleidiklio kopijų (`bin/autotest-*`) ir `PLAYWRIGHT_COMMAND`, `boPath` = `PS_ADMIN_DIR/`, šalia `shop.ts` nėra katalogo parduotuvės vardu, spec'ai neimportuoja reikšmių iš `@playwright/test`, yra `tests/test-framework/runner/contract.json` (kai `SERVICES` su `playwright`), `SERVICES` su `playwright`, joks commit'intas env failas nevardija `AUTOTEST_WORKERS` / `AUTOTEST_EGRESS_*`;
2. `config/autotest/egress-allow.txt` formatas (tos pačios taisyklės kaip framework'o `egressConfig`);
3. modulių peržiūra: kiekvienas modulis, kurį rinkinys (`database/data/dev`) palieka veikiantį, arba išjungtas after-import SQL, arba aprašytas `isolatedModules` (be rinkinio – pastaba);
4. after-import rezultatas: `ENV=test` after-import SQL (profilis, projekto `common/`, `test/`, visi `integrations/`) SQLite'e vykdomas ant lentelių, iš anksto užpildytų nesaugiomis reikšmėmis pagal pačius `shop.ts` žymeklius (ir rinkinio `shop_url`); po to kiekvienas žymeklis turi laikytis, išjungti moduliai – būti išjungti visose parduotuvėse (ir tik jie), kiekviena parduotuvė – atsakyti testiniu domenu. Projekto SQL, kurio SQLite negali įvykdyti, yra klaida.

Projektas su savo `config/playwright/` paleidikliu ar be `tests/playwright/shop.ts` nieko netikrina (pastaba).

`ENV=test` su `playwright` setup'as prideda `docker/docker/playwright/autotest.yml`: projekto tinklas tampa vidinis (išorės kelią turi tik nginx-proxy, per atskirą tinklą), o Playwright konteineris gauna `E2E_SHOP`, `AUTOTEST_SESSION`, Server OPS `AUTOTEST_WORKERS` / `AUTOTEST_EGRESS_*` ir `AUTOTEST_BO_PATH` (`PS_ADMIN_DIR`). Projekto `compose/test.yaml` jungiamas po jo.

```bash
make autotest-check                            # be Docker: nustatymai, egress, modulių peržiūra, after-import rezultatas
make test-prepare backup=/kelias/kopija.sql.gz # arba dump= / set=dev (pirma paleidžia autotest-check)
make autotest-prepare                          # tikrina aplinką, sukuria paskyras ir žymeklį
make autotest-e2e args=tests/sanity            # paleidimas; konteineriai tikrinami prieš ir po
make autotest-egress-probe                     # veikiančios aplinkos patikra be rašymo
```

Paskutinis `make autotest-prepare` žingsnis „pašildo“ parduotuvę (`/` ir BO prisijungimo puslapį). Jei ji atsako ne
2xx/3xx, prieš klaidą (exit 4) išspausdinama, ką parduotuvė pasakė: atsakymo išimties pranešimas ir paskutinės
ERROR/CRITICAL eilutės, kurias pašildymo metu gavo jos `var/logs` (sutrumpintos; slaptažodžiai ir į juos panašios
reikšmės pakeistos `[redacted]`).

Modulių skaitikliai pagal kliento adresą: visi Playwright worker'iai parduotuvę pasiekia iš vieno adreso, todėl modulio
ribojimas (pvz. neteisingų kuponų ar grąžinimo formų per valandą) per kelis run'us išsenka. ENV=test PrestaShop projekte
`make autotest-prepare` ir kiekvienas `make e2e` prieš run'ą php-fpm konteineryje ištrina katalogus
`var/cache/<env>/ratelimit/` (tik tikslų pavadinimą, vienu lygiu žemiau `var/cache`, nuorodomis nesekama) ir parašo,
ką išvalė; nepavykus – parašo ir tęsia. STAGE/LIVE nevalomi. DB laikomų skaitiklių tai neliečia: tokius ribojimus
atvejai laiko savo biudžete (test-framework modulio `guide.md`, `shares: ratelimit:<…>`).

Server OPS testų sesija ir STAGE/LIVE paleidimai (`make e2e url=`) naudoja tą patį `run-e2e.sh`. Scriptų patikros be tinklo: setup'o `tests/autotest/test-scripts.sh`.

#### Server OPS testų sesijoje (`session-autotest-v1`)

Sesijoje (`TEST_SESSION=on`) kviečiančiojo specai, jų konfigūracija ir parduotuvės kodas yra tik duomenų katalogai:
hoste jų kodas niekada nevykdomas, jis veikia tik apribotuose konteineriuose be kelio į išorę. Tokioje aplinkoje veikia
tas pats ciklas kaip kūrėjo kompiuteryje:

```bash
make autotest-prepare                      # sesijoje: faktai, naujos paskyros, „pašildymas“ projekto tinkle
make e2e json=1 container=<run> projects="candidate project project-alone" report=new files='…' grep='…'
make e2e json=1 container=<run> grep='CHK-1\b|CHK-7\b' report=add      # nepavykę atvejai dar kartą
make e2e json=1 container=<run> framework_content=/kelias/turinys report=new   # kito commit'o framework'o specai
make test kind=phpstan report=add          # kodo patikros ir ENV=test patikros į tą pačią ataskaitą
```

- **`make autotest-prepare`** sesijoje naudoja sesijos pavadinimus ir katalogus (`make autotest-context`): sesijos
  specus, patikimą framework'o kopiją (`E2E_FRAMEWORK_DIRECTORY`), `tf facts` skaito sesijos parduotuvės kodą
  (`TEST_APP_SOURCE`, ne `ENV=test` kopiją). npm žingsnio nėra (`make e2e-install` jau įdiegė). Su `TEST_HOST_ROUTE=off`
  (sesija ar serverio `ENV=test` be publikuoto porto) puslapiai „pašildomi“ projekto tinkle: `curl` php-fpm konteineryje
  į patvirtintą nginx-proxy adresą. Rezultatai (paskyros `autotest.env`, faktai, aplinkos patvirtinimas) laikomi
  `.generated/test/autotest/` (0700) – jo joks konteineris nemato rašymui; nepavykęs paruošimas senų rezultatų nepalieka.
  Sesijoje abi paskyros pasilieka rinkinio slaptažodį (`dev12345`, kaip jas palieka `after-import/test` SQL), o žymeklis
  gauna tą pačią formą (`Autotest` + 16 raidžių `a-p`): todėl ir paleidimas be paruošimo rezultatų (vėlesnis paruošimas
  sustojo ir juos išvalė) paskyras perskaito (`session-env.cjs`). Server OPS egress proxy (`setup.egress`) leidžiamas
  sesijos vidiniuose tinkluose (projekto ir edge – sesijoje abu vidiniai), į patvirtinimą neįrašomas; kūrėjo edge tinkle
  (ne vidiniame) ar kito projekto tinkle jis atmetamas.
- **`make e2e`** po `make autotest-prepare` sesijoje: pirmiausia patikrina, ar konteineriai tie patys, kuriuos
  patvirtino paruošimas (kitaip – „the ENV=test containers changed since make autotest-prepare … - run it again“; tada
  paruošimą reikia kartoti), tada patikimo framework'o `tf resolve` hoste parenka bendrus rinkinius pagal faktus, o
  `.generated/test/autotest/` prijungiamas tik skaitymui kaip `/e2e/prepared` (paskyros, faktai, `resolved.json`).
  Be paruošimo ir be naujų argumentų `make e2e` veikia kaip anksčiau (paskyros iš `session-env.cjs`).
- **`projects="…"`** – Playwright projektai (`--project` kiekvienam; vardai `a-z0-9_-`, ne daugiau 12, be pasikartojimų).
- **`shard=i/N`** – Playwright'o `--shard=i/N` (1 ≤ i ≤ N ≤ 64): rinkinys dalijamas į N dalių, kiekviena paleidžiama
  atskirai. Viena bendra ataskaita: pirmai daliai `report=new`, kitoms `report=add`; `json=1` `report.json` ir HTML
  ataskaita lieka tos dalies.
- **`report=new|add`** – bendra paleidimo ataskaita `.generated/test/data/playwright/report/` (`tf report`): `new`
  pradeda ją iš naujo, `add` prideda paleidimą (framework'as laiko ankstesnį atvejo rezultatą istorijoje). Su `json=1`
  Playwright HTML ataskaita tada rašoma į `data/playwright/html-report/` (ji išvalo savo katalogą). Be `report=` – kaip
  anksčiau.
- **`framework_content=<katalogas>`** – kito commit'o framework'o specų katalogai (`modules/`, `core/`, `theme/`,
  `mocks/`; tik katalogai ir paprasti failai – kitaip atmetama). Paleidimui sudaroma kopija
  `.generated/e2e/framework-view/`: patikimas framework'as, kurio šie katalogai pakeisti turinio katalogais; ji prijungiama
  tik skaitymui kaip `/e2e/framework`, o `runner/`, `kit/` ir `tf` lieka patikimo commit'o. `mocks/` pasiekia tik
  Playwright pusę: imitatorius toliau naudoja `make test-prepare` įkeltus rinkinius.
- Prieš kiekvieną hosto žingsnį kataloge, į kurį rašė konteineris (`data/playwright`, patikrų rezultatai), pašalinamos
  nuorodos (symlink'ai) ir specialūs failai, ir tik kai joks sesijos Playwright konteineris neveikia.
- **`make test kind=<rūšis> report=add`** sesijoje: hoste veikiančios patikros (`leaks`, `exposed-files`, `smarty`
  šablonų sąrašas, `deps-audit` lock failai) skaito sesijos parduotuvės kodą; `leaks` gauna laikiną jo Git indeksą ir
  niekada `TF_LEAKS_DENY` sąrašo; `exposed-files` – tik statinė dalis (niekas nepublikuota); PHPStan, Psalm ir php-lint
  veikia sesijos apribotoje `ENV=test` aplinkoje su `ENV=test` kopija, `config/<įrankis>/` tik skaitymui, ataskaitos
  `.generated/test/qa/`; `deps-audit` konteineris gauna sesijos apribojimus, composer – `--no-plugins`. `changed=`
  atmetamas (sesijos kodas be Git istorijos), kopija iš darbinio medžio neatnaujinama (`sync=0`), `kind=e2e` – tai
  sesijos `make e2e`.
- **Trūkstamas image'as**: `make up`, `make test-prepare` ir `make autotest-prepare` iškart sustoja ir nurodo
  `make build ENV=<aplinka>`, jei dabartinio fingerprint'o image'o šiame kompiuteryje nėra (pvz. po setup'o atnaujinimo).

### Išorės paslaugų imitatorius

`ENV=test` kopija niekur nesikreipia, todėl kodas, kuris kalbasi su išore (mokėjimo šliuzas, kurjerio lipdukas ar
siuntos sekimas, ERP, rinkodara), iki šiol buvo išjungiamas. Imitatorius leidžia jį testuoti nepakeistą: konteineris
`mock` ([WireMock](https://wiremock.org) 3) izoliuotame testų tinkle apsimeta tomis paslaugomis ir atsako taip, kaip
nurodo stub'ai ir testas. Jis aptarnauja **visą `ENV=test`**: PHP (php-fpm), cron, after-load scriptus ir testus.

Imitatorius **visada veikia `ENV=test`** ir atsako už visus rinkinius. Išjungti galima tik nustatymu `MOCKS=off`
(`env/common.env` arba `env/test.env`): tada nėra nei `mock` konteinerio, nei CA, nei `AUTOTEST_MOCK_*`, o framework'o
imitatoriaus testai praleidžiami.

**Image'as** kuriamas kartu su kitais: `make build` (ir `make setup`) `ENV=local` sukuria ir `mock` image'ą, kurį `ENV=test`
paleidžia nekurdamas (`ENV=test` naudoja `ENV=local` image'us). `ENV=local` jis tik kuriamas, niekada nepaleidžiamas
(`build_only` profilis). Jei image'o nėra, `make test-prepare` sustoja prieš paleidimą ir pasako: `make build`.

**Stub'ų rinkiniai** – du sluoksniai (setup'as savų rinkinių neturi, tik mechanizmą):

1. **bendri** – testų framework'o `mocks/<paslauga>/` (`app/tests/test-framework`), bet tik tie, kuriuos projektas
   išvardija `tests/project.json` `"mocks"` (`{"schema": 1, "mocks": ["everypay", ...], "seeds": [...]}`); nežinomas
   vardas – klaida, „įkelti viską" nėra;
2. **projekto** – visi `tests/mocks/<paslauga>/` aplinkos repo (`MOCKS_DIRECTORY` keičia kelią): projekto savi
   rinkiniai arba jo duomenys bendram rinkiniui.

`make mock-status ENV=test` rodo sluoksnius ir kiekvieno rinkinio kilmę (`shared`, `project`, `shared+project`).
Bendri seed'ai (`tests/project.json` `"seeds"`: `core` – framework'o `core/seed/*.sql`, PrestaShop branduolio
nustatymai, kurių reikia kiekvienam projektui; kitas vardas – modulis, `modules/<modulis>/seed/*.sql`) vykdomi
`ENV=test` po `integrations/` ir prieš projekto `test/` scriptus: pirma `core`, po jo moduliai manifesto tvarka;
taisyklės – framework'o `docs/06-mocks-and-seeds.md`.

```text
<paslauga>/
  hosts.txt            perimami vardai, po vieną eilutėje (HTTPS 443), pvz. igw-demo.every-pay.com
  mappings/*.json      WireMock stub'ai, vienas elgesys – vienas failas, kiekvienas su "name"
  __files/<paslauga>/… atsakymų failai, per dideli stub'ui (lipduko PDF, XML), neprivaloma
```

Tas pats vardas abiejose vietose – sujungiama, **projektas laimi**:

- projekto `hosts.txt` vardai pridedami prie bendro rinkinio;
- kiekvieno bendro stub'o `priority` padidinamas 1000. Stub'o savas `priority` (1–999, numatyta 5) tvarką rinkinio
  viduje išlaiko, bet bet kuris projekto stub'as visada laimi prieš bendrą stub'ą tai pačiai užklausai (WireMock:
  mažesnis skaičius – aukštesnis prioritetas). Pvz. bendras numatytasis (5) tampa 1005, bendro scenarijaus atsakymas
  (1) – 1001, projekto (5) lieka 5. Projekto stub'as, pakeičiantis bendrą sėkmės atsakymą, turi
  `"requiredScenarioState": "Started"`, kad bendri klaidų scenarijai veiktų;
- projekto `__files` failas pakeičia to paties vardo bendrą failą.

Prieš startą setup tikrina: kiekvienas rinkinio katalogas (vardas – mažosios raidės, skaitmenys, `-`) turi `hosts.txt`
(projekto katalogas bendram rinkiniui gali palikti jį tuščią), kiekviena paslauga – bent vieną vardą (tikrą, ne IP, ne
`.local` / `.internal`) ir bent vieną stub'ą, dvi paslaugos neturi to paties vardo, stub'ai – galiojantis JSON, `priority`
1–999, `id` nesikartoja, **be `proxyBaseUrl` ir webhook'ų** (imitatorius pats niekur nesikreipia), be nuorodų,
skirtingų paslaugų `__files` nesikerta, dydžiai riboti. Klaida – niekas nestartuoja.

**Kaip rašyti rinkinį.**

- Pirma perskaityk modulio kodą: kokius adresus, metodus, autentifikaciją ir laukus jis tikrai naudoja ir ką daro su
  kiekvienu atsakymu. Aprašyk tai, ne visą viešą API.
- Stub'as tikrina, ką modulis privalo siųsti (kelią, metodą, Basic auth su testiniais prisijungimais, privalomus JSON
  laukus). Neatitikusi užklausa tampa „neatpažinta“ – taip išryškėja neteisingi prisijungimai ar trūkstamas laukas.
- Elgesiai, tarp kurių testas perjungia, yra vieno scenarijaus, pavadinto paslaugos vardu, būsenos
  (`"scenarioName": "everypay"`): numatytasis elgesys – be scenarijaus (`priority` 5), kiekviena alternatyva su
  `"requiredScenarioState"` ir aukštesniu prioritetu (1). Vieno žingsnio pokytis – `"newScenarioState"` (pvz. laukiama
  → apmokėta po pirmo užklausimo).
- Atsakymo šablonai (`"transformers": ["response-template"]`) atkartoja užklausos reikšmes:
  `{{jsonPath request.body '$.order_reference'}}`, `{{request.pathSegments.[3]}}`, `{{request.query.x}}`;
  `{{#assign 'ref'}}…{{/assign}}` – sugeneruota reikšmė kelis kartus tame pačiame atsakyme. Sąrašo reikšmei prieš
  `contains` reikia `join`.
- Talpinamas puslapis (mokėjimo forma, lipduko atsisiuntimas) – stub'as, grąžinantis HTML su pastoviais `id`, kuriuos
  testas spaudžia.
- Serverio pranešimus (callback, webhook), kuriuos siunčia tikra paslauga, siunčia **testas** (jis sprendžia jų tvarką,
  gali kartoti ar suklastoti) į adresą, kurį parduotuvė davė paslaugai (jį randa užklausų žurnale).
- Jokių tikrų duomenų: tik pavyzdinės reikšmės, jokių įrašytų klientų duomenų ir tikrų raktų.
- Projekto testinės DB SQL (`database/after-import/test/`) nukreipia modulį į stub'us: testinis režimas, prisijungimai,
  kurių stub'ai tikisi, ir adresas, jei modulis leidžia jį nustatyti.

**setup'o rinkiniai:**

| Paslauga | Vardai | Scenarijaus būsenos | Modulis ir testiniai duomenys |
|---|---|---|---|
| `everypay` | `igw-demo.every-pay.com` | `Started` (apmokėta), `failed`, `pending-then-settled`, `amount-mismatch`, `gateway-error`, `gateway-timeout`, `refund-refused` | `paymentmodule`: `PAYMENTMODULE_TEST_*` – `autotest-everypay` / `autotest-everypay-secret`, apdorojimo paskyra `autotest-account`, live režimas išjungtas, `PAYMENTMODULE_BASE_URL_TEST` = `https://igw-demo.every-pay.com` |

**Kaip veikia.**

- `mock` jungiasi prie projekto tinklo, o kiekvienas vardas tampa jo tinklo vardu: PHP, cron ir naršyklė tą adresą
  randa imitatoriuje. HTTPS – 443, HTTP ir administravimo API – 8080 (`http://mock:8080/__admin`).
- Sertifikatas: kiekvienas `make test-prepare` sukuria vienkartinį CA, juo pasirašo sertifikatą visiems vardams ir CA
  raktą ištrina. CA pasitiki **tik `ENV=test` PHP** (php-fpm ir cron: `curl.cainfo`, `openssl.cafile`, `SSL_CERT_FILE`,
  `CURL_CA_BUNDLE` rodo į CA ir įprastą rinkinį). Modulis su savo įdėtu sertifikatų rinkiniu jo nepriims – tada jį
  reikia nukreipti nustatymu (testinės DB SQL), kaip EveryPay.
- Tinklas be išėjimo: su imitatoriumi projekto tinklas visada vidinis (kaip setup'o e2e paleidiklio), kad tikras
  host'as niekada neatsakytų vietoj stub'o.
- Playwright gauna `AUTOTEST_MOCK_ADMIN=mock:8080`, `AUTOTEST_MOCK_CA=/e2e/mock-ca/ca.pem`, `AUTOTEST_MOCK_HOSTS`
  (vardai per kablelį), `AUTOTEST_MOCK_SERVICES` (įkelti rinkiniai per kablelį – be jo framework'o imitatoriaus testai
  praleidžiami) ir `AUTOTEST_MOCK_ADDRESSES` – patvirtintą `mock` konteinerio adresą: `make autotest-prepare`
  jį ima iš konteinerių patikros (ir `make autotest-e2e` lygina prieš ir po paleidimo), sesijoje `session-env.cjs`
  patikrina, kad kiekvienas imituojamas vardas veda būtent į jį. Framework'as per juos nustato scenarijus
  (`mock.setScenario`), tikrina gautas užklausas (`mock.expectCall`) ir leidžia naršyklei pasiekti tik tuos vardus ir
  tik tuo adresu; jo `mock` fixture testą nutraukia, jei imitatorius gavo neatpažintą užklausą.
- Po `make e2e` setup nuskaito užklausas, kurioms neatsirado stub'o (netikėtas išorinis kreipinys), į
  `.generated/test/results/mock-unmatched.json` (ir šalia Playwright rezultatų) ir parašo eilutę
  `mock: N unmatched outside requests …`. Paleidimo rezultatas lieka testų.

```bash
make mock-status ENV=test   # rinkiniai, paslaugos, vardai, stub'ų skaičius, kiek neatpažintų užklausų
make mock-reset ENV=test    # stub'ai iš failų, scenarijai iš pradžių, užklausų žurnalas tuščias
```

Pakeisti stub'ai ar vardai įsigalioja kitą kartą startuojant `ENV=test` (konteineris atkuriamas pats). Server OPS
sesijoje projekto rinkiniai imami iš patikimo aplinkos repo commit'o.

### Specų priklausomybės (`make e2e-install`)

Jei `tests/playwright/` (gali būti git submodulis) turi `package.json` ir `package-lock.json` (pvz. TypeScript projektas su savo pagalbinėmis bibliotekomis), `make e2e-install` (iš `ENV=local`) nukopijuoja `package.json`, `package-lock.json` ir `.npmrc` (symlink'ai atmetami) į `.generated/e2e/` ir vienkartiniame Playwright konteineryje ten paleidžia `npm ci --ignore-scripts`. Kartojama tik pasikeitus kuriam nors iš tų trijų failų (ar `PLAYWRIGHT_VERSION`): žymė `.generated/e2e/.setup-e2e-install`. Kiekvienas paleidimas `.generated/e2e/node_modules` mato tik skaitymui kaip `/e2e/tests/node_modules` – tai, kas yra `tests/playwright/node_modules`, niekada neįkeliama. Projekto `@playwright/test`, `playwright` ir `playwright-core` po diegimo pašalinami – visada naudojamas image'o `@playwright/test` (jis atitinka image'o naršykles). Patys testų paleidimai specus ir konfigūraciją toliau mato tik skaitymui; Playwright konteineris veikia kaip paleidęs vartotojas, su `PLAYWRIGHT_MEMORY` (2g) ir `PLAYWRIGHT_CPUS` (2) ribomis, ne daugiau 1024 procesų, be capabilities ir su `no-new-privileges`.

### Atranka ir JSON ataskaita

```bash
make e2e grep='@cart' grep_invert='@slow' files='cart.spec.ts checkout/pay.spec.ts:12' json=1
```

`grep`/`grep_invert` – Playwright `--grep`/`--grep-invert` (reguliarioji išraiška pavadinimui su tagais), `files` – specų filtrai (`FAILAS[:EILUTĖ]`, be `..`). Jie pridedami prie `PLAYWRIGHT_COMMAND` (todėl komanda turi baigtis `playwright test …`; per `npm run` – su `--` gale). `json=1` reporterius pakeičia į `list,html,json`: `data/playwright/report.json` šalia HTML ataskaitos `data/playwright/report/`. `storage_states='admin=/kelias/state.json'` kiekvieną failą prijungia tik skaitymui kaip `/e2e/auth/<rolė>.json` (`E2E_STORAGE_STATE_ADMIN`, visi – JSON `E2E_STORAGE_STATES`). `container=VARDAS` – konteinerio vardas (kad kviečiantysis galėtų jį sustabdyti). Be šių parametrų `make e2e` veikia kaip anksčiau.

### Prieš tikrą adresą (STAGE / LIVE)

```bash
make e2e url=https://stage.example.com grep='@stage' json=1 data=/kelias/rezultatams
```

Tas pats Playwright image'as, specai ir konfigūracija, bet `BASE_URL` – nurodytas adresas, konteineris Docker numatytame `bridge` tinkle (jokio projekto tinklo), šios paskyros vardu, `E2E_EXTERNAL=1`. Paleidžiama iš `ENV=local` (ne `ENV=test`). `data=` – rezultatų katalogas (numatyta – aplinkos `data/playwright`). Kurie testai tinka STAGE ar LIVE, sprendžia kviečiantysis (setup-server tai daro tagais `@stage`, `@stage-write`, `@live`, `@deploy`). Setup'o paleidiklis `stage.*` hostą laiko STAGE, kitą – LIVE; kitus STAGE hostus nurodo `E2E_STAGE_HOSTS` (pvz. `*.hosting.example`).

Naršyklė kreipiasi į `https://<testinis domenas>` (`BASE_URL`) projekto tinkle. Ataskaita: `app/.generated/test/data/playwright/report/index.html`, nepavykusių testų medžiaga – `…/playwright/test-results`. Konkretus testas: `make e2e cmd='npx playwright test --config=/e2e/config/playwright.config.cjs --grep checkout'` (perduodama visa komanda, todėl nepamiršk `--config`). Konfigūracija: [Playwright](https://playwright.dev/docs/test-configuration).

### Visos patikrų rūšys viena komanda (`make test kind=`)

Bendras testų framework'as (`tests/test-framework`, jo `docs/08-check-kinds.md`) turi 14 patikrų rūšių. Kiekviena
paleidžiama ta pačia komanda, o rezultatas patenka į bendrą paleidimo ataskaitą (ta pati, kurią rašo
`make autotest-e2e`: `.generated/test/data/playwright/report/index.html`):

```bash
make test kind=leaks                          # paslaptys ir kitų klientų vardai kode
make test kind=smarty module=prcheckout       # modulio .tpl kompiliuojami parduotuvės Smarty
make test kind=phpunit case=testTotal report=add   # pridėti prie jau esamos ataskaitos
```

- Rūšys: `e2e`, `unit-ts`, `phpunit`, `phpstan`, `psalm-taint`, `deps-audit`, `exposed-files`, `leaks`, `smarty`,
  `php-compat`, `secrets`, `duplicates`, `migrations`, `integrity`.
- Atrankos argumentai visoms rūšims reiškia tą patį: `area=`, `module=`, `asana=`, `changed=<bazė>`, `suite=`, `case=`.
  Kūrėjo E2E atvejį parink pagal tikslų ID, pvz., `make test kind=e2e 'case=core.fo.login#LOG-1'`.
  OPS sesijoje E2E naudoja `make e2e`. Perduok atrinktas vietas per `files`, tikrink planą ir įvykdytus ID.
  Patikrink ir paskutinį bandymą, ir bendrą ataskaitos sprendimą. Ankstesnė klaida gali likti po sėkmingo papildymo.
  Viso projekto „PHPStan“ bei „Psalm“ paleidimai įtraukia esamus priimtų radinių failus. Atnaujink „Psalm“
  atvaizdą, kad filtruojant būtų matomas tikrasis analizės baigties kodas.
  Jei rūšis argumento nepalaiko, komanda sustoja ir išvardija, ką palaiko.
- `secrets` ir `duplicates` skaito Git istoriją, todėl testų sesijoje atmetamos. Aprašytos žemiau
  ([secrets ir duplicates](#secrets-ir-duplicates)).
- `report=add` prideda rezultatą prie esamos ataskaitos; be jo pradedama nauja ataskaita.
- `sync=0` (phpunit, smarty): ENV=test kopija neatnaujinama iš darbinio medžio.
- `ENV=test` PHPStan, Psalm ir php-lint (testų sesijoje) `config/<įrankis>/` mato tik skaitymui, o Psalm ir php-lint
  ataskaitas rašo į `.generated/test/qa/<įrankis>/` (kitose aplinkose – kaip anksčiau, `.generated/<įrankis>/`).
- Leidžiamų radinių sąrašai yra `config/security/`: `exposed-allow.txt`, `leaks-allow.txt`, `audit-allow.txt`. Formatas:
  `[taisyklė:]kelias  # priežastis`. Įrašas be priežasties patikrą sustabdo.
- `leaks` kitų klientų vardų sąrašą skaito iš failo, kurį nurodo `TF_LEAKS_DENY`. Sąrašas niekada necommit'inamas.
- PHPStan, Psalm ir php-lint konteineris įjungiamas tam paleidimui, jei `SERVICES` jo neturi.

#### secrets ir duplicates

```bash
make test kind=secrets                        # gitleaks per VISĄ parduotuvės ir aplinkos repozitorijos istoriją
make test kind=duplicates changed=origin/master   # nauji klonai, kurių nebuvo bazinėje šakoje (jscpd)
```

| Rūšis | Ką daro | Atranka | Laikas |
|---|---|---|---|
| `secrets` | gitleaks (`GITLEAKS_VERSION`, host binaris arba image) per visą istoriją, visada su `--redact`: radinyje failas, eilutė, taisyklė ir commit'as, niekada ne paslaptis. Reikia pilno klono (negilų atmeta). Konfigūracija: `config/gitleaks/gitleaks.toml`, kitaip setup'o numatytoji. Istorijai papildomai išimami `admin*/themes/default/`, PrestaShop native moduliai ir `tests/`. Baseline: aplinkos repozitorijoje, niekada ne parduotuvėje (jos medis keliauja į LIVE): `config/gitleaks/shop.gitleaksignore` (parduotuvės istorijai) ir `config/gitleaks/app.gitleaksignore` (aplinkos repozitorijos), tik fingerprint'ai `<commit>:<failas>:<taisyklė>:<eilutė>`, kiekvienas su priežastimi komentare virš jo. `.gitleaksignore` repozitorijos šaknyje – klaida (`placement`): eilutes perkelk ir failą ištrink. Krenta nuo radinio, kurio baseline neturi; vienas case kiekvienam radiniui. | nepriima nei `module=`, nei `changed=` | Anodas ~100-170 s, Think2 ~18 min: naktiniam ar rankiniam paleidimui |
| `duplicates` | jscpd (`JSCPD_VERSION`, setup'o `.tools/jscpd`, atsisiunčia `make git-hooks`) lygina savą kodą su bazine revizija (`--baseline-from-ref`), krenta tik nuo naujo klono; vienas case kiekvienam naujam klonui. Visada su `changed=<bazė>`: be jo paleidimas atmetamas, nes visas projektas niekada nevertinamas. Apimtis: `config/jscpd/scope.txt` (formatas kaip `config/semgrep/scope.txt`), numatytoji: `override`, `modules/pr*` be `productcomments`, `prettyurls`, `preventcountdown`, ir projekto tema. Visada ignoruojama: vendor, node_modules, mails, lib/libs, `*.min.*`, translations, dist, build, cache. Ataskaitos: `.generated/jscpd/`. | tik `changed=` (privalomas) | Anodas ~72 s, ~2,2 GB RAM |

Secrets ataskaitos (redagoti gitleaks JSON) rašomos į `.generated/gitleaks/`. Kas paleidžia šias rūšis (per PR,
naktį ar prieš deploy), dar nenuspręsta.

## D. PHPStan

PHPStan analizuoja kodą ir nieko nekeičia, todėl jis vykdomas įprastoje aplinkoje.

1. `SERVICES` pridėk `php-phpstan`.
2. Sukurk aplinkos repozitorijoje katalogą `config/phpstan/` (konteineryje `/tmp/phpstan/config/`). Jei jame nėra `phpstan.neon`, pirmas `make phpstan` įrašo numatytąjį (`level: 6`; visi `modules/` ir `override/`, be `vendor/`, `node_modules/`, `_dev/`, `tests/`, `translations/`; branduolys `classes/` ir `controllers/` tik skaitomas, apie jį nepranešama), toliau failas tavo. Netikrinamas tik PrestaShop branduolys: ir trečiųjų šalių, ir `ps_*` moduliai tikrinami.
3. Baseline'ui `env/common.env`: `PHPSTAN_BASELINE_FILE=/tmp/phpstan/config/baseline.neon` (numatytoji reikšmė tuščia, be jos `make phpstan-baseline` sustoja). Failas atsiras `config/phpstan/baseline.neon`.

Prieš pirmą baseline sukurk tuščią `config/phpstan/baseline.neon`, nes `includes` reikalauja esamo failo:

```neon
parameters:
	ignoreErrors: []
```

`config/phpstan/phpstan.neon`, kai laikinai tikrini tik vieną modulį (pvz. jį taisydamas; projekto konfigūracija lieka visa):

```neon
includes:
    - baseline.neon

parameters:
    level: 6
    paths:
        - /var/www/html/modules/supplierimport
    tmpDir: /tmp/phpstan/cache
    excludePaths:
        analyse:
            - /var/www/html/modules/supplierimport/vendor
```

```bash
make build
make phpstan
make phpstan cmd='dir-analysis DIR=modules/supplierimport'
```

JSON ataskaita rašoma į `data/phpstan/report.json`. Kitos užduotys: `report-raw`, `report-html`, `git-analysis BASE_BRANCH=origin/master`.

**Baseline** – sutartas senų klaidų sąrašas, kad matytum tik naujas:

```bash
make phpstan-baseline
git diff -- config/phpstan/baseline.neon
git add config/phpstan/baseline.neon
```

Baseline yra ne pataisymas: peržiūrėk skirtumą prieš commit'indamas. Nustatymai: [PHPStan](https://phpstan.org/config-reference).

### PHPStan prieš kitą PrestaShop versiją (`ps=`)

Prieš PrestaShop atnaujinimą: ta pati projekto `config/phpstan/phpstan.neon` (`paths`, `bootstrapFiles`,
`scanDirectories`, baseline), bet branduolys – kitos versijos. Randa kvietimus į branduolio klases ir metodus, kurių
tikslinė versija nebeturi arba kurių parašas pasikeitė (`method.notFound`, `staticMethod.notFound`, `class.notFound`,
`arguments.count`, `argument.type` ir kt.). Įprastas `make phpstan` nesikeičia.

```bash
make phpstan ps=9.0.2                                          # visa phpstan.neon prieš PrestaShop 9.0.2
make phpstan ps=9.0.2 cmd='prestashop LIMIT=1000'              # konsolėje daugiau klaidų (numatyta 200)
make phpstan ps=8.2.3 cmd='dir-analysis DIR=modules/prexample' # vienas modulis
```

Kaip veikia: setup pastato PHPStan image'ą, kurio `/var/www/html` – tikslinė versija (1.7 ir naujesnės – iš oficialaus
`prestashop/prestashop:<versija>` image'o, kaip `PS_RELEASE=on`; 1.6 – GitHub release zip). Image'as kuriamas vieną
kartą kiekvienai versijai ir lieka Docker cache (pirmas paleidimas parsisiunčia ~600 MB). Ant jo tik skaitymui
prijungiami parduotuvės `modules/`, `override/` ir `themes/`, todėl kiekvienas `/var/www/html/...` kelias
`phpstan.neon` rodo į tikslinės versijos branduolį, o projekto kodas lieka savas. Tinklo ir DB nereikia;
`_PS_ROOT_DIR_=/var/www/html`, todėl veikia ir `prestashop/php-dev-tools` PHPStan bootstrap'as.

Ataskaita: `data/phpstan/prestashop-<versija>/report.json` ir `report.html` (ten pat to paleidimo PHPStan cache ir
sugeneruota `phpstan.neon`, kuri įtraukia tavąją). Konsolėje – pirmos klaidos ir suvestinė; išėjimo kodas ne 0, kai
klaidų yra. Ką atnešė versija, matyti palyginus su įprastu `make phpstan` (`data/phpstan/report.json`): naujos klaidos
`ps=` ataskaitoje.

**Ribos:**

- Analizuojama tik tai, kas `paths`. Kad PHPStan tikrintų override'ų parašus prieš naująjį `*Core`, `override/` turi
  būti `paths`. Kad PrestaShop 9 nebeleidžia perrašyti tam tikrų dalių (Symfony valdikliai), PHPStan nemato.
- Tiesioginiai parduotuvės branduolio pakeitimai (redaguoti `classes/` failai, `config/defines_custom.inc.php`)
  `ps=` paleidime nebegalioja: juos naudojantis kodas rodomas kaip klaida. Tai ir yra radinys prieš atnaujinimą,
  todėl net su ta pačia versija (`ps=<dabartinė>`) rezultatas gali skirtis nuo įprasto `make phpstan`.
- Moduliai – parduotuvės versijos, ne tos, kurias atneštų tikslinė versija (native modulius atnaujinimas keičia
  atskirai). Modulis, kurio tikslinė distribucija nebeturi, analizuojamas iš parduotuvės kaip buvęs.
- Iš parduotuvės prijungiami tik `modules/`, `override/` ir `themes/`. Kito projekto kodo (pervadintas admin katalogas,
  savi failai šaknyje) tikslinėje versijoje nėra: tokį kelią `paths` PHPStan atmes kaip neegzistuojantį, jį tikrink
  įprastu `make phpstan`.
- Baseline sudarytas dabartinei versijai: jo įrašai slepia tas pačias klaidas ir tikslinėje versijoje, o įrašai, kurių
  ji nebeatitinka, `ps=` paleidimo nestabdo (`reportUnmatchedIgnoredErrors: false`).
- PHPStan veikia `PHP_PHPSTAN_VERSION` PHP (8.1). Jei projekto `bootstrapFiles` įkelia tikslinės versijos
  `vendor/autoload.php`, o ji reikalauja naujesnio PHP, bootstrap'as nepavyks.
- Analizė statinė: dinaminiai kvietimai, hook'ai pagal vardą, Smarty šablonai, `Configuration` raktai ir DB schema
  nepatikrinami.
- Vieta diske: kiekvienos versijos image'as (~1 GB) ir oficialus `prestashop/prestashop:<versija>`. Nenaudojamus
  setup'o image'us šalina `make image-prune apply=1` (kitas `ps=` pastatys iš naujo), oficialų – `docker image rm`.

## D1. PHP sintaksė ir suderinamumas (`php-lint`)

`make php-lint` tikrina, ar projekto PHP kodas veiks tam tikroje PHP versijoje. Dvi patikros:

- `php -l` su tos versijos PHP (oficialus `php:<x.y>-cli-alpine`, `short_open_tag` išjungtas kaip setup'o php-fpm):
  sintaksės klaidos ir kompiliavimo metu matomi pasenimai (`Deprecated`).
- [PHPCompatibility](https://github.com/PHPCompatibility/PHPCompatibility) (PHP_CodeSniffer standartas) su
  `testVersion=<x.y>`: toje versijoje pašalintos funkcijos, plėtiniai ir sintaksė (klaida) ir pasenusios (įspėjimas),
  pvz. `each()`, `create_function()`, `mysql_*`, neprivalomas parametras prieš privalomą, `${x}` eilutėse.

Numatyta versija – projekto `PHP_VERSION`; `php=8.4` tikrina kitai (prieš PHP atnaujinimą). Kodas nekeičiamas, todėl
vykdoma įprastoje aplinkoje; konteineriai be tinklo, parduotuvė – tik skaitymui.

1. `SERVICES` pridėk `php-lint`.
2. Jei reikia savo apimties ar išimčių, sukurk `config/php-lint/`. Vietinis `make php-lint` į šį katalogą
   įrašo trūkstamus `scope.txt` ir `baseline.json`. Be katalogo patikra naudoja konteinerio numatytąsias reikšmes.
3. `make php-lint`.

OPS TEST aplinkoje `php-lint`, PHPStan, Psalm, Semgrep ir PHP CS Fixer projekto nustatymus tik skaito.
Kiekvienam trūkstamam failui įrankis pritaiko savo numatytąsias reikšmes. Pavyzdžiui, jei pateiktas tik
`scope.txt`, tikrinama projekto pasirinkta apimtis be iš anksto priimtų radinių. Atnaujinus `setup`
perkurk pakeistų įrankių konteinerių atvaizdus. Projektų saugyklose kopijuoti numatytųjų failų nereikia.

```bash
make php-lint                                       # PHP_VERSION; ataskaita .generated/php-lint/
make php-lint php=8.4                               # prieš atnaujinimą į PHP 8.4
make php-lint paths="modules/prexample override"    # tik šie keliai (pvz. pre-commit'ui)
make php-lint-baseline                              # priimti PHP_VERSION radinius į config/php-lint/baseline.json
make php-lint-baseline php=8.4                      # ... arba php=8.4 radinius
```

**Apimtis** – `config/php-lint/scope.txt`, kaip [Semgrep](#d3-semgrep-greitos-saugumo-taisyklės): keliai nuo
parduotuvės šaknies (shell glob), `!` eilutės – išimtys bet kuriame lygyje, išimties katalogas neapeinamas. Numatyta:

```text
override
modules
themes/*
!vendor
!node_modules
!_dev
!tests
```

Tikrinami `.php` failai. Apimtis – viskas, išskyrus PrestaShop branduolį: visi moduliai (ir trečiųjų šalių, ir
PrestaShop `ps_*`), `override/`, temos. Branduolys ir `vendor/` netikrinami.

**Ataskaita** – aplinkos repozitorijos `.generated/php-lint/` (ne Git): `php-lint-<x.y>.txt` (nauji, priimti be
priežasties, įspėjimai, nebesantys), `php-lint-<x.y>.json` (visi radiniai), `syntax-<x.y>.txt` (`php -l` išvestis),
`phpcompat-<x.y>.json` (phpcs JSON), `targets.txt`. `make php-lint` baigiasi klaida, kai randa naują klaidą
(sintaksės klaida ar toje versijoje pašalinta galimybė) arba baseline turi tos versijos įrašą be priežasties.
Įspėjimai (pasenusios galimybės) tik išvardijami: konsolėje pirmi 50, faile – visi.

**Baseline su priežastimis** – `config/php-lint/baseline.json`, įrašai pagal PHP versiją:

```json
{
    "about": "...",
    "accepted": [
        {
            "php": "8.4",
            "check": "PHPCompatibility",
            "rule": "PHPCompatibility.FunctionUse.RemovedFunctions.eachDeprecatedRemoved",
            "path": "modules/prexample/lib/Legacy.php",
            "message": "Function each() is deprecated since PHP 7.2 and removed since PHP 8.0; Use a foreach loop or ArrayIterator instead",
            "reason": "kodas niekada nevykdomas su PHP 8: pakeičiamas užduotyje prieš atnaujinimą"
        }
    ]
}
```

Įrašas atitinka radinį pagal PHP versiją, patikrą (`php -l` ar `PHPCompatibility`), taisyklę, failą ir pranešimą (ne
eilutę), todėl kodo poslinkis jo nesugadina. `make php-lint-baseline [php=x.y]` perrašo tik tos versijos įrašus iš
pilno paleidimo, kiekvienam palieka jo priežastį, naujas gauna `TODO`; kitų versijų įrašai lieka. Kol yra `TODO` ar
tuščia priežastis, `make php-lint` tai versijai baigiasi klaida.

**Ribos:** `php -l` tikrina tik sintaksę ir kompiliavimą (nežinomos klasės, metodai ir tipai – PHPStan);
PHPCompatibility – statinė analizė: dinaminių kvietimų ir polyfill'ų nemato; `vendor/` neįtraukti (trečiųjų šalių
paketų suderinamumą spręsk jų versijomis); PHPCompatibility 10 dar alpha, bet tik ji tikrina PHP 8.x pakeitimus.

## D2. Psalm: taint analizė (saugumas)

[Psalm](https://psalm.dev/docs/security_analysis/) seka vartotojo įvestį (`Tools::getValue`, `$_GET`, `$_POST`,
`$_COOKIE`, ...) iki pavojingos vietos: SQL užklausos (`TaintedSql`), HTML išvesties (`TaintedHtml`, XSS), header'io ar
redirect'o (`TaintedHeader`), failo kelio ar URL (`TaintedFile`, `TaintedSSRF`), shell komandos (`TaintedShell`),
`include` (`TaintedInclude`) ir kt. PHPStan tikrina tipus, Psalm – ar įvestis pasiekia pavojingą vietą be išvalymo. Kodas
nekeičiamas, todėl vykdoma įprastoje aplinkoje.

1. `SERVICES` pridėk `php-psalm`.
2. Jei reikia savo nustatymų ar išimčių, sukurk `config/psalm/`. Vietinis `make psalm` į šį katalogą įrašo
   trūkstamus `psalm.xml` ir `baseline.xml`. Be katalogo veikia numatytieji nustatymai.
3. `make build`, tada `make psalm`.

```bash
make psalm                              # visas psalm.xml projectFiles, ataskaita .generated/psalm/
make psalm cmd='taint THREADS=2'        # daugiau gijų (numatyta 1: daugiau gijų – daugiau atminties, ne greičiau)
make psalm cmd=graph                    # .generated/psalm/taint-graph.dot (Graphviz) – visų srautų grafas
make psalm-baseline                     # priimti dabartinius radinius į config/psalm/baseline.xml
```

Ataskaitos: aplinkos repozitorijos `.generated/psalm/taint-report.json` ir `taint-report.txt` (ne Git), ten pat ir Psalm
cache. `make psalm` baigiasi klaida, kai randa naują srautą (jo nėra baseline) arba baseline turi įrašą be priežasties.
Kodas analizuojamas projekto `PHP_VERSION` versijai (`--php-version`); pats Psalm veikia savo PHP (`PSALM_PHP_VERSION`),
todėl vienas image'as tinka visiems projektams.

**Ką analizuoja.** `psalm.xml` keliai – nuo parduotuvės šaknies. `projectFiles` – tavo kodas, jį Psalm analizuoja ir
apie jį praneša: numatyta `override/` ir visi `modules/` – ir trečiųjų šalių, ir PrestaShop `ps_*` (be modulių
`vendor/`, `node_modules/`, `_dev/`, `tests/`, `translations/`). `extraFiles` – branduolys (`classes/`, `controllers/`),
jį Psalm tik skaito klasėms ir parašams, bet apie jį nepraneša. Netikrinamas tik PrestaShop branduolys: saugumo spragų
dažnai būna būtent trečiųjų šalių moduliuose. Analizė visada eina per visus `projectFiles`: srautas kerta failus ir
klases, todėl siaurink `psalm.xml`, o ne komandą.

`config/psalm/psalm.xml`, kai tikrini kelis modulius ir override'us:

```xml
<?xml version="1.0"?>
<psalm
    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
    xmlns="https://getpsalm.org/schema/config"
    errorLevel="8"
    resolveFromConfigFile="false"
    findUnusedCode="false"
    findUnusedBaselineEntry="false"
>
    <projectFiles>
        <directory name="override"/>
        <directory name="modules/prexample"/>
        <directory name="modules/prsearch"/>
        <ignoreFiles allowMissingFiles="true">
            <directory name="modules/*/vendor"/>
            <directory name="modules/*/tests"/>
        </ignoreFiles>
    </projectFiles>
    <extraFiles>
        <directory name="classes"/>
        <directory name="controllers"/>
        <directory name="/tmp/psalm/cache/prestashop"/>
    </extraFiles>
    <stubs>
        <file name="/opt/psalm/stubs/prestashop.phpstub"/>
    </stubs>
</psalm>
```

`/tmp/psalm/cache/prestashop` ir `/opt/psalm/stubs/prestashop.phpstub` palik: tai setup'o PrestaShop modelis (žemiau).

**Baseline su priežastimis.** Kiekvienas priimtas radinys yra `config/psalm/baseline.xml` ir turi priežastį – komentarą
`<!-- reason: ... -->` prieš savo `<code>`:

```xml
<file src="modules/prexample/controllers/admin/AdminPrExampleController.php">
  <TaintedFile>
    <!-- reason: plėtinį tikrina rejectInvalidImageUploads(), images/.htaccess draudžia PHP -->
    <code><![CDATA[$dest]]></code>
  </TaintedFile>
</file>
```

`make psalm-baseline` perrašo baseline iš dabartinio paleidimo: įrašas su ta pačia vieta (failas, radinio tipas, kodas)
pasilieka savo priežastį, naujas gauna `reason: TODO`, pataisyti dingsta. Kol yra `TODO` ar įrašas be priežasties,
`make psalm` baigiasi klaida ir juos išvardija. Baseline – ne pataisymas: prieš commit'ą peržiūrėk `git diff -- config/psalm/`.

**PrestaShop modelis** (`docker/docker/php-psalm/stubs/prestashop.phpstub`). Psalm nevykdo PrestaShop autoloaderio,
todėl setup kiekvieno paleidimo pradžioje sugeneruoja `class X extends XCore {}` kiekvienai branduolio klasei, kurios
parduotuvė neperrašo (`override/` klasės lieka savos), ir prideda šiuos stub'us:

| Kas | Metodai |
| --- | --- |
| Šaltiniai (įvestis) | `Tools::getValue`, `Tools::getAllValues`; PHP `$_GET`, `$_POST`, `$_REQUEST`, `$_COOKIE`, `$_FILES`, užklausos `$_SERVER` laukai – pats Psalm. `Tools::getIsset` – ne šaltinis (grąžina bool). |
| SQL | `Db::execute`, `executeS`, `getRow`, `getValue`, `query`, `insert`/`update` (`$data`, `$where`), `delete` (`$where`); `DbQuery::select`, `from`, `join`, `leftJoin`, `innerJoin`, `leftOuterJoin`, `rightJoin`, `where`, `having`, `orderBy`, `groupBy`. |
| Header / redirect | `Tools::redirect`, `Tools::redirectAdmin`; PHP `header()` (`setcookie()` – `TaintedCookie`). |
| Failai / SSRF | `Tools::file_get_contents`, `Tools::copy`, `Tools::deleteDirectory`, `Tools::deleteFile`; PHP `fopen`, `file_put_contents`, `move_uploaded_file`, `include` ir kt. |
| HTML | `Controller::ajaxRender`, `ajaxDie` (1.7/8); PHP `echo`, `print`, `exit($x)`. |
| Shell | PHP `exec`, `shell_exec`, `system`, `passthru`, `proc_open` ir kt. |
| Išvalo | `pSQL`, `bqSQL`, `Db::escape` (SQL); `Tools::safeOutput`, `Tools::htmlentitiesUTF8`, `Tools::purifyHTML` (HTML); `(int)`, `(float)`, `(bool)`, `intval()`; `Validate::isUnsignedId`, `isUnsignedInt`, `isInt` – tik `if (...) { ... }` viduje. |

**Ribos** (ko Psalm nemato – tikrink peržiūroje):

- Smarty: `assign()` nėra pavojinga vieta, šablonai neanalizuojami (juos tikrina [Semgrep](#d3-semgrep-greitos-saugumo-taisyklės)). Išvedant HTML šablone, escape'ink jame
  (`{$x|escape:'html':'UTF-8'}`).
- `pSQL()` išvalo tik kabutėse esančiai reikšmei: `'WHERE id = ' . pSQL($id)` (be kabučių) Psalm laiko saugiu, bet jis
  injekcinis. Skaičius – `(int)`.
- Validatorius kaip ankstyvas išėjimas (`if (!Validate::isUnsignedId($id)) { exit; }`) taint'o nenuima, tas pats
  validatorius aplink naudojimą (`if (Validate::isUnsignedId($id)) { ... }`) arba `(int)` – nuima.
- Branduolio metodai be stub'o (pvz. `Tools::str2url`, `Tools::truncate`) neperduoda taint'o iš argumento į
  rezultatą: Psalm analizuoja tik `projectFiles`. Stub'e įrašyti tik dažni eilučių pagalbininkai (`Tools::strtolower`,
  `substr`, `ucfirst`, ...).
- Antros eilės srautai: į DB įrašyta ir vėliau perskaityta įvestis (`Configuration::get`, `ObjectModel` laukai) nelaikoma
  šaltiniu.
- Kaip ir PHPStan, analizuoja tik tai, kas išsiskaido: dinaminiai kvietimai (`call_user_func`, `$this->{$method}()`)
  ir nepasiekiamos klasės (trūkstamas `vendor/`) srautą nutraukia.

Nustatymai: [Psalm konfigūracija](https://psalm.dev/docs/running_psalm/configuration/),
[taint anotacijos](https://psalm.dev/docs/security_analysis/annotations/).

## D3. Semgrep: greitos saugumo taisyklės

Semgrep per kelias sekundes ar dešimtis sekundžių randa tai, ko reviewer'is ieško pirmiausia: SQL iš įvesties ar
sujungtą be `pSQL`/`(int)`, redirect'ą ar failo kelią iš užklausos, `unserialize` įvesties, tokenų palyginimą `==`
vietoje `hash_equals`, request duomenimis parenkamą metodą (CSRF per GET) ir Smarty `nofilter` / neescape'intą
išvestį. Tikrina vieną failą (Psalm seka srautą per failus), todėl tinka prieš commit'ą. Veikia be tinklo: be metrikų,
be versijos tikrinimo, be registry taisyklių.

1. `SERVICES` pridėk `semgrep`.
2. Jei reikia savo taisyklių, apimties ar išimčių, sukurk `config/semgrep/`. Vietinis `make semgrep` į šį katalogą
   įrašo trūkstamus `scope.txt` ir `baseline.yml`. Be katalogo veikia numatytoji apimtis.
3. `make build`, tada `make semgrep`.

```bash
make semgrep                                 # scope.txt apimtis; ataskaita .generated/semgrep/
make semgrep cmd='scan modules/prexample'    # tik šie keliai (pvz. pre-commit'ui)
make semgrep-baseline                        # priimti dabartinius radinius į config/semgrep/baseline.yml
```

Ataskaitos aplinkos repozitorijos `.generated/semgrep/`: `semgrep-report.txt` (nauji, priimti be priežasties,
peržiūrai, nebesantys), `semgrep-findings.json`, `semgrep.json` (Semgrep JSON), `targets.txt`. `make semgrep` baigiasi
klaida, kai randa naują ERROR ar WARNING radinį (jo nėra baseline) arba baseline turi įrašą be priežasties. INFO
radiniai (Smarty `nofilter`, neescape'inta BO išvestis) tik išvardijami peržiūrai: tema jų turi daug teisėtų.

**Apimtis** – `config/semgrep/scope.txt`, keliai nuo parduotuvės šaknies (shell glob), `!` eilutės – išimtys
bet kuriame lygyje:

```text
override
modules
themes/*/templates
themes/*/modules
!vendor
!node_modules
!_dev
!tests
!translations
!*.min.js
!modules/prexample/src/Library
```

Katalogus apeina pats setup'o paleidiklis ir neina į išimtis (modulio `vendor/` gali turėti dešimtis tūkstančių failų):
numatyta apimtis ir išimtys veikia per sekundes, ne minutes.

**Projekto taisyklės** – bet kuris `config/semgrep/*.yml` (išskyrus `baseline.yml`) pridedamas prie setup'o taisyklių
([Semgrep taisyklių sintaksė](https://semgrep.dev/docs/writing-rules/rule-syntax)).

**Baseline su priežastimis** – `config/semgrep/baseline.yml`:

```yaml
- rule: token-compare-not-constant-time
  path: "modules/prexample/controllers/front/cron.php"
  code: "$token != Configuration::get('PREXAMPLE_TOKEN')"
  reason: "TODO"
```

Įrašas atitinka radinį pagal taisyklę, failą ir kodą (ne eilutę), todėl kodo poslinkis jo nesugadina.
`make semgrep-baseline` perrašo failą iš pilno paleidimo ir kiekvienam įrašui palieka jo priežastį; naujas gauna
`TODO`. Priežastį rašyk kabutėse. Kode esantys `nosemgrep` komentarai ignoruojami: priimtas radinys gyvena baseline,
ne parduotuvės kode.

**Setup'o taisyklės** (`docker/docker/semgrep/rules/`):

| Taisyklė | Lygis | Ką randa |
| --- | --- | --- |
| `sql-request-data` | ERROR | `Tools::getValue`/`$_GET`/... į `Db::execute`, `executeS`, `getRow`, `getValue`, `query`, `insert`/`update` (`$data`, `$where`), `delete`, `DbQuery::where`/`orderBy`/`groupBy`/`join`/... be `pSQL`, `bqSQL`, `(int)`, `(float)`, `intval` ar `Validate::isUnsignedId`/`isInt` aplink naudojimą. |
| `sql-unquoted-context` | ERROR | Įvestis po `ORDER BY`, `LIMIT`, `IN (` ar į `DbQuery::orderBy`/`groupBy`/`limit`: čia `pSQL()` nieko nesaugo. |
| `sql-concat-unescaped` | WARNING | SQL sujungtas su kintamuoju, kuris toje vietoje nėra išvalytas ar `(int)` (kilmė nežinoma – peržiūrai). Netaikoma, kai kintamasis anksčiau priskirtas su `(int)`/`(float)`/`intval`/`pSQL` ar yra `int` parametras. |
| `open-redirect` | ERROR | Įvestis į `Tools::redirect`, `redirectAdmin`, `redirectLink`, `header()`, `$this->redirect_after` (ne parduotuvės `get*Link()` nuoroda). |
| `unserialize-request-data` | ERROR | Įvestis į `unserialize()` / `Tools::unSerialize()`. |
| `file-path-request-data` | ERROR | Įvestis ar įkelto failo vardas (`$_FILES[...]['name']`) failo kelyje: `file_get_contents`, `fopen`, `unlink`, `move_uploaded_file`, `include`/`require`, `copy`, `rename`, `Tools::deleteFile`... (be `basename()`). |
| `ssrf-request-data` | ERROR | Įvestis į `curl_init`, `CURLOPT_URL`, `Tools::file_get_contents`, `fsockopen`, HTTP kliento `request()`. |
| `token-compare-not-constant-time` | WARNING | Tokeno, slapto rakto, slaptažodžio ar parašo palyginimas `==`, `!=`, `===`, `!==`: naudok `hash_equals()`. |
| `request-method-dispatch` | WARNING | `$this->{'process' . $action}()` iš užklausos: bet kuris `process*` metodas pasiekiamas GET'u (CSRF). |
| `smarty-html-escape-in-javascript` | WARNING | `\|escape:'html'`/`'htmlall'` `<script>` bloke ar `on*="..."` atribute: JS kontekste reikia `'javascript'` ar JSON. |
| `smarty-nofilter` | INFO | `{$... nofilter}` – peržiūrai. |
| `smarty-unescaped-admin-output` | INFO | `{$var}` be `\|escape` BO šablone (`views/templates/admin`): BO ir PrestaShop 1.6 neescape'ina automatiškai. |

**Ribos:** Semgrep OSS taint seka srautą tik funkcijos viduje (per failus – Psalm); validatorius kaip ankstyvas
išėjimas taint'o nenuima; `sql-concat-unescaped` nežino kintamojo kilmės, todėl dalis radinių – saugūs ID (juos priimk
su priežastimi arba pridėk `(int)` sujungimo vietoje); FO šablonai PrestaShop 1.7+ escape'inami automatiškai, todėl
`{$var}` ten nelaikomas radiniu.

## D4. sqlmap: SQL injekcijų patikra tik testinėje aplinkoje

**Tik izoliuota `ENV=test`.** `make security-sqlmap` siunčia tikras atakos užklausas, todėl paleidžiamas tik prieš
testinę parduotuvę: tą pačią patikrą naudoja PHPUnit ir e2e (`ENV=test` paruošta, savo DB). `ENV=stage`, `ENV=prod`
ir papildomos aplinkos atmetamos dar prieš ką nors paleidžiant. Adresas visada testinės aplinkos `DOMAIN` jos Compose
tinkle; taikinių faile – tik keliai, parametrai ir POST body (pilnas URL turi turėti tą patį host'ą, kitaip klaida).
Niekada nenukreipk jo į STAGE, LIVE ar svetimą host'ą.

1. `SERVICES` pridėk `sqlmap`.
2. Aplinkos repozitorijoje sukurk `config/security/sqlmap-targets.txt` (setup neturi FO endpoint'ų sąrašo, todėl
   failas privalomas):

```text
# [GET|POST] /kelias?query [POST body] [@ parametras,parametras]   (@ – tik šie parametrai)
/index.php?controller=search&s=test @ s
/module/prexample/list?id_category=3 @ id_category
POST /module/prexample/ajax action=add&id_product=1 @ id_product
```

3. `make test-prepare` (paleidžia `ENV=test`), tada:

```bash
make security-sqlmap dry=1                   # tik parodo užklausas, nieko nesiunčia
make security-sqlmap                          # paleidžia; ataskaita .generated/test/data/sqlmap/
make security-sqlmap targets=kitas-failas.txt
```

Parinktys fiksuotos (keisti negalima): `--batch --level=2 --risk=1 --technique=BEUST --time-sec=3 --flush-session
--threads=1 --delay=0.2 --timeout=15 --retries=1 --ignore-redirects --skip-waf`. Jokių `--os-*`, `--file-*`,
`--dump`, `--sql-shell`, `--crawl`, `--forms`, `--proxy`, `--tamper`: jas atmeta ir setup, ir konteinerio paleidiklis.
`--risk=1` nesiunčia `OR` payload'ų, kurie galėtų pakeisti daug eilučių. Konteineris – be capabilities, ne root,
512 MB, 1 CPU, tik testinės aplinkos tinkle; rašo tik į `.generated/test/data/sqlmap/`.

Ataskaita: `sqlmap-report.txt` (`INJECTABLE`, `clean`, `NOT TESTED` kiekvienai užklausai), `sqlmap-findings.json`,
`sessions/<n>/stdout.txt`. Išėjimo kodas: 1 – rasta injekcija, 2 – užklausos nepavyko patikrinti (pvz. `ENV=test`
nepaleista), 0 – švaru.

**Ribos:** tik anoniminės FO užklausos (be prisijungimo slapukų); tik išvardinti endpoint'ai ir parametrai; testinė
DB gali pasikeisti (paleisk `make test-prepare` iš naujo); laiko (time-based) testai lėti – laikyk sąrašą trumpą.

## E. PHP formatavimas (PHP-CS-Fixer)

1. `SERVICES` pridėk `php-cs`. Konteineris veikia kaip tavo paskyra (`HOST_UID`), todėl `make phpcs cmd=fix` pataisyti
   failai ir talpykla lieka tavo, ne root'o.
2. Numatytosios taisyklės `@PSR12` ir `@PHP80Migration` taikomos visai aplikacijai. Jei reikia savo taisyklių,
   sukurk `config/php-cs/`. Vietinis `make phpcs` į šį katalogą įrašo `.php-cs-fixer.php`, jei failo dar nėra.

`config/php-cs/.php-cs-fixer.php`, kai tvarkai tik savo modulį:

```php
<?php
$finder = PhpCsFixer\Finder::create()
    ->in('/var/www/html/modules/supplierimport')
    ->exclude('vendor');

return (new PhpCsFixer\Config())
    ->setRules(array('@PSR12' => true))
    ->setFinder($finder)
    ->setCacheFile('/tmp/php-cs-fixer/cache/.php-cs-fixer.cache');
```

```bash
make phpcs
make phpcs cmd='dir-check DIR=modules/supplierimport'
make phpcs cmd='dir-fix DIR=modules/supplierimport'
git -C public diff
```

Pirmos dvi komandos tik tikrina (`--dry-run --diff`). `dir-fix` ir `fix` keičia aplikacijos failus: peržiūrėk jų Git skirtumus. Senam PHP kodui nenaudok taisyklių, kurios generuoja naujesnio PHP sintaksę. Taisyklės: [PHP-CS-Fixer](https://cs.symfony.com/doc/config.html).

## F. Patikros prieš commit'ą ir push'ą (git hook'ai)

Klonas `.git/hooks` neatsineša, todėl hook'us įrašo setup: `make setup` (`ENV=local`, `bootstrap` žingsnyje) ir
`make git-hooks` (jau veikiančiame klone; atnaujinus setup'ą – paleisk, kad hook'as gautų naujas patikras ir įrankius). Projekto patikros laikomos Git'e, aplinkos repozitorijos `bin/`
kataloge, o setup'o hook'as jas tik paleidžia:

| Hook'as | Ką paleidžia |
| --- | --- |
| `pre-commit` | PrestaShop parduotuvės vieno `.gitignore` patikrą (žr. žemiau), naujų pakeitimų patikrą (gitleaks ir oxlint, žr. žemiau), setup'o schemos patikrą ([DB kaip kodas](07-duomenu-baze.md#b-schema-git-ir-commit-hookas)), tada `bin/pre-commit`. Nepraėjus patikrai projekto scriptas nepaleidžiamas. |
| `pre-push` | `bin/pre-push`. Git jam perduoda remote'o vardą ir adresą argumentais, o push'inamas šakas – įvestimi (`<vietinė šaka> <sha> <remote šaka> <sha>`). |

- Scriptas turi būti vykdomas (`chmod +x`). Jo išėjimo kodas sustabdo commit'ą ar push'ą.
- Hook'as scriptą randa tik paleistas, todėl naują ar pakeistą `bin/` scriptą perinstaliuoti nereikia. Tik visai
  naujam hook'ui (pvz. projektas pirmą kartą pridėjo `bin/pre-push`) paleisk `make git-hooks`.
- `pre-commit` rašomas visada (naujų pakeitimų patikra). `pre-push` nerašomas, jei nėra `bin/pre-push`.
- Kieno nors kito hook'o, symlink'o ar `core.hooksPath` tvarkyklės setup neliečia: praneša ir palieka. Setup'o
  hook'ą atpažįsta iš žymės `# Shared setup git hook v1` (ir senesnio schemos hook'o) ir perrašo.
- Kartą praleisti: `git commit --no-verify`, push'o atveju – ta pati `--no-verify` parinktis.

**Vienas parduotuvės `.gitignore` (PrestaShop).** Modulio autoriaus `.gitignore` tyliai paslepia failus, kuriuos
parduotuvės `.gitignore` nori sekti (modulio `vendor/`, testus, laiškus, paveikslėlius). Todėl visos taisyklės laikomos
parduotuvės šaknies `.gitignore`, keliais nuo šaknies, o commit'as, kuriame būtų dar vienas `.gitignore`, sustoja su
sąrašu ir nurodymu: taisykles apjungti į šaknies `.gitignore` (`data/*.xml` faile `modules/x/.gitignore` →
`/modules/x/data/*.xml`), sutvarkyti (išmesti tai, ką šaknies failas jau dengia, ir taisykles, slepiančias kodą), tada
failus pašalinti (`git rm`). Savo `.gitignore` palieka tik composer paketai `vendor/` kataloguose. Tikrinama tai, kas
būtų repozitorijoje: sekami ir nauji, neignoruojami `.gitignore`. Kai parduotuvė turi savo repozitoriją
(`app/public/.git`), setup jai įrašo atskirą `pre-commit` (tik ši patikra); kai ji yra aplinkos repozitorijos
katalogas, patikra eina aplinkos `pre-commit` su keliu (pvz. `public/`). Generic profilis netikrinamas.

**Naujų pakeitimų patikra (gitleaks, oxlint).** `pre-commit` tikrina tik tai, ką commit'as prideda: ne istoriją ir
ne visą medį (tai CI darbas), todėl sena problema commit'o nestabdo.

| Įrankis | Ką tikrina | Kada sustabdo |
| --- | --- | --- |
| gitleaks | Užstagintą diff'ą (`gitleaks git --pre-commit --staged`), išvestyje paslaptis paslėpta. | Rasta paslaptis (raktas, tokenas, slaptažodis). |
| oxlint | Užstagintus JS/TS/Vue failus parduotuvėje, tik `config/oxlint/scope.txt` apimtyje: `override`, `modules`, `themes/*` be PS core, native modulių (`ps_*`, `blockwishlist`, `dash*`, `stats*` …), `classic`/`hummingbird`, `vendor`, `node_modules`, `dist`, `*.min.js` ir sukompiliuoto `theme.js`. | Klaida (`correctness` kategorija) eilutėje, kurią commit'as prideda ar keičia. Įspėjimai ir klaidos senose eilutėse tik suskaičiuojami. |

- Abu įrankiai – host'o programos setup'o kataloge `.tools/` (bendros visiems projektams). `make setup` (`ENV=local`) ir
  `make git-hooks` jas atsisiunčia iš GitHub release'o, kai versija skiriasi, ir patikrina sha256 (`docker/hook_tools.py`;
  Linux ir macOS, x64 ir arm64). Neįdiegtas įrankis praleidžiamas su įspėjimu, commit'as nesustoja.
- Numatyti nustatymai – setup'o `docker/config/gitleaks/gitleaks.toml`, `docker/config/oxlint/scope.txt` ir
  `oxlintrc.json`. Projektas juos pakeičia aplinkos repozitorijos `config/gitleaks/` ir `config/oxlint/` failais
  (pradėk nuo setup'o kopijos), pvz. `!modules/<modulis>` eilute trečiosios šalies moduliui, kurio bundle'ai stabdo
  jo atnaujinimo commit'ą.
- Klaidingas gitleaks radinys savo kode: `gitleaks:allow` komentaras toje eilutėje.
- oxlint skaito darbinį failą, ne indeksą: dalinai užstagintas failas tikrinamas toks, koks yra diske.

Pavyzdys: projektas, kurio push'as į `master` deploy'ina, `bin/pre-push` faile paleidžia testus tik tokiam push'ui:

```sh
#!/bin/sh
while read -r local_ref local_sha remote_ref remote_sha; do
    [ "$remote_ref" = refs/heads/master ] && exec make phpstan cmd=bitbucket-analysis </dev/null
done
exit 0
```

## Kur kas laikoma

| Kas | Kur |
| --- | --- |
| Modulio PHPUnit rinkinys | Modulyje, keliauja kartu su moduliu (parduotuvės repozitorijoje). |
| E2e, PHPStan, php-lint, Psalm, Semgrep, sqlmap, PHP-CS, gitleaks, oxlint konfigūracija | Aplinkos repozitorijoje: `config/gitleaks/gitleaks.toml`, `config/oxlint/` (`scope.txt`, `oxlintrc.json`), `config/playwright/`, `config/phpstan/`, `config/php-lint/` (`scope.txt`, `baseline.json`), `config/psalm/` (su `baseline.xml`), `config/semgrep/` (`scope.txt`, `baseline.yml`, `*.yml` taisyklės), `config/security/sqlmap-targets.txt`, `config/php-cs/`; e2e testai – `tests/playwright/`. |
| Rezultatai, cache, ataskaitos | `data/<įrankis>/` (testui – `.generated/test/data/`, ten ir sqlmap; `make phpstan ps=` – `data/phpstan/prestashop-<versija>/`), php-lint, Psalm ir Semgrep – `.generated/php-lint/`, `.generated/psalm/`, `.generated/semgrep/`. Ne Git. |

### Ataskaitos versijos ir testų dalys

Po atnaujinimo vietinę kopiją atšviežink per `make test-sync`. Tvarkingo šaltinio versija
įrašoma kopijavimo metu. OPS sesijoms reikalinga `session-report-v2` galimybė. Skirtingų
mutacijos paleidimų ataskaitas išsaugok atskirai per `bin/ops-cli report "$SESSION" --out "$DIR"`.
Dalimis vykdomiems testams reikia `report.shards` palaikymo. Vienos dalies sėkmė dar
nereiškia, kad baigta visa atranka. Patikrink bendrą ataskaitos sprendimą ir trūkstamas dalis.
