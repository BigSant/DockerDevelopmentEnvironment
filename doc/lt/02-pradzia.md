# 2. Pirmas paleidimas

[Turinys](README.md) · [Atgal](01-struktura.md) · [Toliau: nustatymai](03-nustatymai.md)

Darbas susideda iš dviejų žingsnių:

1. **Kompiuteris** paruošiamas vieną kartą: `setup/install-host` (sudo slaptažodis įvedamas vieną kartą).
2. **Projektas** paruošiamas viena komanda: `make setup` (be sudo, DB neliečia).

## A. Kompiuterio paruošimas vieną kartą

Reikia Linux (Debian/Ubuntu tipo, nes trūkstami paketai diegiami per `apt-get`), Python 3.10+ ir Docker Engine su Compose 2.24.4+. Docker turi veikti tavo vartotojui: terminale turi pavykti `docker info`. Docker diegimas: [Docker Engine](https://docs.docker.com/engine/install/).

Atsisiųsk bendrą setup, jei jo dar nėra:

```bash
mkdir -p ~/Projects
git clone git@github.com:BigSant/DockerDevelopmentEnvironment.git ~/Projects/setup
```

Paleisk kompiuterio paruošimą kaip įprastas vartotojas:

```bash
~/Projects/setup/install-host
```

Komanda vieną kartą paprašo sudo slaptažodžio ir:

- patikrina Docker, Compose ir Python versijas;
- įdiegia trūkstamus įrankius: `make`, `openssl`, `mkcert`, `nginx`, `rsync`, `git`, `curl`;
- įdiegia root priklausančias DNS ir Nginx pagalbinių scriptų kopijas į `/usr/local/lib/setup`;
- įrašo siaurą sudo taisyklę `/etc/sudoers.d/shared-setup`, kuri leidžia be slaptažodžio vykdyti **tik** tas dvi kopijas;
- paleidžia `mkcert -install`, kad naršyklė pasitikėtų vietiniais sertifikatais;
- įjungia kompiuterio Nginx, kuris pagal domeną nukreipia į reikiamą projektą.

Jei nori tik pažiūrėti, ko trūksta, nieko nekeisdamas:

```bash
~/Projects/setup/install-host --check
```

Po setup atnaujinimo `make setup` ar `make bootstrap` gali parašyti, kad pagalbiniai scriptai pasikeitė. Tada dar kartą paleisk `install-host`.

### Automatinis bendro setup atnaujinimas

setup `Release` workflow po sėkmingo CI paskelbia release tag'ą ir `deploy/local` šaką vienu atominiu push.

Visi `Setup compatibility` ir `Release` job'ai vykdomi vietiniame šios repo runner'yje su žymomis
`[self-hosted, linux, setup.build]`, įskaitant PHP versijų, DB ir release integracijos testus.
Repozitorijos šakos push paleidžia CI ir pateikia jos PR patikras. Išorinių fork PR šie workflow
automatiškai nepaleidžia; patikrintą išorinį pakeitimą pirmiausia perkelk į šios repo šaką.
Release ir vietinis aplinkos atnaujinimas vyksta tik po sėkmingo `master` CI.
Greta turint [setup-server](https://github.com/BigSant/DockerDevelopmentEnvironmentServer), jo
`bin/install-auto-update` gali įdiegti vietinį vienos minutės systemd laikmatį. Jis per esamą Git SSH prieigą
atnaujina abu dabartinius `master` klonus į CI patvirtintus commit'us; API rakto ar self-hosted runner'io nereikia.

Vietiniai pakeitimai, neįtraukti failai, nepublikuoti commit'ai, kita pasirinkta šaka ar vykstantis `make`
atnaujinimą atideda. Po atnaujinimo vykdomi abiejų repo testai, o nesėkmė grąžina ankstesnius commit'us
neprarandant darbo. Įdiegtos root pagalbinių scriptų kopijos automatiškai neperrašomos — joms vis tiek reikia
aukščiau aprašyto `install-host` (rankiniu būdu paruoštame CachyOS paketus ir kopijas prižiūrėk rankomis).
Tikslios diegimo, būsenos ir išjungimo komandos yra setup-server README skyriuje
„Automatinis vietinių klonų atnaujinimas“.

## B. Esamas projektas iš švaraus clone'o

Situacija: kolega jau turi projektą, tu nori jį paleisti savo kompiuteryje. Pavyzdys su projektu `beta`, kur aplinka ir parduotuvė yra atskiros repozitorijos:

```bash
git clone git@bitbucket.org:KOMANDA/beta_docker.git ~/Projects/beta/app
git clone git@bitbucket.org:KOMANDA/beta.git ~/Projects/beta/app/public
cd ~/Projects/beta/app
make setup
```

`KOMANDA` pakeisk tikru Bitbucket workspace vardu. Bendras setup turi būti `~/Projects/setup` (šalia projektų katalogo).

`make setup` rodo, kuris žingsnis vykdomas, ir sustoja ties pirma klaida:

```text
==> [1/5] init
==> [2/5] bootstrap
==> [3/5] build
==> [4/5] app-prepare
==> [5/5] up
```

| Žingsnis | Kas vyksta |
| --- | --- |
| `init` | Sukuria privatų `env/local.env` iš `env/local.env.example`, jei jo dar nėra. Sugeneruoja trūkstamą `DATABASE_ROOT_PASSWORD` ir (PrestaShop) trūkstamus PS raktus. Sukuria duomenų katalogus. |
| `bootstrap` | Parenka laisvus portus, sukuria vietinį DNS įrašą, mkcert sertifikatą, kompiuterio Nginx maršrutą (`demo.local`, taip pat `pma.`, `mailpit.`, `cron.`, `dbmonitor.`, `backup.` poddomenius) ir PhpStorm nustatymus. Jei esamam maršrutui trūksta naujesnių poddomenių, jį atnaujina (be `install-host` tik įspėja). Įdiegia [git hook'us](08-kodo-kokybe.md#f-patikros-prieš-commitą-ir-pushą-git-hookai): schemos patikrą (išjungia `DATABASE_AS_CODE=off`) ir projekto `bin/pre-commit`, `bin/pre-push`. |
| `build` | Sukuria image'us. Perkuriami tik tie, kurių šaltiniai pasikeitė. |
| `app-prepare` | Paruošia aplikaciją pagal `PROFILE`. PrestaShop: nukopijuoja `PS_RELEASE_PATHS` iš oficialaus release ir įdiegia `config/composer` paketus. Tada, jei projektas turi build scriptų (`config/deploy/build/common/`, `build/local/`, ar senas `config/deploy/build.sh`), juos paleidžia `app/public` (JS/CSS build'as, kaip deploy'uje; `APP_BUILD=off` išjungia), žr. [asset'ų build'as](13-php-ir-build-irankiai.md#assetų-buildas-local-ir-test-aplinkose). `make app-prepare` pakartoja tik šį žingsnį (pvz. pakeitus `PS_RELEASE_PATHS`); jis eina po `build`, nes failus ima iš PHP image'o. |
| `up` | Patikrina konfigūraciją ir paleidžia servisus, laukia jų sveikatos patikrų. |

Pabaigoje `make setup` tik praneša DB būseną. Jei DB tuščia, pasiūlo komandas:

```text
Setup complete. Database beta is empty — load data deliberately:
  make db-load set=dev          # versioned dev data set
  make db-import file=dump.sql  # a LIVE dump
```

DB užkeli sąmoningai, žr. [duomenų bazės skyrių](07-duomenu-baze.md). Po to atidaryk `https://beta.local/` (projektui `demo` – `https://demo.local/`).

### Pakartotinis make setup

Komandą saugu paleisti bet kada, kai „kažkas neveikia“. Esamos env reikšmės, slaptažodžiai, sertifikatai ir DB išsaugomi. Image'ai perkuriami tik pasikeitus jų šaltiniams. `PS_RELEASE_PATHS` katalogai vėl sinchronizuojami su release.

Atskirus žingsnius gali kartoti ir pavieniui:

```bash
make init
make bootstrap
make build
make up
```

Taip pat `make app-prepare` (tik aplikacijos žingsnis) ir `make app-build` (tik build scriptai `config/deploy/build/`).

### Jei make setup sustojo

| Pranešimas | Ką daryti |
| --- | --- |
| `Local DNS entry is missing. Run setup/install-host once…` | Kompiuteris neparuoštas: paleisk `~/Projects/setup/install-host`, tada vėl `make setup`. |
| `The host helpers changed with this setup version; rerun setup/install-host` | Setup atnaujintas: dar kartą `install-host`. |
| `Create …/env/local.env from its example` | Projekte nėra `env/local.env.example`. Susikurk `env/local.env` pats (žr. žemiau). |
| `Application checkout is missing` | Nėra `app/public`. Klonuok aplikacijos repozitoriją. |
| `PS_VERSION=… does not match the shop code` | Env versija nesutampa su kodu. Pataisyk `PS_VERSION` arba atnaujink kodą. |

Kitos klaidos: [komandų ir klaidų skyrius](11-komandos-ir-klaidos.md#dažniausios-klaidos).

Jei projekte nėra pavyzdinio env failo, `env/local.env` gali susikurti pats:

```dotenv
DOMAIN=demo.local
DATABASE_USER=demo
DATABASE_NAME=demo
DATABASE_PASSWORD=cia-irasyk-savo-lokalu-slaptazodi
```

Teises apribok `chmod 600 env/local.env`. Portus, `DATABASE_ROOT_PASSWORD` ir PS raktus įrašys `make setup`.

## C. Naujas projektas su ./create-project

`create-project` tik sukuria naujo projekto failus. Jis nediegia parduotuvės, neatsisiunčia kodo ir nieko nepaleidžia.

### Klausimai terminale

```bash
cd ~/Projects/setup
./create-project
```

Komanda paklausia, o kiekvienas klausimas turi numatytąjį atsakymą (Enter):

| Klausimas | Numatyta | Pastaba |
| --- | --- | --- |
| Projekto vardas | – | Pvz. `demo`, `Nova`, `GardenAkeneo`. |
| Profilis | `prestashop` | `prestashop` arba `generic` (bendras PHP). |
| PrestaShop versija | `9.2.1` | Klausiama tik `prestashop` profiliui. |
| PHP versija | naujausia tinkama | Siūlomos tik tos versijos, kurias palaiko PS šaka ir kurioms setup turi image'ą. |
| DB variklis | `mysql` | `mysql` arba `mariadb`. |
| DB versija | naujausia tinkama | Iš suderinamumo lentelės. |
| Servisai | `pma mailpit` | Sąrašas per tarpus, `-` – jokių. |
| CI (deploy pipeline) | `bitbucket` | `bitbucket` arba `github`: kuris deploy failas įrašomas, žr. [CI failas](#ci-failas). |

Prieš rašant failus parodoma santrauka (vardas, domenas, profilis, versijos, servisai, laiko zona `Europe/Vilnius`, CI) ir klausimas `Create these files? [Y/n]`. Atšaukus niekas nesukuriama. Domenas išvedamas iš vardo (`demo.local`), slaptažodžiai sugeneruojami, portus vėliau parenka `make setup`.

`./create-project demo` terminale paklaus tik likusių klausimų.

### Tie patys atsakymai parametrais

```bash
./create-project demo --profile prestashop --ps-version 9.2.1 --php-version 8.5 \
  --database mysql --database-version 8.4 --services "pma mailpit" --ci bitbucket
```

Kai pateikti visi parametrai (ir `--ci`), komanda nieko neklausia. `--yes` praleidžia visus likusius klausimus ir patvirtinimą. `--services ""` reiškia „jokių papildomų servisų“. Nesuderinama PHP ir PS pora atmetama prieš rašant failus.

Ne terminale (pvz. scripte) vardas privalomas. Su vien vardu ir be kitų parametrų sukuriamas minimalus bendro PHP projektas. `--ci github` prie vardo projekto nekeičia, tik įrašo GitHub workflow vietoje Bitbucket pipeline.

### Kas sukuriama

```text
~/Projects/demo/app/
├── Makefile
├── .gitignore
├── env/common.env            # PROJECT_NAME, PROFILE, PS_VERSION, PHP_VERSION, DB variklis ir versija, SERVICES, CI_PROVIDER
├── bitbucket-pipelines.yml   # Numatyta (--ci bitbucket): Bitbucket deploy pipeline
├── .github/workflows/deploy.yml  # Vietoje jo su --ci github: GitHub Actions deploy workflow
├── env/local.env             # DOMAIN, DB vardas, vartotojas, slaptažodis, DATABASE_ROOT_PASSWORD
├── .idea/.name               # PhpStorm projekto pavadinimas
└── public/index.php          # Tik generic profiliui: bandomasis puslapis
```

Dar sukuriama ignoruojama žyma `.generated/create-project.json`, kad pakartota komanda atpažintų savo projektą. Pakartojus `./create-project demo` esami failai ir slaptažodžiai išsaugomi. Svetimas esamas katalogas neperimamas.

### CI failas

Projektas gauna vieną deploy failą, kurį vykdo build serverio runner'is ir setup komanda `make pipeline-deploy`:

| `--ci` | Failas | Kas dar reikalinga prieš pirmą deploy'ų |
| --- | --- | --- |
| `bitbucket` (numatyta) | `bitbucket-pipelines.yml` | **Repository settings → Deployments**: Staging ir Production su Deployment variables; runner'is su žymomis `self.hosted`, `linux.shell`, `setup.build`. |
| `github` | `.github/workflows/deploy.yml` | **Settings → Environments**: `staging` ir `production` su secrets ir variables; self-hosted runner'is su žyma `setup.build`. |

`CI_PROVIDER` faile `env/common.env` pasako `make deploy-variables`, kurio tiekėjo kintamuosius tikrinti. Komanda pabaigoje parašo šiuos žingsnius. Kokių vardų reikia: `make deploy-variables ENV=prod names=1`. Plačiau: [Bitbucket Pipelines](09-aplinkos.md#bitbucket-pipelines), [GitHub Actions](09-aplinkos.md#github-actions).

**PrestaShop projektui `public/` nekuriamas:** ten klonuok parduotuvės repozitoriją ir paleisk `make setup`:

```bash
git clone git@bitbucket.org:KOMANDA/demo-shop.git ~/Projects/demo/app/public
make -C ~/Projects/demo/app setup
```

### Vardų taisyklės

| Įvedi | Katalogas, `PROJECT_NAME` | DB vardas ir vartotojas | PhpStorm pavadinimas | Adresas |
| --- | --- | --- | --- | --- |
| `Nova` | `nova` | `nova` | `Nova` | `nova.local` |
| `NovaMCP` | `nova-mcp` | `nova_mcp` | `NovaMCP` | `nova-mcp.local` |
| `GardenAkeneo` | `garden-akeneo` | `garden_akeneo` | `GardenAkeneo` | `garden-akeneo.local` |

Normalizuotas vardas prasideda raide ir turi iki 32 simbolių. Leidžiami skaičiai ir pavieniai `_` ar `-`. Jei toks domenas jau priklauso kitam projektui, kūrimas sustoja prieš rašant failus. Originali rašyba saugoma `.idea/.name`.

### Generic projektą iš karto paleisti

```bash
./create-project demo --profile generic --services "" --start
```

`--start` dar patikrina, ar įdiegti `make`, `docker`, `openssl`, `mkcert` ir ar veikia Docker, tada paleidžia `make bootstrap`, `make check`, `make build` ir `make up`. Adresas: `http://demo.local/`. PrestaShop projektui `--start` netinka, nes dar nėra parduotuvės kodo: klonuok jį ir naudok `make setup`.

## D. Kada ką kartoti

| Kas pasikeitė | Ką daryti |
| --- | --- |
| Aplikacijos PHP failas `public/` | Paprastai užtenka atnaujinti naršyklę. |
| Env reikšmė (limitai, `XDEBUG_MODE`, `TZ`, IP sąrašai) | `make restart` arba `make up`. Image'o perkurti nereikia. |
| Drop-in failas `config/<servisas>/` | `make restart service=<servisas>`. |
| `SERVICES` sąrašas | `make up` (naujiems servisams pirmą kartą gali reikėti `make build`). |
| PHP versija, `PS_RELEASE`, projekto `Dockerfile` | `make build`, tada `make up`. |
| Domenas | Pakeisk `DOMAIN` ir paleisk `make bootstrap`. PS DB domeną pakeičia [after-import](07-duomenu-baze.md). |
| Setup atnaujintas | `make setup`. |
