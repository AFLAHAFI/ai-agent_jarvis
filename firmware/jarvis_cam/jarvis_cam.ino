/*
 * jarvis_cam.ino — the room camera for JARVIS (MARK LVI).
 *
 * Board: AI-Thinker ESP32-CAM, flashed through the ESP32-CAM-MB programmer.
 *
 * IT ANSWERS TWO WAYS, AND THAT IS THE WHOLE POINT
 *
 *   LAN   GET http://<ip>/capture  -> one JPEG. Fast, private, same network
 *         only.
 *
 *   MQTT  It holds an OUTBOUND connection to a broker and waits. JARVIS
 *         publishes "snap" on  <prefix>/<name>/cmd ; this answers with the
 *         JPEG on  <prefix>/<name>/img .
 *
 *         Both sides dial OUT, so nothing is port-forwarded and nothing on
 *         your network is exposed. It works behind a router that blocks every
 *         inbound connection, behind CGNAT, and from a phone hotspot in
 *         another town.
 *
 *         This matters for a camera specifically: a forwarded camera port is
 *         found by internet-wide scanners within hours, and rooms end up in
 *         public camera indexes that way. An outbound session cannot be
 *         scanned, because nothing is listening.
 *
 * A frame larger than the broker accepts is split into parts, each published
 * as  "i/n|<bytes>" . The plugin reassembles them in order. A frame that fits
 * is sent whole, with no prefix.
 *
 * FILL IN the six lines under CONFIGURE and nothing else.
 */

#include "esp_camera.h"
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <WebServer.h>
#include <PubSubClient.h>

// ── CONFIGURE ───────────────────────────────────────────────────────────────
const char *WIFI_SSID = "your-wifi";
const char *WIFI_PASS = "your-wifi-password";

const char *MQTT_HOST = "";            // leave "" for LAN only
const int   MQTT_PORT = 8883;          // 8883 with TLS, 1883 without
const char *MQTT_USER = "";
const char *MQTT_PASS = "";
const char *CAM_NAME  = "room";        // must match the plugin's camera name
const char *PREFIX    = "jarvis/cam";  // must match the plugin's topic prefix
// ────────────────────────────────────────────────────────────────────────────

// AI-Thinker pin map. Do not change these for this board.
#define PWDN_GPIO_NUM 32
#define RESET_GPIO_NUM -1
#define XCLK_GPIO_NUM 0
#define SIOD_GPIO_NUM 26
#define SIOC_GPIO_NUM 27
#define Y9_GPIO_NUM 35
#define Y8_GPIO_NUM 34
#define Y7_GPIO_NUM 39
#define Y6_GPIO_NUM 36
#define Y5_GPIO_NUM 21
#define Y4_GPIO_NUM 19
#define Y3_GPIO_NUM 18
#define Y2_GPIO_NUM 5
#define VSYNC_GPIO_NUM 25
#define HREF_GPIO_NUM 23
#define PCLK_GPIO_NUM 22
#define LED_GPIO_NUM 4        // the white flash LED

WebServer server(80);
WiFiClientSecure tlsClient;
WiFiClient plainClient;
PubSubClient mqtt;

char cmdTopic[96];
char imgTopic[96];

// The broker's own limit, minus room for the topic and the part prefix.
// PubSubClient's buffer is set to match in setup().
const size_t CHUNK = 60 * 1024;

bool startCamera() {
  camera_config_t config;
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = Y2_GPIO_NUM;
  config.pin_d1 = Y3_GPIO_NUM;
  config.pin_d2 = Y4_GPIO_NUM;
  config.pin_d3 = Y5_GPIO_NUM;
  config.pin_d4 = Y6_GPIO_NUM;
  config.pin_d5 = Y7_GPIO_NUM;
  config.pin_d6 = Y8_GPIO_NUM;
  config.pin_d7 = Y9_GPIO_NUM;
  config.pin_xclk = XCLK_GPIO_NUM;
  config.pin_pclk = PCLK_GPIO_NUM;
  config.pin_vsync = VSYNC_GPIO_NUM;
  config.pin_href = HREF_GPIO_NUM;
  config.pin_sccb_sda = SIOD_GPIO_NUM;
  config.pin_sccb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn = PWDN_GPIO_NUM;
  config.pin_reset = RESET_GPIO_NUM;
  config.xclk_freq_hz = 20000000;
  config.pixel_format = PIXFORMAT_JPEG;

  // SVGA with two frame buffers when PSRAM is present. Higher than SVGA on
  // this board gives a bigger file, not a better picture: the OV2640's optics
  // are the limit, and a 1600x1200 frame is slower to send for no more detail.
  if (psramFound()) {
    config.frame_size = FRAMESIZE_SVGA;
    config.jpeg_quality = 12;
    config.fb_count = 2;
  } else {
    config.frame_size = FRAMESIZE_VGA;
    config.jpeg_quality = 14;
    config.fb_count = 1;
  }

  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    Serial.printf("camera init failed: 0x%x\n", err);
    return false;
  }
  return true;
}

void handleCapture() {
  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) {
    server.send(500, "text/plain", "capture failed");
    return;
  }
  server.setContentLength(fb->len);
  server.send(200, "image/jpeg", "");
  server.sendContent((const char *)fb->buf, fb->len);
  esp_camera_fb_return(fb);
}

void handleRoot() {
  server.send(200, "text/plain",
              "JARVIS room camera. GET /capture for one JPEG.");
}

void publishFrame() {
  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) {
    Serial.println("capture failed");
    return;
  }

  size_t total = (fb->len + CHUNK - 1) / CHUNK;
  if (total <= 1) {
    mqtt.publish(imgTopic, fb->buf, fb->len, false);
  } else {
    // Each part carries "i/n|" so the receiver can order them. The parts go
    // out back to back; the broker preserves order within one connection.
    for (size_t i = 0; i < total; i++) {
      size_t offset = i * CHUNK;
      size_t len = min(CHUNK, fb->len - offset);
      char head[16];
      int headLen = snprintf(head, sizeof(head), "%u/%u|",
                             (unsigned)i, (unsigned)total);
      mqtt.beginPublish(imgTopic, headLen + len, false);
      mqtt.write((const uint8_t *)head, headLen);
      mqtt.write(fb->buf + offset, len);
      mqtt.endPublish();
    }
  }
  Serial.printf("sent %u bytes in %u part(s)\n", (unsigned)fb->len, (unsigned)total);
  esp_camera_fb_return(fb);
}

void onMessage(char *topic, byte *payload, unsigned int length) {
  if (length >= 4 && strncmp((char *)payload, "snap", 4) == 0) {
    publishFrame();
  }
}

void connectMqtt() {
  if (strlen(MQTT_HOST) == 0) return;
  if (mqtt.connected()) return;

  char clientId[64];
  snprintf(clientId, sizeof(clientId), "jarvis-cam-%s-%04X", CAM_NAME,
           (uint16_t)(ESP.getEfuseMac() & 0xFFFF));

  bool ok = (strlen(MQTT_USER) > 0)
                ? mqtt.connect(clientId, MQTT_USER, MQTT_PASS)
                : mqtt.connect(clientId);
  if (ok) {
    mqtt.subscribe(cmdTopic, 1);
    Serial.printf("broker connected, listening on %s\n", cmdTopic);
  } else {
    Serial.printf("broker connect failed, state %d\n", mqtt.state());
  }
}

void setup() {
  Serial.begin(115200);
  Serial.setDebugOutput(false);
  pinMode(LED_GPIO_NUM, OUTPUT);
  digitalWrite(LED_GPIO_NUM, LOW);

  if (!startCamera()) {
    // Nothing else is worth doing without a camera, and a board that reboots
    // says so in the log instead of sitting there looking connected.
    delay(3000);
    ESP.restart();
  }

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  WiFi.setSleep(false);           // sleep adds seconds to the first answer
  Serial.print("wifi");
  while (WiFi.status() != WL_CONNECTED) {
    delay(400);
    Serial.print(".");
  }
  Serial.printf("\nready: http://%s/capture\n", WiFi.localIP().toString().c_str());

  server.on("/", handleRoot);
  server.on("/capture", handleCapture);
  server.begin();

  snprintf(cmdTopic, sizeof(cmdTopic), "%s/%s/cmd", PREFIX, CAM_NAME);
  snprintf(imgTopic, sizeof(imgTopic), "%s/%s/img", PREFIX, CAM_NAME);

  if (strlen(MQTT_HOST) > 0) {
    if (MQTT_PORT == 8883) {
      // The ESP32 has no clock and no CA bundle at boot. Pinning a root here
      // would mean reflashing the board the day the broker rotates its
      // certificate, so the connection is encrypted but the certificate is
      // not verified. Use a broker account with a password, and treat the
      // pictures as sensitive.
      tlsClient.setInsecure();
      mqtt.setClient(tlsClient);
    } else {
      mqtt.setClient(plainClient);
    }
    mqtt.setServer(MQTT_HOST, MQTT_PORT);
    mqtt.setCallback(onMessage);
    mqtt.setBufferSize(CHUNK + 512);
    mqtt.setKeepAlive(30);
    connectMqtt();
  }
}

unsigned long lastRetry = 0;

void loop() {
  server.handleClient();

  if (strlen(MQTT_HOST) > 0) {
    if (!mqtt.connected() && millis() - lastRetry > 5000) {
      lastRetry = millis();
      connectMqtt();
    }
    mqtt.loop();
  }

  if (WiFi.status() != WL_CONNECTED) {
    WiFi.reconnect();
    delay(500);
  }
}
