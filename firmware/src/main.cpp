#include <WiFi.h>
#include <PubSubClient.h>
#include <SPI.h>
#include <ArduinoJson.h>
#include <Adafruit_NeoPixel.h>

#define PIN_SCK    18
#define PIN_MOSI   23
#define PIN_CS     4
#define PIN_RELAY  5
#define PIN_ADC    1
#define PIN_LED    48   // onboard WS2812 (1.8V-domän på N32R16, håll brightness låg)

#define WIFI_SSID     "CHANGE_ME"
#define WIFI_PASS     "CHANGE_ME"
#define MQTT_HOST     "CHANGE_ME"
#define MQTT_PORT     1883
#define MQTT_USER     ""
#define MQTT_PASS     ""
#define TOPIC_INJECT  "erik-tune/inject/json"
#define TOPIC_STATUS  "erik-tune/esp32/status"
#define TOPIC_LWT     "erik-tune/esp32/lwt"

#define SAFE_TEMP_C   0.0f
#define WATCHDOG_MS   30000UL
#define R_P           720.0f
#define R_STEP        (10000.0f / 256.0f)
#define R_PULL_ADC    1000.0f
#define VREF_MV       3300.0f

const float NTC_T[12] = {-35,-30,-25,-20,-15,-10,-5,0,5,10,15,20};
const float NTC_R[12] = {672.1f,668.1f,663.2f,657.3f,650.4f,642.4f,
                         633.3f,623.2f,612.2f,600.6f,588.4f,575.0f};

WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);
Adafruit_NeoPixel rgb(1, PIN_LED, NEO_GRB + NEO_KHZ800);

unsigned long lastInjectMs = 0;
unsigned long lastSeqSeen  = 0;
bool relayOn = false;
float lastTemp = 0.0f;

void ledBlink(int times, int ms, uint32_t color) {
  for (int i = 0; i < times; i++) {
    rgb.setPixelColor(0, color); rgb.show(); delay(ms);
    rgb.setPixelColor(0, 0);       rgb.show(); delay(ms);
  }
  if (relayOn) { rgb.setPixelColor(0, rgb.Color(0, 255, 0)); rgb.show(); }
}

void setWiper(uint8_t v) {
  Serial.printf("[SPI] setWiper(%u)\n", v);
  digitalWrite(PIN_CS, LOW);
  SPI.transfer(0x11);
  SPI.transfer(v);
  digitalWrite(PIN_CS, HIGH);
}

float ntcResistance(float t) {
  t = constrain(t, -35.0f, 20.0f);
  int i = (int)((t + 35.0f) / 5.0f);
  if (i > 10) i = 10;
  float f = (t - NTC_T[i]) / 5.0f;
  float r = NTC_R[i] + f * (NTC_R[i + 1] - NTC_R[i]);
  Serial.printf("[NTC] temp=%.2fC -> R=%.1f ohm\n", t, r);
  return r;
}

uint8_t wiperForResistance(float r) {
  if (r >= R_P) r = R_P - 1.0f;
  if (r < 1.0f) r = 1.0f;
  float rpot = r * R_P / (R_P - r);
  uint8_t w = (uint8_t)constrain(rpot / R_STEP, 0, 255);
  Serial.printf("[WIPER] R=%.1f -> R_pot=%.1f -> wiper=%u\n", r, rpot, w);
  return w;
}

float readRealQAC31() {
  long sum = 0;
  for (int i = 0; i < 16; i++) sum += analogReadMilliVolts(PIN_ADC);
  float mv = sum / 16.0f;
  float r = R_PULL_ADC * mv / (VREF_MV - mv);
  Serial.printf("[ADC] GPIO1=%lumV -> real QAC31 R=%.1f ohm\n", (unsigned long)mv, r);
  return r;
}

void setRelay(bool on) {
  relayOn = on;
  digitalWrite(PIN_RELAY, on ? HIGH : LOW);
  rgb.setPixelColor(0, on ? rgb.Color(0, 255, 0) : 0);
  rgb.show();
  Serial.printf("[RELAY] GPIO5 -> %s (%s)\n", on ? "HIGH" : "LOW",
                on ? "NO: fejkad QAC31 till RVA" : "NC: riktig QAC31 till RVA");
}

void parkSafe() {
  Serial.println("[WATCHDOG] parking at safe value");
  ledBlink(3, 120, rgb.Color(255, 0, 0));
  setRelay(true);
  setWiper(wiperForResistance(ntcResistance(SAFE_TEMP_C)));
}

void publishStatus(const char* msg) {
  Serial.printf("[MQTT-PUB] %s = %s\n", TOPIC_STATUS, msg);
  if (mqtt.connected()) mqtt.publish(TOPIC_STATUS, msg, true);
}

void onInject(const char* payload) {
  Serial.printf("[MQTT-RX] %s payload=%s\n", TOPIC_INJECT, payload);
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, payload);
  if (err) { Serial.printf("[JSON] parse error: %s\n", err.c_str()); return; }
  lastInjectMs = millis();
  unsigned long seq = doc["seq"] | 0;
  long ts = doc["ts"] | 0;
  int validS = doc["valid_s"] | 60;
  const char* modeStr = doc["mode"] | "shadow";
  bool hasTemp = !doc["temp_c"].isNull();
  float temp = hasTemp ? (float)doc["temp_c"] : NAN;
  Serial.printf("[JSON] seq=%lu ts=%ld valid_s=%d temp_c=%s mode=%s\n",
                seq, ts, validS, hasTemp ? String(temp, 2).c_str() : "null", modeStr);
  if (strcmp(modeStr, "active") != 0) {
    Serial.printf("[LOGIC] mode=%s (ej active) -> slapper reläet\n", modeStr);
    setRelay(false);
    publishStatus("shadow mode: released");
    return;
  }
  if (!hasTemp) {
    Serial.println("[LOGIC] temp_c null -> slapper reläet");
    setRelay(false);
    publishStatus("released: temp_c null");
    return;
  }
  time_t now = time(nullptr);
  if (ts > 0 && validS > 0 && now > 0 && now > (time_t)(ts + validS)) {
    Serial.println("[LOGIC] stale (ts+valid_s < now) -> parkerar säkert");
    parkSafe();
    publishStatus("watchdog: stale, parked safe");
    return;
  }
  lastSeqSeen = seq;
  lastTemp = temp;
  float r = ntcResistance(temp);
  uint8_t w = wiperForResistance(r);
  setRelay(true);
  setWiper(w);
  Serial.printf("[APPLY] temp=%.1fC -> R=%.1f ohm -> wiper=%u\n", temp, r, w);
  char buf[64];
  snprintf(buf, sizeof(buf), "inject %.1fC wiper=%u", temp, w);
  publishStatus(buf);
}

void onMqtt(char* topic, byte* payload, unsigned int len) {
  Serial.printf("[MQTT] message on %s (%u bytes)\n", topic, len);
  if (strcmp(topic, TOPIC_INJECT) == 0) {
    ledBlink(2, 80, rgb.Color(0, 255, 255));   // dubbelblink cyan = inject mottagen
    char msg[256];
    unsigned int n = len < sizeof(msg) - 1 ? len : sizeof(msg) - 1;
    memcpy(msg, payload, n);
    msg[n] = 0;
    onInject(msg);
  } else {
    ledBlink(1, 80, rgb.Color(255, 255, 255)); // enkelblink vit = övrigt MQTT
  }
}

void reconnectMqtt() {
  while (!mqtt.connected()) {
    Serial.printf("[MQTT] connecting to %s:%d ...\n", MQTT_HOST, MQTT_PORT);
    ledBlink(1, 300, rgb.Color(255, 255, 0));
    if (mqtt.connect("erik-tune-esp32", MQTT_USER, MQTT_PASS,
                     TOPIC_LWT, 1, true, "offline")) {
      mqtt.subscribe(TOPIC_INJECT, 1);
      mqtt.publish(TOPIC_LWT, "online", true);
      ledBlink(2, 100, rgb.Color(0, 255, 0));
      publishStatus("connected");
    } else {
      Serial.printf("[MQTT] failed rc=%d, retry 2s\n", mqtt.state());
      delay(2000);
    }
  }
}

void setup() {
  Serial.begin(115200);
  rgb.begin();
  rgb.setBrightness(40);
  Serial.println("\n[BOOT] erik-tune ESP32-S3 injector starting");
  ledBlink(3, 200, rgb.Color(0, 0, 255));       // boot: blå x3
  pinMode(PIN_CS, OUTPUT);
  pinMode(PIN_RELAY, OUTPUT);
  digitalWrite(PIN_CS, HIGH);
  Serial.printf("[PINS] CS=%d SCK=%d MOSI=%d RELAY=%d ADC=%d LED=%d\n",
                PIN_CS, PIN_SCK, PIN_MOSI, PIN_RELAY, PIN_ADC, PIN_LED);
  setRelay(false);
  SPI.begin(PIN_SCK, -1, PIN_MOSI, PIN_CS);
  analogReadResolution(12);
  analogSetAttenuation(ADC_11db);
  setWiper(wiperForResistance(ntcResistance(SAFE_TEMP_C)));
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("[WIFI] connecting to %s", WIFI_SSID);
  while (WiFi.status() != WL_CONNECTED) {
    rgb.setPixelColor(0, rgb.Color(255, 255, 0)); rgb.show();
    delay(125);
    rgb.setPixelColor(0, 0); rgb.show();
    delay(125);
    Serial.print(".");
  }
  Serial.printf("\n[WIFI] connected, IP=%s RSSI=%d\n",
                WiFi.localIP().toString().c_str(), WiFi.RSSI());
  configTime(3600, 0, "pool.ntp.org", "time.google.com");
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMqtt);
  mqtt.setBufferSize(512);
  Serial.println("[BOOT] setup done");
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) { WiFi.reconnect(); delay(1000); return; }
  if (!mqtt.connected()) reconnectMqtt();
  mqtt.loop();
  if (lastInjectMs != 0 && millis() - lastInjectMs > WATCHDOG_MS) {
    parkSafe();
    publishStatus("watchdog: no inject, parked safe");
    lastInjectMs = millis();
  }
  static unsigned long lastHb = 0;
  if (millis() - lastHb > 10000) {
    lastHb = millis();
    ledBlink(1, 50, rgb.Color(0, 0, 128));   // livstecken: mörkblå blink / 10 s
    Serial.printf("[LOOP] alive uptime=%lus relay=%s lastTemp=%.2f seq=%lu\n",
                  millis() / 1000, relayOn ? "ON" : "OFF", lastTemp, lastSeqSeen);
    if (relayOn) readRealQAC31();
  }
}
