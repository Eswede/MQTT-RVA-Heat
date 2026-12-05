#include <WiFi.h>
#include <PubSubClient.h>
#include <SPI.h>
#include <ArduinoJson.h>

#define PIN_SCK    18
#define PIN_MOSI   23
#define PIN_CS     4
#define PIN_RELAY  5
#define PIN_ADC    1

#define WIFI_SSID     "CHANGE_ME"
#define WIFI_PASS     "CHANGE_ME"
#define MQTT_HOST     "192.168.1.10"
#define MQTT_PORT     1883
#define MQTT_USER     ""
#define MQTT_PASS     ""
#define TOPIC_INJECT  "erik-tune/inject/json"
#define TOPIC_STATUS  "erik-tune/esp32/status"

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

unsigned long lastInjectMs = 0;
unsigned long lastSeqSeen  = 0;
bool relayOn = false;
float lastTemp = 0.0f;

void setWiper(uint8_t v) {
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
  return NTC_R[i] + f * (NTC_R[i + 1] - NTC_R[i]);
}

uint8_t wiperForResistance(float r) {
  if (r >= R_P) r = R_P - 1.0f;
  if (r < 1.0f) r = 1.0f;
  float rpot = r * R_P / (R_P - r);
  return (uint8_t)constrain(rpot / R_STEP, 0, 255);
}

void setRelay(bool on) {
  relayOn = on;
  digitalWrite(PIN_RELAY, on ? HIGH : LOW);
}

void parkSafe() {
  setRelay(true);
  setWiper(wiperForResistance(ntcResistance(SAFE_TEMP_C)));
}

void publishStatus(const char* msg) {
  if (mqtt.connected()) mqtt.publish(TOPIC_STATUS, msg, true);
}

void onInject(const char* payload) {
  StaticJsonDocument<256> doc;
  if (deserializeJson(doc, payload)) return;
  lastInjectMs = millis();
  unsigned long seq = doc["seq"] | 0;
  long ts = doc["ts"] | 0;
  int validS = doc["valid_s"] | 60;
  float temp = doc["temp_c"].isNull() ? NAN : (float)doc["temp_c"];
  if (isnan(temp)) {
    setRelay(false);
    publishStatus("released: temp_c null");
    return;
  }
  if (ts > 0 && validS > 0 && (long)millis() - 0 > 0) {
    time_t now = time(nullptr);
    if (now > 0 && (now > (time_t)(ts + validS))) {
      parkSafe();
      publishStatus("watchdog: stale, parked safe");
      return;
    }
  }
  lastSeqSeen = seq;
  lastTemp = temp;
  setRelay(true);
  setWiper(wiperForResistance(ntcResistance(temp)));
  char buf[64];
  snprintf(buf, sizeof(buf), "inject %.1fC wiper=%d", temp,
           wiperForResistance(ntcResistance(temp)));
  publishStatus(buf);
}

void onMqtt(char* topic, byte* payload, unsigned int len) {
  if (strcmp(topic, TOPIC_INJECT) == 0) {
    char msg[256];
    unsigned int n = len < sizeof(msg) - 1 ? len : sizeof(msg) - 1;
    memcpy(msg, payload, n);
    msg[n] = 0;
    onInject(msg);
  }
}

void reconnectMqtt() {
  while (!mqtt.connected()) {
    if (mqtt.connect("erik-tune-esp32", MQTT_USER, MQTT_PASS,
                     "erik-tune/esp32/lwt", 1, true, "offline")) {
      mqtt.subscribe(TOPIC_INJECT, 1);
      mqtt.publish("erik-tune/esp32/lwt", "online", true);
      publishStatus("connected");
    } else {
      delay(2000);
    }
  }
}

void setup() {
  pinMode(PIN_CS, OUTPUT);
  pinMode(PIN_RELAY, OUTPUT);
  digitalWrite(PIN_CS, HIGH);
  setRelay(false);
  SPI.begin(PIN_SCK, -1, PIN_MOSI, PIN_CS);
  analogReadResolution(12);
  analogSetAttenuation(ADC_11db);
  setWiper(wiperForResistance(ntcResistance(SAFE_TEMP_C)));
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  while (WiFi.status() != WL_CONNECTED) delay(500);
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMqtt);
  mqtt.setBufferSize(512);
  time(nullptr);
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    WiFi.reconnect();
    delay(1000);
    return;
  }
  if (!mqtt.connected()) reconnectMqtt();
  mqtt.loop();
  if (lastInjectMs != 0 && millis() - lastInjectMs > WATCHDOG_MS) {
    parkSafe();
    publishStatus("watchdog: no inject, parked safe");
    lastInjectMs = millis();
  }
}
