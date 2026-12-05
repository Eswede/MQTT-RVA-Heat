// erik-tune injector: ESP32-S3 + MCP41010 + relä som fejkar en Siemens QAC31.
//
// Hårdvara (kretskortet erik-tune-inject / EKB16-bygget):
//   MCP41010 via SPI: CS = GPIO4, SCK = GPIO18, SI/MOSI = GPIO17
//     (GPIO22-25 finns INTE på ESP32-S3; S3 har GPIO0-21 och 26-48)
//   Relä via BC547: GPIO5 hög = relä PÅ = fejkad givare till RVA,
//                   GPIO5 låg  = relä AV = riktig QAC31 till RVA (fail-safe)
//   Fejkad givare: digipot som reostat (W-B) parallellt med R_p = 720 ohm.
//
// FAIL-SAFE: reläet är AV om något är fel eller osäkert: ingen färsk data,
// mode != active, temp_c = null, ingen NTP-tid, hjärnan offline. Vakthunden
// körs i varje varv av loop(), även när WiFi eller MQTT ligger nere.
//
// Byggt för Arduino-ESP32 core 3.x, PubSubClient 2.8, ArduinoJson 7.

#include <WiFi.h>
#include <PubSubClient.h>
#include <SPI.h>
#include <ArduinoJson.h>
#include <time.h>
#include "secrets.h"   // WIFI_SSID, WIFI_PASS, MQTT_HOST, MQTT_PORT, MQTT_USER, MQTT_PASS

// ---- Pinnar --------------------------------------------------------------
#define PIN_SCK    18
#define PIN_MOSI   17
#define PIN_CS      4
#define PIN_RELAY   5

// ---- MQTT-topics ---------------------------------------------------------
#define TOPIC_INJECT    "erik-tune/inject/json"   // från hjärnan (v0.24)
#define TOPIC_BRAIN_HB  "erik-tune/heartbeat"     // "online"/"offline" (LWT)
#define TOPIC_STATUS    "erik-tune/esp32/status"  // vår status (JSON, retain)
#define TOPIC_LWT       "erik-tune/esp32/lwt"     // vår LWT

// ---- Kretsens värden -----------------------------------------------------
const float R_P  = 720.0f;    // 1k || 1k + 220R
const float R_AB = 10000.0f;  // MCP41010 nominellt, ±20 %: KALIBRERA
const float R_W  = 75.0f;     // wiper-resistans, typiskt 50-125 ohm vid 3,3 V: KALIBRERA
const uint32_t MIN_VALID_S = 90;            // vakthunden aldrig kortare än 1,5 hjärncykler
const time_t   EPOCH_OK    = 1700000000;    // time() större än detta = NTP-synkad

// QAC31: temperatur -> resistans (Siemens NTC 575 ohm @ 20 C, lineariserad)
const float QAC_T[12] = {-35, -30, -25, -20, -15, -10, -5, 0, 5, 10, 15, 20};
const float QAC_R[12] = {672.1f, 668.1f, 663.2f, 657.3f, 650.4f, 642.4f,
                         633.3f, 623.2f, 612.2f, 600.6f, 588.4f, 575.0f};

// ---- Tillstånd -----------------------------------------------------------
WiFiClient net;
PubSubClient mqtt(net);

bool     relayOn      = false;
bool     brainOffline = false;
uint32_t freshUntilMs = 0;      // millis() då senaste giltiga värde går ut
uint32_t lastSeq      = 0;
float    lastTemp     = NAN;
uint8_t  lastCode     = 0;
char     reason[48]   = "boot";

// ---- MCP41010 -------------------------------------------------------------
void setWiper(uint8_t code) {
  SPI.beginTransaction(SPISettings(1000000, MSBFIRST, SPI_MODE0));
  digitalWrite(PIN_CS, LOW);
  SPI.transfer(0x11);   // kommandobyte: "write data" till potentiometer 0
  SPI.transfer(code);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
  lastCode = code;
}

float qacResistance(float t) {
  t = constrain(t, QAC_T[0], QAC_T[11]);
  int i = (int)((t - QAC_T[0]) / 5.0f);
  if (i > 10) i = 10;
  float f = (t - QAC_T[i]) / 5.0f;
  return QAC_R[i] + f * (QAC_R[i + 1] - QAC_R[i]);
}

// R_eq = R_P * R_wb / (R_P + R_wb)  =>  R_wb = R * R_P / (R_P - R)
// R_wb = R_AB * code / 256 + R_W     =>  code = (R_wb - R_W) * 256 / R_AB
uint8_t codeForResistance(float r) {
  if (r > R_P - 1.0f) r = R_P - 1.0f;
  if (r < 1.0f) r = 1.0f;
  float rwb  = r * R_P / (R_P - r);
  long  code = lroundf((rwb - R_W) * 256.0f / R_AB);
  return (uint8_t)constrain(code, 0L, 255L);
}

// ---- Relä -----------------------------------------------------------------
void releaseRelay(const char* why) {
  digitalWrite(PIN_RELAY, LOW);
  if (relayOn) Serial.printf("[RELAY] AV (%s): riktig QAC31 till RVA\n", why);
  relayOn = false;
  freshUntilMs = 0;
  strlcpy(reason, why, sizeof(reason));
}

void engage(float t) {
  float   r    = qacResistance(t);
  uint8_t code = codeForResistance(r);
  setWiper(code);                 // rätt resistans FÖRST ...
  if (!relayOn) {
    delay(5);
    digitalWrite(PIN_RELAY, HIGH);  // ... sedan reläet
    relayOn = true;
    Serial.println("[RELAY] PÅ: fejkad givare till RVA");
  }
  lastTemp = t;
  strlcpy(reason, "inject", sizeof(reason));
  Serial.printf("[APPLY] %.2f C -> %.1f ohm -> kod %u\n", t, r, code);
}

bool ntpSynced() {
  return time(nullptr) > EPOCH_OK;
}

// ---- MQTT -------------------------------------------------------------------
void onInject(const char* payload) {
  JsonDocument doc;
  if (deserializeJson(doc, payload)) {
    Serial.println("[JSON] ogiltig payload ignorerad (vakthunden fortsätter)");
    return;
  }
  const char* mode   = doc["mode"] | "shadow";
  long long   ts     = doc["ts"] | 0LL;
  uint32_t    seq    = doc["seq"] | 0U;
  uint32_t    validS = doc["valid_s"] | 180U;
  if (validS < MIN_VALID_S) validS = MIN_VALID_S;

  if (strcmp(mode, "active") != 0) { releaseRelay("mode != active"); return; }
  if (doc["temp_c"].isNull())      { releaseRelay("temp_c null");    return; }
  if (brainOffline)                { releaseRelay("hjärnan offline"); return; }
  if (!ntpSynced())                { releaseRelay("ingen NTP-tid");   return; }

  long long age = (long long)time(nullptr) - ts;
  if (ts <= 0 || age > (long long)validS || age < -120) {
    releaseRelay("gammalt eller ogiltigt ts");
    return;
  }
  uint32_t leftS = validS - (uint32_t)(age > 0 ? age : 0);
  freshUntilMs = millis() + leftS * 1000UL;
  lastSeq = seq;
  engage(doc["temp_c"].as<float>());
}

void onMqtt(char* topic, byte* payload, unsigned int len) {
  char msg[384];
  unsigned int n = len < sizeof(msg) - 1 ? len : sizeof(msg) - 1;
  memcpy(msg, payload, n);
  msg[n] = 0;
  if (strcmp(topic, TOPIC_INJECT) == 0) {
    onInject(msg);
  } else if (strcmp(topic, TOPIC_BRAIN_HB) == 0) {
    brainOffline = (strcmp(msg, "offline") == 0);
    if (brainOffline) releaseRelay("hjärnan offline (LWT)");
  }
}

bool mqttConnect() {
  char id[40];
  snprintf(id, sizeof(id), "erik-tune-esp32-%08lx", (unsigned long)(ESP.getEfuseMac() & 0xffffffff));
  Serial.printf("[MQTT] ansluter till %s:%d ...\n", MQTT_HOST, MQTT_PORT);
  if (!mqtt.connect(id, MQTT_USER, MQTT_PASS, TOPIC_LWT, 1, true, "offline")) {
    Serial.printf("[MQTT] misslyckades, rc=%d\n", mqtt.state());
    return false;
  }
  mqtt.publish(TOPIC_LWT, "online", true);
  mqtt.subscribe(TOPIC_INJECT, 1);
  mqtt.subscribe(TOPIC_BRAIN_HB, 1);
  Serial.println("[MQTT] ansluten");
  return true;
}

void publishStatus() {
  if (!mqtt.connected()) return;
  JsonDocument doc;
  doc["relay"] = relayOn;
  if (relayOn) doc["temp_applied_c"] = lastTemp; else doc["temp_applied_c"] = nullptr;
  doc["code"]     = lastCode;
  doc["seq_seen"] = lastSeq;
  doc["reason"]   = reason;
  doc["ntp"]      = ntpSynced();
  doc["uptime_s"] = millis() / 1000;
  doc["rssi"]     = WiFi.RSSI();
  char buf[256];
  size_t n = serializeJson(doc, buf, sizeof(buf));
  mqtt.publish(TOPIC_STATUS, (const uint8_t*)buf, n, true);
}

// ---- Setup och loop -----------------------------------------------------------
void setup() {
  digitalWrite(PIN_RELAY, LOW);   // fail-safe redan innan pinnen blir utgång
  pinMode(PIN_RELAY, OUTPUT);
  digitalWrite(PIN_CS, HIGH);
  pinMode(PIN_CS, OUTPUT);

  Serial.begin(115200);
  delay(200);
  Serial.println("\n[BOOT] erik-tune injector (ESP32-S3)");

  SPI.begin(PIN_SCK, -1, PIN_MOSI, -1);   // CS styrs manuellt
  setWiper(codeForResistance(qacResistance(20.0f)));   // reläet är AV ändå

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);      // blockerar inte: loop() sköter resten
  configTime(0, 0, "pool.ntp.org", "time.google.com");   // UTC-epoch räcker

  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMqtt);
  mqtt.setBufferSize(512);
  mqtt.setSocketTimeout(3);
  Serial.println("[BOOT] klar, väntar på WiFi/MQTT/NTP (relä AV)");
}

void loop() {
  // 1. Vakthunden först, oberoende av nätverket.
  if (relayOn && (int32_t)(millis() - freshUntilMs) >= 0) {
    releaseRelay("vakthund: inget färskt värde");
  }

  // 2. MQTT (icke-blockerande återanslutning var 5:e sekund).
  static uint32_t lastTry = 0;
  if (WiFi.status() == WL_CONNECTED) {
    if (!mqtt.connected()) {
      if (millis() - lastTry > 5000) {
        lastTry = millis();
        mqttConnect();
      }
    } else {
      mqtt.loop();
    }
  }

  // 3. Status var 30:e sekund och direkt när reläet byter läge.
  static uint32_t lastStatus = 0;
  static bool lastRelay = false;
  if (millis() - lastStatus > 30000 || relayOn != lastRelay) {
    lastStatus = millis();
    lastRelay = relayOn;
    publishStatus();
    Serial.printf("[STATUS] relä=%s temp=%.2f kod=%u seq=%lu orsak=%s wifi=%d mqtt=%d ntp=%d\n",
                  relayOn ? "PÅ" : "AV", lastTemp, lastCode, (unsigned long)lastSeq, reason,
                  WiFi.status() == WL_CONNECTED, mqtt.connected(), ntpSynced());
  }
}
