#ifndef SECRETS_H
#define SECRETS_H

// 範本：複製成同資料夾的 secrets.h 後填入實際值。secrets.h 已被 .gitignore 排除，不會上傳。

const char* WIFI_SSID = "your-wifi-ssid";
const char* WIFI_PASSWORD = "your-wifi-password";

const char* MQTT_BROKER = "your-broker.emqxsl.com";
const int MQTT_PORT = 8883;
// device_id / OTA 主機名由 .ino 的 CHAIR_NUMBER 決定（chair_001），MQTT Client ID 由 WiFi MAC 自動產生，下面兩個值不再使用
const char* MQTT_CLIENT_ID = "esp32-chair-01";
const char* MQTT_USER = "your-mqtt-user";
const char* MQTT_PASS = "your-mqtt-password";

const char* OTA_HOSTNAME = "chair-esp32-01";
const char* OTA_PASSWORD = "your-ota-password";

#endif
