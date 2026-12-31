/*
 * mqtt-rva-heat injector v2 – ESP32-S3 + MCP41010 + relä som fejkar en Siemens QAC31
 * ==============================================================================
 *
 * VAD DEN GÖR
 *   Hjärnan (mqtt-rva-heat, app.py v0.24) publicerar varje minut en fejkad
 *   utetemperatur på MQTT-topicen mqtt-rva-heat/inject/json:
 *     {"temp_c": 4.25, "influence_c": -1.0, "mode": "active",
 *      "ts": 1796400000, "seq": 812, "valid_s": 180}
 *   Den här sketchen räknar om temperaturen till den resistans en QAC31 skulle
 *   ha, ställer digipoten (MCP41010) så att nätet (digipot || R_p) får den
 *   resistansen, och slår till reläet så att RVA:n ser den fejkade givaren.
 *
 * HÅRDVARA (kretskortet mqtt-rva-heat-inject / EKB16-bygget)
 *   MCP41010 via SPI:  CS = GPIO4, SCK = GPIO18, SI/MOSI = GPIO17
 *                      (GPIO23 finns INTE på ESP32-S3: S3 har GPIO 0-21, 26-48)
 *   Relä via BC547:    GPIO5 HÖG = relä PÅ  = fejkad givare (NO) till RVA
 *                      GPIO5 LÅG = relä AV  = riktig QAC31 (NC) till RVA
 *   Fejkad givare:     digipot som reostat (W–B) parallellt med R_p = 720 Ω
 *                      (1 kΩ || 1 kΩ + 220 Ω)
 *
 * FAIL-SAFE (viktigast av allt)
 *   Reläet är AV, alltså riktig givare till RVA, så fort något är fel eller
 *   osäkert:
 *     - inget färskt värde inom valid_s (vakthund på avsändningstid, ts)
 *     - mode != "active" (shadow = hjärnan provkör bara)
 *     - temp_c == null (hjärnan har ingen ute-temp eller publicerar inte)
 *     - ingen NTP-tid (då går det inte att avgöra om ett värde är färskt)
 *     - hjärnan har skickat "offline" på mqtt-rva-heat/heartbeat (LWT)
 *     - vid uppstart, tills allt ovan är uppfyllt
 *   Vakthunden körs FÖRST i varje varv av loop(). Inget i loop() blockerar,
 *   så den körs även när WiFi eller MQTT ligger nere.
 *
 * KALIBRERING (nytt i v2)
 *   MCP41010 har ±20 % tolerans på 10 kΩ, plus en okänd wiper-resistans.
 *   Mät upp ditt exemplar och skicka värdena hit; de sparas i flash (NVS):
 *     mqtt-rva-heat/esp32/cmd  {"r_ab": 9850, "r_w": 80}
 *   För att mäta: skicka {"test_code": 73}. Digipoten ställs på kod 73 MEDAN
 *   RELÄET ÄR AV (den fejkade givaren är då bortkopplad från RVA, så det är
 *   ofarligt). Mät resistansen mellan QAC_A (R1/R2:s ben mot U1) och GND.
 *   Upprepa för några koder (0, 73, 128, 255) och räkna ut r_ab och r_w.
 *   Test-koden gäller tills nästa giltiga inject-värde kommer.
 *
 * BIBLIOTEK
 *   Arduino-ESP32 core 3.x, PubSubClient 2.8, ArduinoJson 7.
 *   Kortval i Arduino IDE: "ESP32S3 Dev Module Octal (WROOM2)".
 */

#include <WiFi.h>
#include <PubSubClient.h>
#include <SPI.h>
#include <ArduinoJson.h>
#include <Preferences.h>   // NVS: sparar kalibreringen mellan omstarter
#include <ArduinoOTA.h>    // v1.1: OTA-uppdatering över WiFi (kräver QSPI-flash, t.ex. WROOM-1)
#include <time.h>

// ---------------------------------------------------------------------------
// Pinnar
// ---------------------------------------------------------------------------
#define PIN_SCK    18
#define PIN_MOSI   17   // GPIO23 finns inte på ESP32-S3 (det var därför v1 hängde)
#define PIN_CS      4
#define PIN_RELAY   5

// ---------------------------------------------------------------------------
// Hemligheter: secrets.h är gitignorerad, kopiera från secrets.h.example.
// Den ska definiera WIFI_SSID, WIFI_PASS, MQTT_HOST, MQTT_USER, MQTT_PASS.
// __has_include-fallback: CI bygger utan secrets.h (placeholder-värden) så
// kompileringen alltid går igenom – riktiga värden bara lokalt.
// ---------------------------------------------------------------------------
#if __has_include("secrets.h")
#include "secrets.h"
#else
#define WIFI_SSID  "CHANGE_ME"
#define WIFI_PASS  "CHANGE_ME"
#define MQTT_HOST  "CHANGE_ME"
#define MQTT_USER  ""
#define MQTT_PASS  ""
#endif
#ifndef MQTT_PORT
#define MQTT_PORT 1883
#endif
#ifndef OTA_PASS
#define OTA_PASS MQTT_PASS   // samma lösenord som MQTT om inget annat anges
#endif

// ---------------------------------------------------------------------------
// MQTT-topics
// ---------------------------------------------------------------------------
// v0.28: prefix konfigurerbart via secrets.h (MQTT_TOPIC_PREFIX), default nytt namn
#ifndef MQTT_TOPIC_PREFIX
#define MQTT_TOPIC_PREFIX "mqtt-rva-heat"
#endif
#define TOPIC_INJECT    MQTT_TOPIC_PREFIX "/inject/json"   // från hjärnan, varje minut
#define TOPIC_BRAIN_HB  MQTT_TOPIC_PREFIX "/heartbeat"     // hjärnans "online"/"offline"
#define TOPIC_STATUS    MQTT_TOPIC_PREFIX "/esp32/status"  // vår status som JSON (retain)
#define TOPIC_LWT       MQTT_TOPIC_PREFIX "/esp32/lwt"     // vår egen online/offline
#define TOPIC_CMD       MQTT_TOPIC_PREFIX "/esp32/cmd"     // kalibrering och testkod

// ---------------------------------------------------------------------------
// Konstanter för kretsen och logiken
// ---------------------------------------------------------------------------
const float    R_P            = 720.0f;    // 1k || 1k + 220R, ohm
const float    R_AB_DEFAULT   = 10000.0f;  // MCP41010 nominellt (±20 %)
const float    R_W_DEFAULT    = 75.0f;     // wiper-resistans, typiskt 50-125 Ω vid 3,3 V
const uint32_t VALID_S_DEFAULT = 180;      // om hjärnan inte skickar valid_s
const uint32_t VALID_S_MIN     = 90;       // aldrig kortare än 1,5 hjärncykler (60 s)
const time_t   EPOCH_OK        = 1700000000; // time() större än detta = NTP har synkat
const uint32_t MQTT_RETRY_MS   = 5000;     // ett anslutningsförsök var 5:e sekund
const uint32_t STATUS_EVERY_MS = 30000;    // status-JSON var 30:e sekund

// QAC31: temperatur (°C) -> resistans (Ω) var 5:e grad, +20 ... -35 °C.
// OBS: värdena är INTE verifierade mot Siemens datablad. Kontrollera med
// datablad eller genom att mäta en riktig QAC31 innan skarp drift.
const float QAC_T[12] = {-35, -30, -25, -20, -15, -10, -5, 0, 5, 10, 15, 20};
const float QAC_R[12] = {672.1f, 668.1f, 663.2f, 657.3f, 650.4f, 642.4f,
                         633.3f, 623.2f, 612.2f, 600.6f, 588.4f, 575.0f};

// ---------------------------------------------------------------------------
// Globalt tillstånd
// ---------------------------------------------------------------------------
WiFiClient   wifiClient;
PubSubClient mqtt(wifiClient);
Preferences  prefs;

float    rAB          = R_AB_DEFAULT;  // kalibrerat värde (läses från NVS)
float    rW           = R_W_DEFAULT;   // kalibrerat värde (läses från NVS)
float    tempOff      = 0.0f;         // temperatur-offset mot RVA:ns avläsning (NVS, via esp32/cmd)

bool     relayOn      = false;   // speglar GPIO5
bool     brainOffline = false;   // hjärnans LWT säger "offline"
uint32_t freshUntilMs = 0;       // millis() då senaste giltiga värde går ut
uint32_t lastSeqSeen  = 0;       // seq i senast godkända meddelande
float    lastTemp     = NAN;     // senast applicerad temperatur
float    lastR        = NAN;     // senast beräknad resistans
uint8_t  lastCode     = 0;       // senast skickad digipotkod
char     reason[48]   = "boot";  // varför reläet står som det står

// ===========================================================================
// MCP41010
// ===========================================================================

// Skicka en ny kod (0-255) till digipoten.
// Kommandobyte 0x11 = "write data" till potentiometer 0 (MCP41010 datablad).
// SPI mode 0, 1 MHz (kretsen klarar 10 MHz, men det finns ingen anledning).
void setWiper(uint8_t code) {
  Serial.printf("[SPI] setWiper(%u)\n", code);
  SPI.beginTransaction(SPISettings(1000000, MSBFIRST, SPI_MODE0));
  digitalWrite(PIN_CS, LOW);
  SPI.transfer(0x11);
  SPI.transfer(code);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
  lastCode = code;
}

// QAC31-kurvan: linjär interpolering mellan tabellpunkterna.
// Temperaturen klipps till tabellens område (-35 ... +20 °C).
float qacResistance(float t) {
  t = constrain(t, QAC_T[0], QAC_T[11]);
  int i = (int)((t - QAC_T[0]) / 5.0f);
  if (i > 10) i = 10;                       // t = +20 hamnar i sista intervallet
  float f = (t - QAC_T[i]) / 5.0f;
  return QAC_R[i] + f * (QAC_R[i + 1] - QAC_R[i]);
}

// Önskad resistans -> digipotkod.
//   Nätet:     R = R_P * R_wb / (R_P + R_wb)   =>  R_wb = R * R_P / (R_P - R)
//   Digipoten: R_wb = rAB * kod / 256 + rW     =>  kod  = (R_wb - rW) * 256 / rAB
// Avrundas till närmaste kod (v1 avrundade alltid nedåt).
uint8_t codeForResistance(float r) {
  if (r > R_P - 1.0f) r = R_P - 1.0f;       // R_P är taket: nätet når aldrig 720 Ω
  if (r < 1.0f) r = 1.0f;
  float rwb  = r * R_P / (R_P - r);
  long  code = lroundf((rwb - rW) * 256.0f / rAB);
  return (uint8_t)constrain(code, 0L, 255L);
}

// Vad nätet faktiskt blir för en viss kod (för statusen och felsökning).
float resistanceForCode(uint8_t code) {
  float rwb = rAB * code / 256.0f + rW;
  return R_P * rwb / (R_P + rwb);
}

// ===========================================================================
// Relä
// ===========================================================================

// Släpp reläet: riktig QAC31 till RVA. Anropas vid ALLA fel.
void releaseRelay(const char* why) {
  digitalWrite(PIN_RELAY, LOW);
  if (relayOn) {
    Serial.printf("[RELAY] GPIO5 -> LOW (NC: riktig QAC31 till RVA) - %s\n", why);
  }
  relayOn      = false;
  freshUntilMs = 0;
  strlcpy(reason, why, sizeof(reason));
}

// Applicera en temperatur: ställ digipoten FÖRST, slå sedan till reläet.
// Då ser RVA aldrig ett gammalt digipotvärde i växlingsögonblicket.
void engage(float t) {
  float   r    = qacResistance(t + tempOff);   // tempOff kompenserar RVA:ns egen avläsning
  uint8_t code = codeForResistance(r);
  setWiper(code);
  if (!relayOn) {
    delay(5);                                 // låt digipoten ställa in sig
    digitalWrite(PIN_RELAY, HIGH);
    relayOn = true;
    Serial.println("[RELAY] GPIO5 -> HIGH (NO: fejkad QAC31 till RVA)");
  }
  lastTemp = t;
  lastR    = r;
  strlcpy(reason, "inject", sizeof(reason));
  Serial.printf("[APPLY] temp=%.2fC -> R=%.1f ohm -> kod %u (ger %.1f ohm)\n",
                t, r, code, resistanceForCode(code));
}

bool ntpSynced() {
  return time(nullptr) > EPOCH_OK;
}

// ===========================================================================
// Statusrapport till MQTT
// ===========================================================================

void publishStatus() {
  if (!mqtt.connected()) return;
  JsonDocument doc;
  doc["relay"] = relayOn;
  if (relayOn) {
    doc["temp_applied_c"] = lastTemp;
    doc["r_target_ohm"]   = lastR;
  } else {
    doc["temp_applied_c"] = nullptr;
    doc["r_target_ohm"]   = nullptr;
  }
  doc["code"]     = lastCode;
  doc["r_code_ohm"] = resistanceForCode(lastCode);
  doc["seq_seen"] = lastSeqSeen;
  doc["reason"]   = reason;
  doc["ntp"]      = ntpSynced();
  doc["r_ab"]     = rAB;
  doc["r_w"]      = rW;
  doc["temp_offset_c"] = tempOff;
  doc["uptime_s"] = millis() / 1000;
  doc["rssi"]     = WiFi.RSSI();
  char buf[384];
  size_t n = serializeJson(doc, buf, sizeof(buf));
  mqtt.publish(TOPIC_STATUS, (const uint8_t*)buf, n, true);
  Serial.printf("[MQTT-PUB] %s = %s\n", TOPIC_STATUS, buf);
}

// ===========================================================================
// Inkommande meddelanden
// ===========================================================================

// mqtt-rva-heat/inject/json från hjärnan.
void onInject(const char* payload) {
  Serial.printf("[MQTT-RX] %s payload=%s\n", TOPIC_INJECT, payload);
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, payload);
  if (err) {
    // Trasigt meddelande: gör ingenting. Vakthunden släpper reläet av sig
    // själv om inga giltiga värden kommer.
    Serial.printf("[JSON] parse error: %s (ignoreras)\n", err.c_str());
    return;
  }

  const char* modeStr = doc["mode"] | "shadow";
  long long   ts      = doc["ts"] | 0LL;          // 64 bitar: klarar år 2038
  uint32_t    seq     = doc["seq"] | 0U;
  uint32_t    validS  = doc["valid_s"] | VALID_S_DEFAULT;
  if (validS < VALID_S_MIN) validS = VALID_S_MIN;

  // Kontrollerna i tur och ordning. Första som slår till släpper reläet.
  if (strcmp(modeStr, "active") != 0) {
    Serial.printf("[LOGIC] mode=%s (ej active) -> släpper reläet\n", modeStr);
    releaseRelay("mode != active");
    return;
  }
  if (doc["temp_c"].isNull()) {
    Serial.println("[LOGIC] temp_c null -> släpper reläet");
    releaseRelay("temp_c null");
    return;
  }
  if (brainOffline) {
    Serial.println("[LOGIC] hjärnan offline -> släpper reläet");
    releaseRelay("hjärnan offline");
    return;
  }
  if (!ntpSynced()) {
    // Utan riktig klocka går det inte att avgöra om ts är färskt. Ett gammalt
    // retained-värde efter omstart får inte godtas.
    Serial.println("[LOGIC] ingen NTP-tid än -> släpper reläet");
    releaseRelay("ingen NTP-tid");
    return;
  }

  long long age = (long long)time(nullptr) - ts;   // sekunder sedan hjärnan skickade
  if (ts <= 0 || age > (long long)validS || age < -120) {
    Serial.printf("[LOGIC] gammalt eller ogiltigt ts (ålder %lld s) -> släpper reläet\n", age);
    releaseRelay("gammalt eller ogiltigt ts");
    return;
  }

  // Godkänt: vakthunden räknar ned från avsändningstiden, inte mottagningen.
  uint32_t leftS = validS - (uint32_t)(age > 0 ? age : 0);
  freshUntilMs   = millis() + leftS * 1000UL;
  lastSeqSeen    = seq;
  Serial.printf("[JSON] seq=%lu ålder=%llds giltigt %lu s till\n",
                (unsigned long)seq, age, (unsigned long)leftS);
  engage(doc["temp_c"].as<float>());
  publishStatus();
}

// mqtt-rva-heat/esp32/cmd: kalibrering och testkod.
void onCommand(const char* payload) {
  Serial.printf("[CMD] %s\n", payload);
  JsonDocument doc;
  if (deserializeJson(doc, payload)) {
    Serial.println("[CMD] ogiltig JSON (ignoreras)");
    return;
  }
  bool saved = false;
  // Rimlighetsgränser: ±30 % runt nominellt R_AB, 0-300 Ω för wipern.
  if (doc["r_ab"].is<float>()) {
    float v = doc["r_ab"].as<float>();
    if (v >= 7000.0f && v <= 13000.0f) { rAB = v; prefs.putFloat("r_ab", v); saved = true; }
    else Serial.printf("[CMD] r_ab=%.0f orimligt, ignoreras\n", v);
  }
  if (doc["r_w"].is<float>()) {
    float v = doc["r_w"].as<float>();
    if (v >= 0.0f && v <= 300.0f) { rW = v; prefs.putFloat("r_w", v); saved = true; }
    else Serial.printf("[CMD] r_w=%.0f orimligt, ignoreras\n", v);
  }
  if (doc["temp_offset_c"].is<float>()) {
    float v = doc["temp_offset_c"].as<float>();
    if (v >= -10.0f && v <= 10.0f) { tempOff = v; prefs.putFloat("temp_off", v); saved = true; }
    else Serial.printf("[CMD] temp_offset_c=%.1f orimligt, ignoreras\n", v);
  }
  if (saved) Serial.printf("[CMD] kalibrering sparad: r_ab=%.0f r_w=%.0f\n", rAB, rW);

  // Testkod för mätning: bara när reläet är AV, så att RVA aldrig påverkas.
  if (doc["test_code"].is<int>()) {
    int c = doc["test_code"].as<int>();
    if (relayOn) {
      Serial.println("[CMD] test_code nekas: reläet är PÅ (sätt mode=shadow först)");
    } else if (c >= 0 && c <= 255) {
      setWiper((uint8_t)c);
      Serial.printf("[CMD] testkod %d satt, förväntat ca %.1f ohm QAC_A-GND\n",
                    c, resistanceForCode((uint8_t)c));
    }
  }
  publishStatus();
}

// PubSubClient-callback: fördela meddelandet efter topic.
void onMqtt(char* topic, byte* payload, unsigned int len) {
  char msg[384];
  unsigned int n = len < sizeof(msg) - 1 ? len : sizeof(msg) - 1;
  memcpy(msg, payload, n);
  msg[n] = 0;

  if (strcmp(topic, TOPIC_INJECT) == 0) {
    onInject(msg);
  } else if (strcmp(topic, TOPIC_BRAIN_HB) == 0) {
    brainOffline = (strcmp(msg, "offline") == 0);
    Serial.printf("[MQTT-RX] hjärnan: %s\n", msg);
    if (brainOffline) releaseRelay("hjärnan offline (LWT)");
  } else if (strcmp(topic, TOPIC_CMD) == 0) {
    onCommand(msg);
  }
}

// ===========================================================================
// Nätverk
// ===========================================================================

// ETT anslutningsförsök (blockerar inte i en loop som v1 gjorde).
bool mqttConnectOnce() {
  char clientId[40];
  snprintf(clientId, sizeof(clientId), "mqtt-rva-heat-esp32-%08lx",
           (unsigned long)(ESP.getEfuseMac() & 0xffffffff));   // unikt per kort
  Serial.printf("[MQTT] connecting to %s:%d ...\n", MQTT_HOST, MQTT_PORT);
  if (!mqtt.connect(clientId, MQTT_USER, MQTT_PASS, TOPIC_LWT, 1, true, "offline")) {
    Serial.printf("[MQTT] failed rc=%d, nytt försök om %lu s\n",
                  mqtt.state(), (unsigned long)(MQTT_RETRY_MS / 1000));
    return false;
  }
  mqtt.publish(TOPIC_LWT, "online", true);
  mqtt.subscribe(TOPIC_INJECT, 1);
  mqtt.subscribe(TOPIC_BRAIN_HB, 1);
  mqtt.subscribe(TOPIC_CMD, 1);
  Serial.println("[MQTT] connected");
  publishStatus();
  return true;
}

// ===========================================================================
// Setup
// ===========================================================================

void setup() {
  // Reläet AV innan något annat händer (BC547 har dessutom R5 10k till GND).
  digitalWrite(PIN_RELAY, LOW);
  pinMode(PIN_RELAY, OUTPUT);
  digitalWrite(PIN_CS, HIGH);   // MCP41010 avmarkerad
  pinMode(PIN_CS, OUTPUT);

  Serial.begin(115200);
  delay(200);
  Serial.println("\n[BOOT] mqtt-rva-heat ESP32-S3 injector v2 starting");
  Serial.printf("[PINS] CS=%d SCK=%d MOSI=%d RELAY=%d\n",
                PIN_CS, PIN_SCK, PIN_MOSI, PIN_RELAY);

  // Kalibrering från flash (standardvärden första gången).
  prefs.begin("injector", false);
  rAB = prefs.getFloat("r_ab", R_AB_DEFAULT);
  rW  = prefs.getFloat("r_w",  R_W_DEFAULT);
  tempOff = prefs.getFloat("temp_off", 0.0f);
  Serial.printf("[CAL] r_ab=%.0f ohm r_w=%.0f ohm\n", rAB, rW);

  // SPI: CS styrs manuellt, därför -1 som ss.
  SPI.begin(PIN_SCK, -1, PIN_MOSI, -1);
  setWiper(codeForResistance(qacResistance(20.0f)));   // reläet är AV ändå

  // WiFi startas men vi väntar INTE på den här; loop() sköter resten.
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("[WIFI] connecting to %s (i bakgrunden)\n", WIFI_SSID);

  // v1.1: OTA. Fungerar när flashen är QSPI (t.ex. WROOM-1); på WROOM-2 (OPI)
  // misslyckas OTA-uppladdningen bara — USB-flashning funkar som vanligt.
  ArduinoOTA.setHostname("mqtt-rva-heat-esp32");
  ArduinoOTA.setPassword(OTA_PASS);
  ArduinoOTA.onStart([]() { Serial.println("[OTA] startar uppdatering"); });
  ArduinoOTA.onEnd([]() { Serial.println("\n[OTA] klar, startar om"); });
  ArduinoOTA.onError([](ota_error_t e) {
    Serial.printf("[OTA] FEL %u (USB-flashning funkar fortfarande)\n", e);
  });
  ArduinoOTA.begin();
  Serial.println("[OTA] redo (port 3232, lösenord = OTA_PASS)");

  // NTP i UTC: vi jämför bara epoch-sekunder, tidszon behövs inte.
  configTime(0, 0, "pool.ntp.org", "time.google.com");

  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMqtt);
  mqtt.setBufferSize(512);
  mqtt.setSocketTimeout(3);   // ett misslyckat försök tar max ca 3 s

  Serial.println("[BOOT] setup done, relä AV tills data är färsk");
}

// ===========================================================================
// Loop
// ===========================================================================

void loop() {
  // 1. VAKTHUNDEN FÖRST, oberoende av WiFi och MQTT.
  //    Jämförelsen med (int32_t) klarar att millis() slår runt efter 49 dygn.
  if (relayOn && (int32_t)(millis() - freshUntilMs) >= 0) {
    Serial.println("[WATCHDOG] inget färskt värde -> släpper reläet");
    releaseRelay("vakthund: inget färskt värde");
    publishStatus();
  }

  // 2. OTA (v1.1) — måste köras ofta; vakthunden ovan är fortfarande först.
  ArduinoOTA.handle();

  // 3. WiFi-status (logga bara när den ändras).
  static bool wasWifi = false;
  bool wifiUp = (WiFi.status() == WL_CONNECTED);
  if (wifiUp != wasWifi) {
    wasWifi = wifiUp;
    if (wifiUp) {
      Serial.printf("[WIFI] connected, IP=%s RSSI=%d\n",
                    WiFi.localIP().toString().c_str(), WiFi.RSSI());
    } else {
      Serial.println("[WIFI] nere, återansluter automatiskt");
    }
  }

  // 4. MQTT: ett försök var 5:e sekund när WiFi är uppe, annars mqtt.loop().
  static uint32_t lastTry = 0;
  if (wifiUp) {
    if (!mqtt.connected()) {
      if (millis() - lastTry > MQTT_RETRY_MS) {
        lastTry = millis();
        mqttConnectOnce();
      }
    } else {
      mqtt.loop();
    }
  }

  // 5. Status var 30:e sekund och direkt när reläet byter läge.
  static uint32_t lastStatus = 0;
  static bool     lastRelay  = false;
  if (millis() - lastStatus > STATUS_EVERY_MS || relayOn != lastRelay) {
    lastStatus = millis();
    lastRelay  = relayOn;
    Serial.printf("[LOOP] uptime=%lus relä=%s temp=%.2f kod=%u seq=%lu orsak=%s "
                  "wifi=%d mqtt=%d ntp=%d\n",
                  millis() / 1000, relayOn ? "PÅ" : "AV", lastTemp, lastCode,
                  (unsigned long)lastSeqSeen, reason, wifiUp, mqtt.connected(),
                  ntpSynced());
    publishStatus();
  }
}
