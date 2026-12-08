# dev/ – vývojový adresář Home Energy Controller

Veškerý nový vývoj probíhá **výhradně v tomto adresáři**. Kořen repozitáře
obsahuje funkční prototypy (`tng_controller.py`, `ote_reader.py`,
`weather_reader.py`, `goodwe-read.py`), které běží v provozu a **nesmí se měnit**,
dokud jejich funkce není přenesena, otestována a ověřena na reálném hardwaru.

## Číslování kroků

Každá etapa vývoje má vlastní adresář `stepNN/` s vlastním plánem a dokumentací.
Číslo se nikdy nepřepisuje – dokončený krok zůstává jako záznam rozhodnutí.

| Krok | Obsah | Stav |
|---|---|---|
| `step01/` | Analýza repozitáře, plán vývoje, struktura projektu s % dokončení, UI design, jazykové mutace | ✅ hotovo |
| `step02/` | Bezpečnostní základ, jádro (config, secrets, logging, model), regresní testy (M0) | ✅ hotovo |
| `step03/` | Úložiště, readery, plánovač smyčky (M1) | ✅ hotovo |
| `step04/` | Web API, frontend, jazykové mutace (M2) | ✅ hotovo |
| `step05/` | Analýza a archivace (M3) | ✅ hotovo |
| `step06/` | Predikce (M4) | ✅ hotovo |
| `step07/` | Řízená optimalizace (M5) | ✅ hotovo |
| `step08/` | Produktizace (M6) | ✅ hotovo |
| `step09/` | Rozšíření: sdílení energie (EDC/GoEnergy), predikce, externí měření – plán a fáze A–D | 🚧 fáze A–D hotovo, E–G navrženo |
| `step10/` | HEF (Home Energy Finance): integrovaná finanční vrstva, API/UI scaffold, import dokumentů | 🚧 MVP scaffold hotovo, další fáze navrženy |
| [`step11/`](step11/) | AI-first / Spec-Driven Development bootstrap, bezpečný lokální preview, Playwright a PR evidence | ✅ historicky uzavřeno, superseded Step14 |
| [`step12/`](step12/) | SDD hardening, security cleanup, enforcement gates, repo hygiene, reusable `dev/sdd/` platform | ⛔ zrušeno jako samostatný task, nahrazeno Step14 <!-- status: CANCELLED --> |
| [`step13/`](step13/) | SDD enforcement completion, canonical ready/done workflow, validation evidence, PR projection a merge gate | ⛔ zrušeno jako samostatný task, nahrazeno Step14 <!-- status: CANCELLED --> |
| [`step14/`](step14/) | SDD operational closure, changed-step DONE enforcement, guarded evidence and merge protection | ✅ hotovo <!-- status: DONE --> |
| [`step15/`](step15/) | Production deployment readiness for 192.168.2.115, safe host update, validation, and rollback | 🚧 implementováno, produkční ověření otevřeno <!-- status: IN_PROGRESS --> |
| [`step16/`](step16/) | GoodWe Integration Refactor – nový GoodWeManager, reader/writer bez kolizí, SDG do role logger | ✅ dokončeno po S07 hardware ověření <!-- status: DONE --> |
| [`step17/`](step17/) | Repository/SDD review a doplnění povinných standardních souborů Step17, pouze plánování | ⛔ zrušeno jako samostatný UI plán, nahrazeno Step18–20 <!-- status: CANCELLED --> |
| [`step18/`](step18/) | UI/UX Redesign: optimalizace pro 11" dotykový wall displej (1080p), zero-waste prostor, vysoký kontrast | ✅ hotovo <!-- status: DONE --> |
| [`step19/`](step19/) | Home/Dnes cockpit: kompaktní no-scroll rozvržení 1920x1080, odstranění duplicit a dvoupanelová spodní část | ✅ hotovo <!-- status: DONE --> |
| [`step20/`](step20/) | Samostatná read-only stránka Control & Plan pro stav controlleru, planneru, readerů, writerů a výhled do zítřka | ✅ hotovo <!-- status: DONE --> |
| [`step21/`](step21/) | Spolehlivé čtení SDG historie: DBF discovery, pm_time, checkpoint/retry a historie sdg_history | 🚧 implementováno, validace pokračuje <!-- status: IN_PROGRESS --> |
| [`step22/`](step22/) | Stabilní runtime SDG readeru: pomalé pollování, scheduler timing a provozní diagnostika | ✅ hotovo <!-- status: DONE --> |
| [`step23/`](step23/) | Responsive startup stránek a oprava načítání Výhledu při pomalém status/SDG runtime | 🚧 implementace probíhá <!-- status: IN_PROGRESS --> |

Další kroky se doplňují sem, jakmile vzniknou.

## Obsah kroku

Každý `stepNN/` obsahuje minimálně:

* `PLAN.md` nebo `DEVELOPMENT_PLAN.md` – co se v kroku dělá a proč,
* akceptační kritéria – jak se pozná, že je krok hotový,
* případné doplňující dokumenty (design, datové formáty, měření).

## Krok 01 – dokumenty

| Soubor | Co obsahuje |
|---|---|
| [`step01/DEVELOPMENT_PLAN.md`](step01/DEVELOPMENT_PLAN.md) | Inventura repozitáře, zjištěná rozhraní, cílová architektura, fáze M0–M5, rizika |
| [`step01/PROJECT_STRUCTURE.md`](step01/PROJECT_STRUCTURE.md) | Kompletní adresářová struktura se seznamem skriptů a % dokončení |
| [`step01/UI_DESIGN.md`](step01/UI_DESIGN.md) | Vizuální jazyk webu podle televizní meteo grafiky, design tokeny, ověřená paleta grafů |
| [`step01/I18N.md`](step01/I18N.md) | Jazykové mutace CZ/EN a postup přidání dalšího jazyka |
| [`step23/`](step23/) | Truthful energy flow, meter quality and mobile readability | 🚧 implementace probíhá <!-- status: IN_PROGRESS --> |
| [`step24/`](step24/) | GoodWe autorizace v Config UI a odstranění `HEC_GOODWE_PHYSICAL_IO` z běžného produktového flow | ✅ hotovo <!-- status: DONE --> |
| [`step25/`](step25/) | Oddělení readerů, telemetrie, analytiky, controllerů a HEC dashboardu – architektura a migrační plán | 📝 plánováno <!-- status: PLANNED --> |
| [`step25/`](step25/) | Truthful energy flow, meter quality and mobile readability | 📝 plánováno <!-- status: PLANNED --> |
| [`step26/`](step26/) | Historie, vykon a verze HEC | ✅ hotovo <!-- status: DONE --> |
| [`step27/`](step27/) | Oprava vychozich testovych kontraktu | ✅ hotovo <!-- status: DONE --> |
| [`step28/`](step28/) | TNG history quality and mobile chart correction | DONE <!-- status: DONE --> |
| [`step29/`](step29/) | Truthful energy flow, meter quality and mobile readability | ✅ hotovo <!-- status: DONE --> |
| [`step30/`](step30/) | Incremental release backups without repeated history scans | ✅ hotovo <!-- status: DONE --> |
| [`step31/`](step31/) | Mobile layout, graphical flows and touch navigation fixes | ✅ hotovo <!-- status: DONE --> |
| [`step32/`](step32/) | GoodWe AC/grid energy counter correction | ✅ hotovo <!-- status: DONE --> |
| [`step33/`](step33/) | Čitelný přehled a přesnost energetických údajů | ✅ hotovo <!-- status: DONE --> |

## Aktuálně připravovaný Step 16

Refaktor integrace GoodWe: HEC se stane jediným aktivním controller/writer, 
SDG zůstane v roli diagnostiky a loggování.

Vychází z dokumentu `HEC_FTE_READER_WRITER_UPRAVA.md`.

**Komponenty:**
- Centrální `GoodWeManager` s lock/mutex, retry, read-back verification
- Přepracovaný `FTEReader` primárně přes knihovnu GoodWe
- Nový `FTEWriter` s idempotentními příkazy
- `SDGHistoryReader` pro import historických dat
- Plně konfigurovatelná cesta k SDG logům
- Testy a web diagnostika

**Odhad:** 11–17 dní vývoje + hardware test

Viz [`step16/DEVELOPMENT_PLAN.md`](step16/DEVELOPMENT_PLAN.md)

## Step34 — SDG history fallback

See [step34/PLAN.md](step34/PLAN.md). Owner authorized implementation and deployment on 2026-10-27.

## Step35 — today PV and one-day schedules

See [step35/PLAN.md](step35/PLAN.md). Owner authorized implementation, deployment and today plan on 2026-10-28.

## Step36 — current temperatures

See [step36/PLAN.md](step36/PLAN.md).

## Step37 — partial heat-pump reading

See [step37/PLAN.md](step37/PLAN.md).

## Step38 — passive TNG evidence

See [step38/PLAN.md](step38/PLAN.md).

## Step39 — heating before price peaks and measured FTE surplus

See [step39/PLAN.md](step39/PLAN.md). Owner approved implementation and deployment on 2026-10-30.

## Step40 — one production planning authority

See [step40/PLAN.md](step40/PLAN.md). Owner approved implementation and deployment on2026-10-30.

## Step43 — local morning price rises

See [step43/PLAN.md](step43/PLAN.md). Fixes missed morning preheat reported on2026-10-31.

| [`step50/`](step50/) | Persistent comfort recovery and bounded DHW catch-up | Implementováno, 678 regresí + 127 cílených testů; replay 15. 11. ověřen |
| [`step51/`](step51/) | Deadline-based45C DHW and bounded room protection | 🔧 implementace <!-- status: IN_PROGRESS --> |
