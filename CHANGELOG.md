# CHANGELOG — MQTT RVA Heat

v0.18 (efter extern kodgranskning 24/11 2026):
- TECKENKORRIGERING i regulatorn: positiv "corr" betyder numera ÖKA
  värmebehovet, dvs Inject MINSKAS med corr i control_loop (tidigare
  adderades den, vilket gav positiv återkoppling:
  för kallt hus -> fejk varmare -> ännu kallare).
- Regulatorns fältfilter (30-min-medel) byggs på RÅ rumstemp (indoor_temp_c)
  ur databasen - inte det redan filtrerade ar_c-värdet (rekursivt filter borta).
- influence räknas som Inject - ute EFTER klippning (stämmer vid tak/golv).
- /setup: ändrade topic-kopplingar omprenumereras direkt (inte vid omstart).
- Tidszon: prognosindex väljs med ZoneInfo(config-tz), inte containerns TZ;
  ort-sökningen sparar även tidszonen som hör till valt ställe.
- save_config körs bara när regulatorn faktiskt lärt något (dirty-flagga),
  inte var 60:e minut (SD-kort på Pi).
- DHW-gate (beslut 24/11): balansinlärning och effekt-innerslingan hoppas
  över vid tappstopp (effekt > power_skip_kw ELLER flöde > flow_skip_lh).
- SQLite: trådlås kring all access + WAL-journal (läsare i web-trådar).
- Enkel rensning: samples.db gallras dagligen (logging.retention_days).
- Webb: jinja2 autoescape=True; betrodd intern HTML wrappas i Markup().
- compute_inject/auto_regulate är rena funktioner (testdata som arg) =>
  testbar utan MQTT/FastAPI (se tests/test_regulator.py).

v0.19 (27/11 2026, efter tre dygn skarp drift i kylan):
- DHW-GATE BYTER INDIKATOR: primär tappindikator är wmbus-tappvattenflödet
  (tapwater_flow_m3h > tapflow_skip_m3h, radiatordrift = 0); fjv-effekt >
  power_skip_kw är backup. Primärflödestestet (flow_skip_lh) PENSIONERAS:
  i djupkyla 26/11 körde ren radiatorlast 300-340 l/h vilket gav 57 min
  falska tappstopp (10:08-11:05) med fruset p_bal och logspam.
- RIKTNINGSSÄKRAD INNERSLINGA: corr_p fär inte motarbeta rumsfelet
  (26/11 06:50: corr_p ca -0,85 upphävde bias+P ca +0,72 medan huset låg
  0,5 C under börvärdet). err > dödband => corr_p >= 0,
  err < -dödband => corr_p <= 0. Innerslingan behåller sin roll i dödbandet.
- LUTNINGSVAKT (vädring/kamin): |lutning| på RÅ rumstemp över
  learn_slope_max_c_h pausar bias- och balansinlärning tills fältet lugnat
  sig: husets tidskonstant ~48 h, så snabba lutningar är vädring (fallande)
  eller kamin/ugn (stigande), inte radiatorreglering. Lär bara i
  kvasi-jämvikt. P-ledet körs vidare under händelsen (det ska det).
- NÄTFELSVAKT: sjunker T1 mer än netfault_drop_c under senaste timmens
  median (Borlänge-nätfel 26/11 kl 05: 74 -> 66,5 C, "effekt 1,3 kW" i
  loggen) pausas inlärningen: felet är nätets, inte husets.

v0.20 (28/11 2026, webbgränssnitt i mörkt tema efter skärmbild):
- MOBILFÖRST-UI: mörkt tema (#121212/#2d2d2d, guldaccent), rundade kort,
  fix bottennavigering (Hem/Styrning/Topics/Inställningar) som app-balk,
  hero med bakgrundsbild och INNEGIVARE/UTOMHUS i stora tal,
  börvärdes-snabbknappar 22,5/23,0/23,5 + fri inmatning, större tryckytor,
  16-px-inputs (inget zoom-hopp), safe-area-täckmarginal.
- PWA: /static/manifest.webmanifest + ikoner 192/512 (maskable),
  service worker (nätverk först, offline-cache), theme-color, apple-meta.
  OBS: Chrome/Android visar "Installera app"-prompten bara över HTTPS;
  på HTTP i LAN blir det en genväg. iOS "Lägg till hemskärmen" fungerar
  direkt över HTTP. Cert-guide i README.
- LIVE-UPPDATERING: /api/state (JSON) + app.js pollar var 15:e sekund och
  uppdaterar hero/chips på plats; 30-s-meta-refresh borta (ingen blink).
- Static delivereras av /static/{namn} (path-traversal-skyddad, vitlistade
  filändelser). Fortfarande: ingen inloggning, LAN-internt, aldrig portforw.

v0.22 (1/12 2026, efter 12°-testet: shadow-artefakt + två falska vakter):
- BIAS-LÄRANDE FRYSES I SHADOW (learn_in_shadow, default "off"): i shadow
  kan denna regulator aldrig stänga rumsfelet - bias tickade +0,02/15 min
  monotont när rummet låg under mål (natten 1/12: +0,12 -> +0,34, band -15
  nått +1,04 tidigare). p_bal lär vidare: balanseffekten per band är en
  husegenskap, oberoende av vem som styr.
- SETTLE-FRYS EFTER BÖRVÄRDESBYTE (settle_s, default 2 h): felet efter ett
  målbyte är en transient (återhämtning), inte bias-brist (1/12 11:50:
  fel +0,40 -> bias +0,02 mitt i återhämtningen 12 -> 23). Gäller även
  HA-lägespaketets natt-/jobbbyten: bias lär bara i kvasi-jämvikt.
- NÄTFELSVAKTEN KRÄVER FLÖDE (netfault_flow_lh, 20 l/h): med EGEN ventil
  stängd kyler stagnerande vatten vid T1-givaren och T1 kollapsar (1/12
  10:46: 67,4 -> 38,2 C klassades felaktigt som fjv-nätfel). Borlänge-
  felet 26/11 (74 -> 66,5 vid normalt flöde) triggar vidare.
- TAPPSTOPP-BACKUP DELAD (power_backup_kw, 12 kW): färsk tappmätare som
  säger 0.0 + effekt under 12 kW = radiatorlast, inte tapp (1/12
  12:00-12:09: återhämtning 8,3-10 kW / 219-237 l/h loggades som tio
  "tappstopp"-rader). power_skip_kw (8 kW) gäller bara när tappflödet
  är okänt (mätare borta). Värmare-laddning (1/12 07:30: 14,5 kW / 483
  l/h vid mätare 0.0) gaterar fortfarande.

v0.23 (1/12 2026, eco-läge: schema i MRH, optimal start, felsäker fallback):
- CMD/NEXT_TARGET - HA SKICKAR AVSIKT, INTE UTFÖRANDE: vid schemalagda
  byten sänder HA BÅDE cmd/setpoint (aktuellt mål) OCH cmd/next_target:
  JSON {"target_c": 23.0, "at": "05:30"} = dagligen återkommande, eller
  {"target_c": 23.0, "deadline": "2026-12-24T05:30"} = engång. Enbart
  cmd/setpoint (manuell slider, "borta") RENSAR schemat: manuellt vinner
  tills nästa schemalagda byte. Ingen minuts-push från HA längre.
- OPTIMAL START: MRH räknar själv ut när återhämtningen ska börja:
  eta = max(0, nästa mål - rum) / k_upp[band] + prewarm_margin_s. När
  nu + eta >= deadline byter MRH setpointet internt (settle-klockan från
  v0.22 slår, reglercentralen + P-led gör jobbet). Ingen puls från HA
  krävs: återgången från natt-/jobb-eco ÖVERLEVER att HA ligger nere.
- FELSAKER FALLBACK: engångs-deadline som passerat med mer än
  fallback_grace_s (2 h) utan nytt mål => schemat släpps och setpointen
  sätts till fallback_target_c (23 C) + VARM rad i loggen: ett fel ska
  ge ett varmt hus, aldrig ett kallt. Dagliga "at"-tidslag kan aldrig
  passera permanent => "borta"/semester utan schema påverkas inte.
- K_UPP (K/h per köldfaktorband): frö ur 12°-testet 1/12 (0,7 K/h vid
  köldfaktor +5, avtagande till 0,3 K/h vid -20: överskottseffekten
  kryper i kyla). Interpoleras mellan band. Lärs inte ännu (v0.24-
  kandidat) - justera i config när rumsdata finns.
- MQTT: mqtt-rva-heat/next_target/json (retain): target_c, at/deadline,
  eta_s, deadline_iso + discovery-sensor "MQTT RVA Heat Nästa mål".
- KRAV: v0.22 (settle-frysen) - alla schemabyten fryser bias-lärandet
  i 2 h, så ingen transient matar band-minnet.

v0.24 (5/12 2026, efter kodgranskning inför ESP32-injektorn):
- ESP32-KONTRAKT: nytt topic mqtt-rva-heat/inject/json (retain, QoS1) varje
  cykel: {"temp_c", "influence_c", "mode", "ts", "seq", "valid_s"}.
  Tidsstämpel + löpnummer gör att ESP32:n kan avgöra om värdet är FÄRSKT
  (även efter omstart, då retained-värdet kan vara gammalt). Saknas ute-
  temp eller är publicering av, skickas temp_c = null => ESP32 släpper
  reläet direkt. heartbeat "online" publiceras nu varje cykel (inte bara
  vid connect), så den följer att control_loop faktiskt lever.
- KÖLDFAKTORTERMEN: vindtillägget räknas som Open-Meteos köldfaktor minus
  Open-Meteos EGEN temperatur och läggs på den lokala ute-tempen. Tidigare
  jämfördes OM-köldfaktorn med lokal givare: 2 C lokalt mot -1 C i OM-
  cellen gav -1,5 C influence helt utan vind (gain 0,5).
- ENGÅNGSSCHEMA: släpps vid "switch" även när setpointen redan är målet.
  Tidigare låg det kvar och gav en falsk FELSAKER FALLBACK 2 h efter
  deadline (t.ex. nattmål 19 C höjt till 23 C).
- _next_deadline_ts använder sin now-parameter även för dagliga tider
  (ren funktion, testbar oberoende av klockan).
- KONFIG: lås (_cfg_lock) kring mutation och skrivning, fsync + config.bak.
  En oläsbar config.json (strömavbrott på SD-kort) faller tillbaka på .bak
  i stället för att krascha vid start.
- OPEN-METEO-FALLBACK: ute-temp interpoleras linjärt mellan timvärdena i
  stället för timmens startvärde (inga trappsteg på ~1 C vid timskiftet).
- SÄKERHET: CSRF-vakt - POST och GET /geo/set från en annan webbplats
  (Origin/Referer mot Host) avvisas med 403. MQTT-lösenordet skrivs inte
  längre ut i /setup-sidans HTML (tomt fält = oförändrat).
- SQLite: en commit per cykel (executemany) i stället för en per rad.

v0.25 (efter kodgranskning, punkt 1):
- ÅLDERSGRÄNS PÅ VÄDERDATA: ny config weather.max_age_s (default
  2 x poll_interval_s = 3600 s). Är _state["weather"] äldre skickas en
  tom dict till compute_inject => köldfaktor-, sol- och prognostermer
  blir 0 (Inject = ute + offset) och gammal köldfaktor används INTE som
  bandindex i regulatorn. Loggas en gång via log_change("weather_stale")
  och visas som varning på dashboarden + i /api/state (weather_stale).
- HÅRDVARANS OMRÅDE (granskningens punkt 4): nya injector.hw_min_c/hw_max_c
  (-35/+20, ESP32+digipot). clip_inject klipper nu till SKÄRNINGEN av
  mjukvaru- och hårdvaruintervall, influence räknas efter klippningen,
  och /tuning har fält för hw-gränserna. inject/json får nya fält
  hw_min_c/hw_max_c (befintliga fält oförändrade).

## v1.0.0 (2026-12-07)
- Namnbyte till MQTT-RVA-Heat (MRH), MQTT-prefix `mqtt-rva-heat/`, HA-id `mrh_*`
- v0.26–v0.28: ESP32-status konsumeras av hjärnan (#5), regulator.py-uppdelning (#9), k_upp online (#7), explorer-fönster (#8), OTA i firmware, boost med prediktiv broms

## v1.1.1 (2026-12-11)
- HA-DISCOVERY: `expire_after` på Inject och Influence (3 x CYCLE_S = 180 s).
  Båda topics publiceras bara när `publish.inject = "on"`, så vid avstängd
  publicering låg deras retained-meddelanden kvar och HA visade ett fryst
  värde som såg levande ut (upptäckt vid övergången till shadow 11/12).
  Nu blir entiteterna "unavailable" i stället, med SAMMA 180 s som ESP32:ns
  `valid_s` i `inject_payload` och dess vakthund i firmware — ett kontrakt,
  tre konsumenter. Övriga sensorer publiceras varje cykel och påverkas inte.
- `discovery_cfg()` tar `expire_after` som valfri parameter (default: av).
- Test: `test_discovery_expire_after_inject_v020` (Inject/Influence får
  expire_after, ute/rum/mode/next_target får det inte).

## v1.2.0 (2026-12-12)
- SEKUNDÄRSIDAN IN I MQTT (`sec_fram_c`, `sec_retur_c`): husets EGEN krets
  (RVA -> radiatorerna), till skillnad från primärsidan `t1_c`/`t2_c` som är
  fjärrvärmenätet från Kamstrup-mätaren. Två nya roller + egna topics:
  `mqtt-rva-heat/sec/fram_c`, `.../retur_c` och det härledda
  `.../delta_k` (fram − retur, K).
- Rollerna pekar redan från start på vårt EGET kontrakt, så topicarna är
  desamma idag (Zigbee/HA som producent) och i morgon (ESP32:ns DS18B20).
  Bara producenten byts — HA-entiteter, SQLite-loggen och regulatorn är
  oförändrade. Kopplas rollen till en främmande topic (t.ex.
  `zigbee2mqtt/panna|temperature`) speglas värdet till kontraktet, men BARA
  när ett NYTT värde anlänt: en tyst upprepning varje cykel skulle göra ett
  dött värde evigt "färskt". Pekar rollen redan på kontraktet speglas
  ingenting (vi publicerar aldrig på en topic vi själva prenumererar på).
- HA-discovery: 3 nya sensorer (`Sekundär framledning`, `Sekundär
  returledning`, `Sekundärt ΔT`) med `expire_after = plant.expire_after_s`
  (default 1800 s), längre än inject-kontraktets 180 s eftersom en
  batterigivare rapporterar glest med flit. ΔT får enhet K och ingen
  `device_class` (en skillnad ska inte enhetsomvandlas).
- `plant.expire_after_s` styr både discovery-timeouten och hur gammalt ett
  sekundärvärde får vara innan det slutar loggas (`sample_max_age`).
- Sekundärsidan är OBSERVATION: den går inte in i `compute_inject` eller
  `auto_regulate`. Regulatorn är orörd i den här versionen.
- Test: 5 nya i `tests/test_regulator.py` (roller/kontrakt, discovery,
  spegling + ΔT, eko-vakten, död givare, "når aldrig regulatorn").

## v1.2.1 (2026-12-12)
- GALLRING AV OKÄNDA ROLLKOPPLINGAR: `load_config()` tar bort `topics`-nycklar
  som inte finns i `ROLES` och skriver tillbaka den städade filen direkt.
  Bakgrund: en roll som döpts om (`fjv_energy_kwh` -> `fjv_energy_mwh`) lämnade
  kvar sin koppling för alltid. Den var OSYNLIG i `/setup` (som renderas ur
  `ROLES`) men prenumererades på, loggades i stdout och räknades i
  "N rollkopplingar" — och eftersom `save_config` skriver hela diktet skrevs
  den tillbaka nästa gång regulatorn lärde något. Manuell städning var alltså
  verkningslös. Nu städas den vid inläsning, med en varningsrad per nyckel.
- `prune_stale_roles(cfg)`: ren funktion (testbar utan fil), robust mot saknad
  eller feltypig `topics`.
- Test: `test_load_config_prunes_unknown_roles_v121` (bort ur minnet OCH filen,
  riktiga kopplingar orörda, ingen omskrivning när inget skräp finns) och
  `test_prune_stale_roles_keeps_roles_v121` (ren funktion + skräpig input).

## v1.2.2 (2026-12-11)
- BAKGRUNDSBILD I WEBB-UI: `static/bg-winter.jpg` (1280x720, 90 kB, latt
  oskarp) som sidobakgrund pa ALLA sidor - inte som sidhuvud och inte som
  `<img>` i markup. Eget `body::before`-lager med `position:fixed` och
  `z-index:-1` i stallet for `background-attachment:fixed`: iOS behandlar
  "fixed" som "scroll" och stracker da bilden over hela den scrollbara
  hojden. Ett morkt gradientlager ovanpa bilden haller kontrasten; korten
  ar ogenomskinliga och texten vit som forut.
- `.jpg` vitlistad i `_STATIC_TYPES` (image/jpeg). Utan den gav
  `/static/bg-winter.jpg` 404 och CSS:en hade pekat pa en fil som aldrig
  kom fram.
- Test: `test_webapp_winter_background_v122` (bakgrund, inte `<img>`,
  inget `background-attachment`), `test_static_winter_background_v122`
  (route 200 + image/jpeg) och en utokad statisk-filer-kontroll.
- OBS: bakgrunden syntes inte i den haer versionen - CSS:en escapades av
  Jinja. Se v1.2.3.
- README omgjord för att fungera på mobil: ingen tabell (GitHub scrollar
  tabeller i sidled på telefon), kortare rubriker, arkitekturdiagrammet ritat
  smalt nog att rymmas utan horisontell scroll.
- Ny sidhuvudsbild `docs/img/hero-winter.jpg` (1600x900, 16:9, 240 kB).
  Motiv: rött timmerhus med varma fönster i snölandskap. Fotostil, inte
  illustration. Kontrollerad nedskalad till 390 px bredd — motivet läses
  fortfarande tydligt, vilket är telefonbredden GitHub mobil använder.
- Badge-rad: CI för `test.yml` och `docker-image.yml`, senaste tagg, licens.
- Referenslistan delad i punktlista med kortfattade beskrivningar i stället
  för en 14-radig tabell med långa länktexter.
- `regulator.py` orörd. I `app.py` bara CSS-blockets body-regel och en
  vitlistad filändelse — ingen route, ingen logik, ingen reglering.

## v1.2.3 (2026-12-11)
- BUGGFIX: CSS:en HTML-escapades, sa bakgrundsbilden fran v1.2.2 syntes
  aldrig. `<style>` ar ett raw-text-element i HTML - entiteter avkodas inte
  inuti det. Med `autoescape=True` blev `css=CSS` till
  `url(&#34;/static/bg-winter.jpg&#34;)` och `content:&#34;&#34;`, alltsa ogiltig
  CSS: webblasaren KASTADE hela `background-image`-deklarationen och
  genererade aldrig `::before`-elementet. Ingen 404, inget konsolfel, inget i
  loggen - bara tomt. Filen, vitlistningen och bilden var ratta hela tiden.
  Fix: `css=Markup(CSS)` (CSS:en ar en modulkonstant utan anvandarinput).
- Samma escape har funnits sedan v0.20 och gjorde `"Segoe UI"` till
  `&#34;Segoe UI&#34;` i `font-family` - tyst, den foll bara tillbaka pa
  `system-ui`. Forst nar en quote blev livsviktig syntes den.
- Test: tva nya tester jamfor den RENDERADE style-blocket i stallet for att
  leta efter sokvagen nagonstans i dokumentet. Inga `&#`-entiteter far
  finnas, och `url("/static/bg-winter.jpg")`, `content:""` samt
  `"Segoe UI"` maste sta ordagrant. Det gamla testet var gront medan
  CSS:en var oanvandbar.
- `regulator.py` orord. I `app.py` fem rader kod (ett `Markup()`-omslag).

## v1.2.4 (2026-12-11)
- GLASFALT: korten och inmatningsfalten ar genomskinliga
  (`rgba(28,31,38,.58)` respektive `rgba(255,255,255,.07)`) med
  `backdrop-filter: blur(18px) saturate(140%)`, sa vinterbilden lyser igenom
  men texten behaller kontrast. Blurren ar det som gor det lasbart - den
  suddar motivet bakom texten i stallet for att morka det. Bottennav, chips
  och hero foljer samma princip. `.warn`/`.ok` ar ocksa alfabaserade nu.
- TYPSNITT: riktig stack i stallet for bara `system-ui` -
  `ui-sans-serif, system-ui, -apple-system, "Segoe UI Variable Text",
  "Segoe UI", Roboto, ...` - plus `-webkit-font-smoothing:antialiased`,
  negativ teckenbredd pa rubriker och stora tal, `tabular-nums` pa varden.
  Ny fargvariabel `--ink` (#f3f5fa) for texten, `--mut` for sekundart,
  `--gold` (#f6c453) for accenter. Fokusring via `box-shadow` i stallet for
  `outline`, sa den foljer rundade horn.
- BUGGFIX: inställningssidan kravde sidledsscroll for att na topic-falten.
  Orsaken: `td,th{white-space:nowrap}` + `table{display:block;
  overflow-x:auto}` - rollkopplingarna ar ett FORMULAR men lag i en tabell,
  sa faltcellen tvingades utanfor skarmkanten. Nu `table.roles`: staplade
  rader (roll, hjalptext, falt), `width:100%` pa falten, `white-space:
  normal`. Dessutom `table.wrap` for langa topic-namn, och under 600 px far
  ingen cell `nowrap` alls.
- `theme-color` och PWA-manifestets `background_color`/`theme_color` foljer
  den nya bakgrunden (#0f1013) i stallet for #121212.
- Test: `test_glass_fields_and_typography_v124` och
  `test_setup_roles_is_a_form_not_a_scrolling_table_v124`.
- BUGGFIX 2: aven TOPIC-LISTAN kravde sidledsscroll. Fyra kolumner varav en
  ar ett formulär (select + knapp) - med `nowrap` blev raden bredare an
  skarmen och "Anvand" ham utanfor. Nu `table.topics`: staplade rader
  (topic i monospace, varde, tid, sedan formuläret pa egen rad med
  `flex`), och en riktig tabell fran 820 px.
- `regulator.py` orord. Ingen route, ingen logik andrad.

## v1.2.5 (2026-12-11)
- SIDHUVUDET ar en egen glasbar: `position:sticky`, centrerat innehall,
  `rgba(15,16,19,.55)` + `backdrop-filter: blur(18px)`, tunn underkant och
  `env(safe-area-inset-top)` for telefoner med urtag. Tidigare lag titeln
  direkt pa bilden utan bakgrund - den sag ocentrerad ut for att det inte
  fanns nagon yta att centrera mot.
- KNAPPARNA ar glas, inte guld. Guld ar en accent som bara betyder nagot:
  valt lage i `.setbtns button.cur` och `button.primary`. Innan var varje
  knapp solid guld, aven de ovalda - tio gula knappar pa en sida ar tio
  gula knappar for mycket.
- Test: `test_header_is_a_centered_glass_bar_v125`,
  `test_buttons_are_glass_not_solid_gold_v125`.
- `regulator.py` orord. Ingen route, ingen logik andrad.

## v1.2.6 (2026-12-11)
- RETAINED AR INTE EN MATNING. Rollmeddelanden som anlander med `retain`-flaggan
  satt pa LEVERANSEN ignoreras nu. Flaggan ar 1 bara nar brokern skickar ut ett
  sparat meddelande for att en klient precis prenumererade
  (MQTT-3.3.1-8/-9); en vanlig publicering till en befintlig prenumerant
  kommer alltid med retain=0.
- Bakgrund: tva sekundarrollerna visade 61,40/41,00 grader utan att nagon givare
  fanns. Det var kvarglomda retain-varden fran en tidigare koppling. De
  levererades om vid varje ateranslutning, stemplades med ankomsttiden och sag
  farska ut i hela `plant.expire_after_s` (30 min) - och dök upp igen vid nasta
  omstart. Exakt den fallan `expire_after` finns for att tappa, fast pa vara
  egna indata. Injektionssidan hade redan regeln ("a retained value after a
  reboot does not count until a new seq arrives"); nu bada.
- En varningsrad per topic i loggen, med kommandot som rensar den.
- `docs/MQTT-contract.md`: nytt avsnitt "Retained is not a measurement" med
  MQTT-referensen och ett ratt/fel-exempel for HA-automationen.
- Test: `test_retained_replay_is_not_a_measurement_v126`.
- `regulator.py` orord. Ingen route andrad.

## v1.2.7 (2026-12-12)
- HERO anvander var egen vinterbild i stallet for den separata
  vektorillustrationen (`static/hero.svg` anvands inte langre i markup).
  Bilden ar narmare beskuren (`scale(1.22)`), mjukt oskarp (`blur(1.6px)`) och
  nedtonad (`brightness(.72)`) sa den inte konkurrerar med siffrorna, och
  overlayen ar en radial gradient (0,10 / 0,45 / 0,86) som morknar mot
  kanterna. Mittstoppet sanks fran 0,55 till 0,45: overlayen, inte brightness,
  var det som gjorde panelen nästan svart - snon hamnade pa ~66/255.
- INNE/UTE star centrerade i tva lika stora halvor (`flex:1 1 0`) med en tunn
  delare mellan, i stallet for att hanga i vansterkanten. Panelen ar 176 px
  hog i stallet for 200, sa den inte tar hela forsta skarmen.
- `static/sw.js`: offline-tillgangarna byter `hero.svg` mot `bg-winter.jpg`,
  CACHE bumpad till v29 sa gamla cachade skal inte ligger kvar.
- Test: `test_hero_uses_own_photo_centered_v127`, plus uppdaterade
  `test_webapp_dashboard_mobile_v020` och de tva bakgrundstesterna (bilden ar
  nu bade sidobakgrund i CSS och hero-bild pa Hem - pa alla andra sidor bara
  CSS).
- `regulator.py` orord.

## v1.2.9 (2026-12-12)
- TAPPSTOPP-RADEN LJUGER INTE LANGRE. Den skrev ut effekt, primarflode och
  tappvatten som tre likvardiga kriterier, fast bara ett av dem utloste
  pausen. Nu visas bada sidorna med sin EGEN alder:
  `tappstopp: primarsida 3.4 kW / 100 l/h (16 s) - tappvatten 0.90 m3/h (95 s)`
  Aldern ar hela poangen: tappmataren (wmbus) sander var ~100 s medan
  Multical 402 sander var 16:e, sa vardena ar aldrig samtidiga. Ett
  tappvarde som ar 95 s gammalt ar inte en matning av samma sekund som
  effekten - och 3,4 kW kan bara varma ~59 l/h, inte 903.
- EN RAD PER TAPPSTOPP, inte en per cykel. Meddelandet inneholl tidigare
  live-siffror, och `log_change` dedupar pa hela strangen - sa dedupen slog
  aldrig till. ~51 handelser blev 116 rader i en 26-timmarslogg. Nu loggas
  overgangen med `_log_states["tap_prev"]`, medan natfel-/vadrings-/
  kaminraderna behaller sin dedupe.
- FORSTA-VARDET-RADEN formateras med `{:g}`, sa `37.050000000000004` blir
  `37.05`. Samma tal, men bara det ena gar att lasa.
- Ny ren funktion `tap_gate_msg()` (testbar utan MQTT/tradar) och test
  `test_tap_gate_message_shows_both_sides_with_ages_v129`.
- `regulator.py` orord: inga trosklar, ingen logik, inget larande andrat.
  Fragan om att vanda prioriteten till primarsignaturen (16 s i stallet for
  100 s) ligger kvar som separat beslut.
## v1.3.0 (2026-12-12)
- DHW-GRINDEN VÄND: fjv-effekten är primär indikator, tappmätaren är stöd.
  Mätt på 6,1 dygn HA-historia (7–13/12, 7 991 minutvärden):
  - Utan acc-tank är tappvattnet en momentan last i värmeväxlaren: 34
    händelser, 20–58 kW vid 385–1072 l/h, 1,3 kWh styck, **7,6 % av
    dygnsenergin** (44 av 579 kWh). Husets uppvärmning ligger på p50 4,1 kW och
    p95 6,9 kW, så en spik över 12 kW kan bara vara tappvatten.
  - Tappmätaren mäter **allt** vatten. 73 % av de minuter den visar flöde
    ligger primäreffekten under 8 kW (median 4,2 kW), och flödet i de minuterna
    (0,45 m3/h) är samma storlek som vid riktiga tapputtag (0,70). En
    toalettspolning går inte att skilja från en dusch på siffran.
  - Gammal regel gatede **74 min/dygn**, den nya **23 min/dygn** — och missar
    0 av de 34 händelserna.
- Korskorrelation effekt/tapp toppar vid **lag 0** (+0,55): det har aldrig
  varit en tajmingfråga. Tappmätaren är i fas, men fel specifik. Uppmätt
  kadens: `fjv_effekt` 62 s (IR-ögat), vattenmätaren 97 s.
- Ny nyckel `auto.power_tap_kw` (12 kW). `power_backup_kw` läses bara som
  bakåtkompatibel fallback i `load_config`, så en handjusterad gammal tröskel
  följer med i stället för att tyst ersättas av default.
- Fallback-ordning: effekt saknas → tappflödet ensamt; tappmätare saknas →
  `power_skip_kw` (8 kW) som v0.19.
- **Test som bytte svar:** `test_dhw_gate_tapflow_primary_v019` hette "gaterar
  även när fjv-effekten är låg" och krävde `pw_tap is True` för 3,1 kW +
  0,12 m3/h. Samma indata ger nu `False`, med motiveringen i testet: 3,1 kW
  kan bara värma ~53 l/h.
- Nya tester: `test_dhw_gate_primary_signature_v130` (tre verkliga fall ur
  loggen: 3,4 kW/0,903 → nej, 20,8 kW/0,0 → ja, 31,6 kW/0,464 → ja) och
  `test_power_tap_kw_migrates_from_backup_key_v130`.
- `docs/How-it-works.md` beskriver den nya prioriteringen med mätserien.

## v1.4.0 (2026-12-14)
- KAMIN-/SOL-EPISOD PÅ NIVÅ, INTE LUTNING. Lutningsvakten
  (`auto.learn_slope_max_c_h`) ser bara **flanken**. Mätt på Do6LmxBv 7–13/12
  (Ngenic-innegivaren): brasan tändes ~15:45 den 12:e, rummet låg 24,1–24,75 °C
  i **12,4 h** över dödbandet, och lutningen i platån var ~0. Vakten loggade
  sex korta fönster (18:57, 21:35, 07:03, 10:52, 15:58, 18:35) och ingenting
  emellan. Simulering mot samma serie (börvärde 22,5, `learn_rate` 0,05,
  `learn_interval_s` 900, `max_correction_c` 3,0):
  - som koden såg ut: **3 pausade av 62 lärticks → bias −3,00 °C (klippet)**
  - med episoden: **46 pausade av 62 → bias −0,32 °C**
  Det var alltså inte en störande loggrad: hela bandminnet för köldfaktorn
  raderades av ett fel som inte var vårt.
- Ny mekanism i `regulator.py` (`_kamin_episode`):
  `kamin_lift_c` 0,6 · `kamin_confirm_s` 1800 · `kamin_release_s` 1800 ·
  `kamin_max_s` 43200. Episoden öppnas när rummet legat över börvärde +
  dödband + `kamin_lift_c` i 30 min, pausar bias **och** balanseffekt, och
  släpps först när rummet legat i dödbandet i 30 min. Onsetsfasen pausar
  också: 30 min utebliven inlärning är gratis, 30 min felaktig är det inte.
- TAKET `kamin_max_s` är poängen: en riktig överhettning (vår bias är för hög)
  går aldrig tillbaka in i dödbandet av sig själv, så efter 12 h släpps
  episoden och bias lärs ned som vanligt. En brasa går tillbaka. Det är
  tidskonstanten, inte lutningen, som skiljer dem. Ett utlöst tak öppnar inte
  en ny episod förrän rummet varit i dödbandet igen.
- **ROLLEN `kamin_on` ÄR BORTTAGEN.** Ingen MQTT-toggle: en manuell
  `input_boolean` kan glömmas kvarlämnad (retained "1" i timmar) och pausar då
  inlärningen i onödan. Gamla `config.json`-kopplingar städas automatiskt av
  `prune_stale_roles()` (v1.2.1), och HA-exemplet i `examples/ha_extras.yaml`
  lär inte längre ut någon knapp.
- **SOLPROGNOSEN ANVÄNDS — men bara som etikett.** `auto.solar_wm2` skickas in
  i `auto_regulate`. Prognosen är global horisontalstrålning, 25–50 W/m² i en
  Borlänge-december, vilket ligger under energibalansens ±1,5 kW-brus. Mätt:
  residualen `0,154·(rum − ute) − P` slår till sju timmar i sträck på 12-09
  natt när huset låg **20,2 °C** — alltså felriktning. Den kan därför inte vara
  detektorn. Över `kamin_solar_wm2` (15 W/m²) byter loggraden bara namn till
  "sol eller kamin/ugn?" så man vet om det är värt att gå och titta på
  braskaminen. Åtgärden är identisk: rumstemperaturen är inte orsakad av vår
  `inject`, så bias ska inte lära.
- Loggen går från sex rader per episod till två: en när den öppnas, en när den
  släpps, med topp och varaktighet.
- 8 nya tester: platå-öppning utan lutning, 8 h platå utan en enda lärticks,
  släpp efter lugn, att ett vanligt börvärdesteg inte öppnar episoden, taket,
  överlevnad över omstart, sol-etiketten, samt att rollen och HA-exemplet är
  borta.

## v1.4.1 (2026-12-14)
- **AUKTORITETEN HÖJD: `max_correction_c` 3,0 → 10,0 K.** `corr` är hur många
  grader vi fejkar om utetemperaturen (`influence = inject − ute`). Genom
  kurvan blir det:
  `10 K · 0,75 (¾-blenden, rad 70 = 1) · 1,30 (S1 = 13) = ±9,75 K framledning`.
  Med 3,0 var hela auktoriteten **±2,9 K framledning** — medan Ngenic flyttade
  **19 K** under brasan 12/12 (TVw 38 → 19 °C, primärflödet 180 → 14 l/h). 3 K
  kunde inte stänga en radiator; huset hade fortsatt värmas under hela brasan.
- **Taket är inte styrkan.** Med `k_p` 0,5 ger ett fel på 2 K bara 1 K
  korrigering. Det är `bias` (den långsamma inlärningen, 0,05·fel per 15 min)
  som tar korrigeringen till taket. Höjningen ger alltså rum åt inlärningen,
  inte åt P-ledet — och det är därför kamin-episoden i v1.4.0 måste vara på
  plats först: utan den vindar bias upp/ner av en brasa.
- **`max_power_correction_c` (3,0 K) är ny och egen.** Den inre effektslingan
  arbetar i minuter, inte timmar, och fick tidigare sin klamning av
  `max_correction_c` av bara farten. Den behåller 3,0 K: ett brusigt
  effektvärde ska inte kunna kasta hela framledningen.
- **Migrering:** står det exakt 3,0 i en befintlig `config.json` är det den
  gamla defaulten (inte ett handjusterat värde), så `load_config` höjer den
  till 10,0 och loggar det. Alla andra värden lämnas i fred.
- 4 nya tester: auktoriteten räknad hela vägen till framledning (9,75 K),
  att taket nås via bias och inte via `k_p`, att innerslingan behåller sin
  egen klamning, och migreringen (3,0 → 10,0; 5,0 och 0,5 orörda).
- `test_persistent_cold_band_converges_and_clips` uppdaterad: den kunde
  tidigare bara se det gamla 3,0-taket. Nu verifieras både att bias tar sig
  förbi 3,0 **och** att klamningen fungerar när taket sätts lågt.

## v1.5.0 (2026-12-14)
Tre saker som gör att regulatorn kan använda den auktoritet v1.4.1 gav den —
och som tar bort de sätt den kunde ljuga på.

- **INTERPOLERAT BANDMINNE.** Uppslaget var `bias = bands[int(kold // 5) * 5]`,
  en stegfunktion: `kold` −5,1 gav band −10:s värde och −4,9 gav band −5:s.
  Det är ett **hopp** i korrigeringen vid varje bandgräns, och minnet har
  mångdubbelt P-ledets auktoritet (`k_p` 0,5 mot upp till 10 K bias) — en natt
  som driver över −5,0 °C fick framledningen att hoppa flera grader. Nu
  interpoleras linjärt mellan bandets undre gräns och nästa bands
  (`_bias_at`), så kurvan är kontinuerlig över gränserna. Vid `frac = 0`
  returneras bandets eget värde, så allt som ligger exakt på en bandgräns är
  oförändrat. Utanför det inlärda området trappas det ned mot 0 (okänt band =
  ingen inlärd korrigering).
- **ANTI-WINDUP.** Står korrigeringen redan på taket i den riktning felet
  pekar slutar `bias` att integrera. Förut klipptes den bara, vilket med 10 K
  tak betyder att varje extra steg under en lång avvikelse blir en skuld som
  ska betalas tillbaka i veckor. Nu stannar den där den kan göra nytta.
- **KAMIN-UTSLAG (`kamin_deflect_gain`, 5,0).** Under en kamin-/sol-episod är
  rumstemperaturen inte vår. Då räcker det inte att pausa inlärningen — vi
  måste också **backa**. Med `k_p` 0,5 gav 1,7 K över börvärde 1 K
  korrigering; Ngenic tog 19 K framledning under brasan 12/12 (TVw 38 → 19 °C,
  primärflödet 180 → 14 l/h). Nu ger episoden
  `corr = −min(tak, 5,0 · (rum − börvärde))`, alltså **−8,5 K** vid 1,7 K över.
  Utslaget går **utanför** `bias`, kan aldrig läras in, och försvinner när
  episoden släpps.
- Styrning-sidan visar nu episodens utslag och auktoriteten räknad hela vägen
  till framledning (`±10 °C ≈ ±9,8 °C framledning`), så man ser vad taket
  betyder i praktiken.
- 6 nya tester: bandminnets kontinuitet över gränsen (inkl. `frac = 0`,
  halvvägsvärden och nedtrappning utanför tabellen), interpoleringen genom
  `auto_regulate`, kamin-utslaget (storlek, frigöring, tak, att det aldrig
  värmer) och anti-windup i båda riktningarna. Tre befintliga tester
  uppdaterade där den gamla klippningen nu ersatts av anti-windup.


## v1.6.0 (2026-12-14)
- **KURVKOMMISSIONERING.** Målet är att RVA:n ska ha rätt kurva så att
  regulatorn bara behöver gasa och bromsa. Ny ren funktion
  `commission_curve()` räknar om det inlärda bandminnet till RVA:ns **egna**
  parametrar och visar resultatet på Hem:

  | Rad | Vad | Register |
  |---|---|---|
  | 60 | lutning S1 (x10; 13 = 1,30) | 3.15 |
  | 64 | parallellförskjutning, -4,5...+4,5 K | 4.14 |

  Matematiken: med `corr = a + b*(20 - TAgem)` blir `TVw_var` identisk med
  RVA:ns egen formel om `P = 0,75*S*a` och `S' = S*(1 + 0,75*b)`. En konstant
  del blir parallellförskjutning, en temperaturberoende del blir lutning.
  **Vi kan bara flytta kurvan parallellt** via QAC31-emuleringen - lutningen
  sitter i rad 60 och måste ställas på enheten.
- Två svar beroende på om minnet lutar: `|dS1| < 0,5` ger bara rad 64, och då
  är `P = 0,75*S*medel(corr)` (huset ligger rätt i hela registret). Annars
  rad 60 och 64 som ett **par**, där den raka linjens intercept blir P.
  Eftersom interceptet är värdet vid TAgem = 20 C - lätt att feltolka -
  skickar funktionen alltid med en tabell över vad ändringen gör vid
  -20...+5 C utetemperatur. Negativ delta = lägre framledning.
- Verifierat mot det kända felet: ett plant bandminne på -1,33 C ger
  rad 64 = **-1,3 K** över hela registret - dvs precis det stående fel vi mätte
  upp (`room = 21,94 + 0,092*outdoor`, ca 2 400 kr/år).
- Nya nycklar i `auto` för RVA:ns faktiska läge: `rva_s1` (13,0),
  `rva_shift_k` (0,0), `rva_shift_max_k` (4,5), `rva_s1_min` (2,5),
  `rva_s1_max` (40,0). Verktyget räknar **relativt** nuvarande läge, så en
  andra justering räknas därifrån och inte från noll.
- Rapporterar också `left_for_regulator_k`: hur mycket som återstår för
  regulatorn att gasa och bromsa med när kurvan är kommissionerad.
- 6 nya tester: plant minne ger bara förskjutning (och rätt K), lutande minne
  ger par med temperaturberoende delta, att den vägrar gissa på för få band,
  klämning mot RVA:ns gränser (rad 64 +/-4,5 K, rad 60 2,5...40,0), att den
  räknar relativt nuvarande läge, och att Hem-sidan visar blocket.


## v1.6.1 (2026-12-14)
- **INFLUENCE AR INTE KORRIGERINGEN.** `influence = inject - ute` ar summan av
  `offset + vind + sol + prognos - corr`. Matt pa `sensor.mqtt_rva_heat_influence`
  8-13/12 (991 prover): |influence| lag over 3 K **40,6 %** av tiden, over 5 K
  24,4 %, och nadde **8,14 K** - trots att `corr` var klippt vid 3. Det var
  alltsa inte regulatorn som gjorde de 8 graderna, och det gick inte att se av
  siffran. Uppdelningen finns nu i koden och i UI:t:
  - `compute_inject_parts()` returnerar `(inject, influence, delar)` med varje
    terms bidrag (`offset`, `vind`, `sol`, `prognos`, `bas`).
    `compute_inject()` ar kvar som tunn wrapper med samma signatur som forut.
  - Hem-sidan visar raden `influence = offset -1,00 + vind -8,00 + sol +0,20
    ... - regulator -3,00 = -7,30 C`, sa man ser om en stor influence ar
    vinden eller regulatorn.
  - Delposterna publiceras som JSON pa `inject/parts` (retain) sa de gar att
    grafa i HA. Influence ensam sager inget om VILKEN term som drog.
- Exemplet ar inte hypotetiskt: med `koldfaktor_gain = 1,0` ger en vindkyla pa
  8 K hela -8 K pa influence utan att regulatorn ror sig. Ar det sa, ar det
  `koldfaktor_gain` som ska ned, inte kurvan som ska flyttas - och
  kommissioneringsverktyget i v1.6.0 kommer att se vindtermen som brus i
  bandminnet.
- 3 nya tester: uppdelningens matematik (att delarna summerar till influence),
  att vindtermen ensam kan forklara de 8 graderna (och hur den skalas med
  `koldfaktor_gain`), samt att Hem-sidan visar termerna.

- v1.6.2: den gamla lutningsraden håller tyst när en kamin-/sol-episod är
  öppen. 14/12-logen visade "inlärning pausad: kamin/ugn? rumstemp stiger mer
  än 0.3 C/h" tre gånger på 53 minuter (06:47, 07:30, 07:40) — tre separata
  utslag, för nyckeln "slope" rensas varje gång vakten släpper. Det var ren
  loggbrus: i shadow-läge är `bias` redan fryst, och `balanseffekten` lärde
  inte heller (fel +0,4 C, utanför dödbandet). Nu finns en rad när episoden
  öppnas och en när den släpps.


## v1.7.0 (2026-12-14)
- **RUMSGIVAREN BLIR ALDRIG TRÅDAD.** Bindande: ingen trådad rumsmätare
  kommer att sättas upp. Den som finns är trådlös och rapporterar vid ändring
  — uppmätt 0,2 °C upplösning och median 50 min mellan proverna
  (`zigbee2mqtt/Matsal-Kök`). Allt som kräver fin rumsupplösning måste bort,
  inte skruvas på.
- **`avg_window_s` 1800 → 10800 (3 h).** Fältfiltret måste spänna flera
  prover. Med 30 min rymdes 0–1 prov, så kravet `len(hist) >= 2` föll och
  regulatorn använde det **momentana** kvantiserade värdet — 0,2 °C rakt in i
  `k_p`. 3 h ger 3–4 prover vid 50 min kadens. För ett hus med 48 h
  tidskonstant är 3 h filtrering ingenting.
- **`learn_slope_max_c_h` 0,3 → 0,8, med kvantiseringsgolv.** Ett 0,2 °C-steg
  i ett 45-minutersfönster är **0,27 K/h**, så tröskeln 0,3 betydde i
  praktiken "ett kvantsprång för 20 min sedan". Det är därför 14/12-logen
  visade `kamin/ugn?` tre gånger på 53 minuter (06:47, 07:30, 07:40) — tre
  utslag av givarens kvantisering, inte tre brasor.
- Ny nyckel **`room_res_c` (0,2)**. `auto_regulate` lägger ett golv på
  lutningströskeln: `2,5 · room_res_c / (slope_window_s/3600)`. Med 0,2 °C och
  45 min blir det **0,67 K/h** — tröskeln kan aldrig ställas under vad givaren
  kan upplösa. Med en bättre givare faller golvet automatiskt (0,0625 °C ger
  0,21 K/h, då gäller configen igen), och `room_res_c = 0` stänger av golvet.
- Loggraden skriver den **effektiva** tröskeln och varför, inte configens
  råvärde.
- 3 nya tester: att golvet räknas rätt (och faller med bättre givare / utan
  känd upplösning), att **ett** kvantsprång inte pausar inlärningen men tre
  gör det, samt att defaultvärdena är dimensionerade för en långsam trådlös
  givare (fönstret ger medel av tre prover, inte det momentana värdet).
- Konsekvens för resten: kamin-episoden (v1.4.0) är redan nivåbaserad och
  behöver ingen lutning, och kurvkommissioneringen (v1.6.0) arbetar i
  dygnsmedel — båda är oberoende av givarens upplösning. Lutningsvakten är nu
  bara en grov backstop för den fallande flanken.

- v1.7.0 (forts.): kamin-utslaget räknas nu **före** dödbandsreturen och
  tillämpas även där. Med ett 3-h-medel kan rummet vara 2,4 K över börvärde
  medan det filtrerade felet ligger inom dödbandet — och då tog
  dödbandsreturen bort hela utslaget medan värmen fortsatte för fullt.
  Episoden döms på det **momentana** rumvärdet (ett kaminlyft är minst 0,6 K =
  tre kvantsprång, så kvantiseringen drunknar), medan bias (±0,3 K) ser det
  filtrerade `ar`. Små beslut filtreras, stora gör det inte.


## v1.7.1 (2026-12-14)
- **RÄTTELSE av v1.6.1.** Din `injector`-konfig har `offset_c = 0.0`,
  `koldfaktor_gain = 0.0`, `solar_gain = 0.0`, `pre_gain = 0.0`. Då är
  `influence = inject − ute = −corr` **exakt** — det finns ingen vindterm,
  ingen solterm, ingen offset. Min förklaring i v1.6.1 ("det var vinden, inte
  regulatorn") gäller alltså **inte** din konfig, och den tas tillbaka.
  Det som står kvar är att influence-serien 8–13/12 nådde ±8,1 K medan
  `max_correction_c` var 3,0 — vilket inte går ihop om gains var 0 också då.
  Serien kan därför inte användas som bevis för någondera sidan: antingen var
  configen en annan den veckan, eller taket. Det är precis vad uppdelningen i
  v1.6.1 gör möjligt att svara på framöver — `inject/parts` visar varje term
  för sig.
  Notera också att influence-serien **dör** efter 12-11 (2 prover 12-12, 1
  prov 12-13): med alla gains 0 och en stabil `corr` ändras aldrig värdet, och
  då skriver HA ingen ny rad. En platt sensor är inte en trasig sensor.
- **BANDMINNET INDEXERAS PÅ DET SOM DRIVER KURVAN.** Med
  `koldfaktor_gain = 0` får RVA:n bara `ute`, men minnet indexerades på
  **köldfaktorn**. Två dagar med samma `ute` men olika vind hamnade därför i
  olika band och lärde olika saker, fast anläggningen såg exakt samma sak —
  och `commission_curve()` fick en lutning som delvis var vind, inte kurva.
  Ny parameter `band_ref` i `auto_regulate`: anroparen skickar `ute` när
  vindtermen är avstängd, annars `None` (= köldfaktorn, gamla beteendet).
  Interpoleringen och `k_upp` följer samma källa.
- 2 nya tester: att samma `ute` med olika vind hamnar i samma band (och att
  gamla beteendet gäller utan `band_ref`), samt att ett oanvändbart `band_ref`
  faller tillbaka på köldfaktorn i stället för att krascha.


## v1.7.2 (2026-12-14)
- **NYA DEFAULTVÄRDEN NÅR ALDRIG EN BEFINTLIG INSTALLATION.** `merge()` i
  `load_config()` fyller bara **saknade** nycklar. Har `config.json` redan
  `avg_window_s`, `learn_slope_max_c_h` och `max_correction_c` ligger de kvar
  för alltid — hur många nya defaults som helst kan läggas till ovanpå. Det
  upptäcktes på Eriks config 14/12: där stod fortfarande **1800 / 0,3 / 3,0**,
  dvs v1.7.0:s och v1.4.1:s ändringar hade aldrig nått honom, trots att båda
  varit i drift i dagar. Migreringen höjer nu de tre **exakt gamla
  defaultvärdena** (3,0 → 10,0 · 1800 → 10800 · 0,3 → 0,8) och skriver varför i
  loggen. Allt annat är ett medvetet val och lämnas i fred — även bandminnet.
  Mönstret är detsamma som `power_backup_kw → power_tap_kw` (v1.3.0) och
  `max_correction_c` (v1.4.1): **en gammal default är inte en inställning.**
- **KURVKOMMISSIONERINGEN VÄGRAR KOMMISSIONERA ETT KONTAMINERAT MINNE.**
  `commission_curve()` fick `consistent`: en rät linje i (20 − köldfaktor) ska
  förklara bandminnet, annars är minnet inte ett kurvfel utan ett minne som
  lärt sig av brasor och trasiga vakter. Provet är **residualen** (medelavstånd
  till bästa räta linje), inte spridningen.
  - Friska minnen i testerna: residual **0,01** (plant) och **0,06** (lutande).
  - Eriks config: `{-15: +0,74, −10: −2,57, −5: −1,44, 0: −0,07}` → residual
    **1,17 K**, spridning 3,31 K. Minnet säger att huset behöver **mer** värme
    vid −15 än vid −10, vilket ingen kurva kan uttrycka.
  - Utan spärren hade verktyget föreslagit **rad 64 = −0,8 K** — ur ett minne
    som innehåller brasan 12/12. Nu blir svaret `mode: none`, tom tabell och
    beskedet "nollställ det och låt regulatorn lära om".
  - Ett första utkast krävde också **liten spridning** (`≤ max(1,5; 0,45·4,5)`).
    Det var fel och togs bort innan commit: en riktig lutning har per
    definition stor spridning över registret (testfallet ligger på 1,8 K) — den
    regeln hade blockerat precis det verktyget finns för att göra.
- Vyn (`bands_and_status`) visar **ingen** rad 60/64-tabell när minnet är
  inkonsekvent, bara beskedet. Ett förslag man inte kan lita på är värre än
  inget förslag: då ställer man in en kurva efter en brasa och låser in felet i
  enheten, där regulatorn inte kommer åt det.
- 5 nya tester: att de tre gamla defaultsen höjs (och att handjusterade värden
  som 900/3600/7200 s lämnas i fred), att migreringen inte rör bandminnet eller
  `k_p`, att ett inkonsekvent minne ger `mode: none` + tom tabell medan både
  plant och lutande friskt minne passerar, att `consistent` alltid finns med
  (även utan minne, så vyn inte kan krascha på `KeyError`), samt att vyn
  döljer förslaget.


## v1.7.3 (2026-12-14)
- **CHIPEN "Inlärning PÅ (shadow)" LOVADE MER ÄN DEN HÖLL.** Etiketten på Hem
  tittade bara på `auto.enabled` och `injector.mode`. Med `learn_in_shadow`
  `"off"` (default) lär **bias ingenting** (`bias_hold = shadow_freeze`),
  `k_upp` ingenting (kräver `mode == "active"`), och bara **balanseffekten**
  lär vidare. Chippen sa alltså "PÅ" om en inlärning som var fryst — och
  eftersom `bands` dessutom är nollställt ser man inget lärande någonstans,
  vilket är förvirrande på exakt det sätt etiketten ska förhindra.
  - `shadow` + `learn_in_shadow: "off"` → **"Shadow: bara balanseffekten lär"**
  - `shadow` + `learn_in_shadow: "on"` → "Inlärning PÅ (shadow: allt lär)"
  - `active` → "Reglering PÅ (active)", `enabled: "off"` → "Inlärning AV"
- 1 nytt test: att etiketten följer `learn_in_shadow` i alla fyra lägena.


## v1.7.4 (2026-12-14)
- **`docker compose pull` FUNGERAR NU.** Compose hoppar över tjänster som har
  `build:` (`skipped: buildable`). Så länge `build: .` låg i
  `docker-compose.yml` fanns det alltså **ingenting att hämta** — en ny tagg
  kunde se deployad ut utan att vara det, och det var precis vad som hände
  14/12 (imagen `:v1.7.3` innehöll v1.7.2:s kod).
  - `docker-compose.yml` hämtar nu `ghcr.io/eswede/mqtt-rva-heat:latest` och
    innehåller ingen `build:`.
  - Lokal build flyttad till **`docker-compose.build.yml`** (fristående,
    `image: mqtt-rva-heat:dev` + `build: .`, samma container-namn och
    data-katalog — de två är utbytbara).
- **IMAGEN FICK BARA EN TAGG.** `docker/metadata-action` med standardinställning
  gav exakt `v1.7.3` och ingenting annat — ingen `latest`, ingen `1.7`.
  Workflowen anger nu `type=semver,pattern={{version}}`,
  `{{major}}.{{minor}}`, `type=ref,event=tag` och `type=sha`, så en tagg ger
  `1.7.4`, `1.7`, `v1.7.4`, `sha-…` och (`latest=auto`) **`latest`**. Utan
  `latest` kan ingen compose-fil peka på "senaste".
- **VERSIONEN SYNS I LOGGEN.** `Dockerfile` tar `ARG MRH_VERSION` (CI skickar
  taggnamnet) och `app.py` skriver den i första raden:
  `startar: mqtt-rva-heat v1.7.4 - webb på port 8080, …`. Kör man ur källkoden
  står det `dev`. Annars är `:latest` en svart låda: taggen flyttar sig och
  ingenstans står det vad man faktiskt fick.
- README: "Kom igång" visar `docker compose up -d` mot registret,
  `docker compose pull && docker compose up -d` för uppdatering, och
  build-filen för lokal utveckling.
- 1 nytt test som läser de två filerna: huvudfilen får inte innehålla `build:`,
  byggfilen måste göra det. Regeln är för enkel att bryta av misstag.


## v1.7.5 (2026-12-14)
- **DOCKERFILE:N BYGGDES BARA VID TAGG-PUSH.** `docker-image.yml` triggar på
  `push: tags: ["v*"]` och ingenting annat — så en trasig Dockerfile (fel
  `COPY`, glömd `requirements.txt`-rad, `ARG` som inte sätts) upptäcktes först
  när releasen redan var taggad och imagen skulle publiceras. v1.7.4:s
  `ARG MRH_VERSION`/`ENV` byggdes aldrig i CI före merge; den bevisades först
  av tagg-bygget 10:01, i efterhand.
  - Nytt jobb **`docker-build`** i `test.yml`, som körs på varje PR och varje
    push (samma triggers som testerna): bygger imagen med
    `push: false`, `platforms: linux/amd64` (ingen qemu) och
    `cache-from/to: type=gha`.
  - Jobbet **startar också imagen** och läser startloggen. Att bygga är inte
    samma sak som att starta: steget fångar att processen kommer upp, att
    `/data` går att skriva i, att webben lyssnar — och att versionen från
    `build-arg` faktiskt når `app.py`, dvs att `:latest` inte är en svart låda.
    Versionen sätts till `ci-<sha>` i CI, så den kan aldrig förväxlas med en
    riktig release.
  - `docker-build` syns nu bland PR-checkarna, vid sidan av `test` och
    `firmware-compile` — tidigare fanns ingen dockerkontroll alls förrän vid
    release.

## v1.7.12 (2026-12-31)
- **ESP32: nytt kalibreringsfalt `temp_offset_c`** (NVS, via `mqtt-rva-heat/esp32/cmd`, syns i status-JSON). `engage()` räknar nu `qacResistance(t + tempOff)`, så RVA:ns egen avläsning (rad 19, TAakt) stämmer överens med Inject som hjärnan skickar. Uppmätt live: RVA läste ~3,1 °C lågt mot Siemens QAC31-tabellen (#58)
- **Web UI: hint under `offset_c`** i /tuning om att fältet även kan användas för att kompensera RVA:ns display-avvikelse på rad 19 (#57)

## v1.7.13 (2026-12-31)
- **/tuning: nya fält för RVA:ns egna inställningar** — "RVA kurva (rad 17)" (`rva_s1`) och "RVA rad 64 parallellförskjutning (K)" (`rva_shift_k`). Kurvkommissioneringstabellen använder dessa som "Nu"-baseline och är märkt "17 — kurvlutning" / "64 — parallellförskjutning", plus notis att ratten ska stå på börvärdet (#60)

## v1.7.14 (2026-12-31)
- **Fix:** /tuning-fälten `rva_s1` (rad 17 kurvlutning) och `rva_shift_k` (rad 64 parallellförskjutning) sparades i fel config-sektion (`injector`); kurvkommissioneringen läser `auto`, så tabellen visade alltid 13,0/0,0. Nu sparas till rätt sektion (#62)

## v1.7.15 (2026-12-31)
- **Bandminnet följer nu RVA:ns egna ändringar:** när `rva_shift_k` (rad 64) ändras i /tuning skiftas hela bandminnet med −Δ, och när `rva_s1` (rad 17) ändras skalas det proportionellt — inlärningen fortsätter utan att börja om. Skydd via `rva_*_applied`: flera ändringar i rad skiftar bara differensen (#64)
