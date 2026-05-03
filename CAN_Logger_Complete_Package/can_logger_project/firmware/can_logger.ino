/*******************************************************************************
 * CAN BUS DATA LOGGER — Production Firmware v1.0
 * -----------------------------------------------------------------------------
 * Hardware:  ESP32-WROOM-32 + MCP2515 (CAN) + TJA1050 + SIM7600E (4G) +
 *            NEO-6M (GPS) + DS3231 (RTC) + MicroSD
 * Target:    BS6 Indian commercial vehicles (Tata, Ashok Leyland, Mahindra)
 *            J1939 / OBD-II @ 250 kbps or 500 kbps
 *
 * Author:    <Your Name>
 * License:   MIT  (modify as needed)
 *
 * Libraries required (Arduino IDE Library Manager):
 *   - mcp_can            by Cory J. Fowler   (v1.5.0+)
 *   - TinyGPSPlus        by Mikal Hart        (v1.0.3+)
 *   - RTClib             by Adafruit          (v2.1.1+)
 *   - ArduinoJson        by Benoit Blanchon   (v6.21+)
 *   - PubSubClient       by Nick O'Leary      (v2.8+)
 *   - TinyGSM            by Volodymyr Shymanskyy (v0.11+)
 *   - SD                 (built-in)
 *
 * Pin Map (matches the KiCad schematic)
 *   MCP2515  SPI:  SCK=18  MISO=19  MOSI=23  CS=5   INT=4
 *   MicroSD  SPI:  SCK=14  MISO=12  MOSI=13  CS=15
 *   GPS      UART1: RX=32 (from GPS TX), TX=33
 *   SIM7600  UART2: RX=16 (from SIM TX), TX=17, PWRKEY=2
 *   DS3231   I2C:  SDA=21  SCL=22
 *   STATUS LED: 25     CAN LED: 26     NET LED: 27
 *******************************************************************************/

#include <SPI.h>
#include <Wire.h>
#include <SD.h>
#include <mcp_can.h>
#include <TinyGPSPlus.h>
#include <RTClib.h>
#include <ArduinoJson.h>
#include <HardwareSerial.h>

#define TINY_GSM_MODEM_SIM7600
#include <TinyGsmClient.h>
#include <PubSubClient.h>

// -----------------------------------------------------------------------------
// USER CONFIG — change these for each deployment
// -----------------------------------------------------------------------------
#define DEVICE_ID         "CANLOG-0001"
#define VEHICLE_ID        "GJ06AB1234"

// Mobile network (Indian SIM — Jio/Airtel/Vi all use "internet" as APN)
const char APN[]          = "internet";
const char APN_USER[]     = "";
const char APN_PASS[]     = "";

// Cloud MQTT broker
const char MQTT_HOST[]    = "fleet.example.com";
const uint16_t MQTT_PORT  = 1883;
const char MQTT_USER[]    = "canlogger";
const char MQTT_PASS[]    = "changeMe";
const char MQTT_TOPIC[]   = "fleet/telemetry";

// CAN bitrate: 250 kbps (J1939) for trucks, 500 kbps for most cars
#define CAN_BITRATE       CAN_250KBPS
#define CAN_CRYSTAL       MCP_8MHZ           // change to MCP_16MHZ if your module uses 16 MHz xtal

// Logging cadence
#define CAN_POLL_MS       50      // read CAN as fast as possible
#define LOG_FLUSH_MS      1000    // write buffered samples to SD every 1 s
#define UPLOAD_MS         30000   // push to cloud every 30 s
#define GPS_READ_MS       100

// -----------------------------------------------------------------------------
// PIN ASSIGNMENTS
// -----------------------------------------------------------------------------
#define MCP_CS_PIN        5
#define MCP_INT_PIN       4
#define SD_CS_PIN         15
#define SIM_PWRKEY_PIN    2
#define LED_STATUS        25
#define LED_CAN           26
#define LED_NET           27

// -----------------------------------------------------------------------------
// GLOBAL OBJECTS
// -----------------------------------------------------------------------------
MCP_CAN       CAN(MCP_CS_PIN);
TinyGPSPlus   gps;
RTC_DS3231    rtc;
HardwareSerial gpsSerial(1);     // UART1
HardwareSerial simSerial(2);     // UART2

TinyGsm       modem(simSerial);
TinyGsmClient gsmClient(modem);
PubSubClient  mqtt(gsmClient);

// Telemetry snapshot — most-recent values from CAN
struct Telemetry {
  uint16_t  rpm        = 0;
  uint8_t   speedKph   = 0;
  int16_t   coolantC   = 0;
  uint8_t   fuelPct    = 0;
  uint16_t  boostKpa   = 0;
  uint32_t  odometerKm = 0;
  uint16_t  dtcCount   = 0;
  bool      ignitionOn = false;
  // Derived
  float     lastSpeed  = 0;
  uint32_t  lastSpeedTs = 0;
  uint16_t  harshAccel = 0;
  uint16_t  harshBrake = 0;
  uint32_t  idleSecs   = 0;
} tele;

// State machine + timing
uint32_t lastFlushMs   = 0;
uint32_t lastUploadMs  = 0;
uint32_t lastGpsMs     = 0;
uint32_t bootMs        = 0;
String   logFileName;

// -----------------------------------------------------------------------------
// SETUP
// -----------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println(F("\n=== CAN Logger Boot ==="));

  pinMode(LED_STATUS, OUTPUT);
  pinMode(LED_CAN,    OUTPUT);
  pinMode(LED_NET,    OUTPUT);
  pinMode(SIM_PWRKEY_PIN, OUTPUT);
  digitalWrite(LED_STATUS, HIGH);

  Wire.begin(21, 22);
  initRTC();
  initSD();
  initCAN();
  initGPS();
  initModem();
  connectMQTT();

  bootMs = millis();
  Serial.println(F("Init complete. Entering main loop."));
}

// -----------------------------------------------------------------------------
// MAIN LOOP
// -----------------------------------------------------------------------------
void loop() {
  // 1. Drain CAN messages (interrupt-flagged via MCP_INT_PIN)
  if (!digitalRead(MCP_INT_PIN)) {
    readCanFrames();
  }

  // 2. Feed GPS parser
  uint32_t now = millis();
  if (now - lastGpsMs >= GPS_READ_MS) {
    while (gpsSerial.available()) gps.encode(gpsSerial.read());
    lastGpsMs = now;
  }

  // 3. Periodic SD flush
  if (now - lastFlushMs >= LOG_FLUSH_MS) {
    writeLogSample();
    lastFlushMs = now;
  }

  // 4. Periodic cloud push
  if (now - lastUploadMs >= UPLOAD_MS) {
    if (!mqtt.connected()) connectMQTT();
    if (mqtt.connected()) publishTelemetry();
    mqtt.loop();
    lastUploadMs = now;
  }

  // 5. Heartbeat LED
  digitalWrite(LED_STATUS, (now / 500) & 1);
}

// -----------------------------------------------------------------------------
// INIT HELPERS
// -----------------------------------------------------------------------------
void initRTC() {
  if (!rtc.begin()) {
    Serial.println(F("[RTC] not found — using millis() only"));
    return;
  }
  if (rtc.lostPower()) {
    Serial.println(F("[RTC] lost power, setting to compile time"));
    rtc.adjust(DateTime(F(__DATE__), F(__TIME__)));
  }
  Serial.println(F("[RTC] OK"));
}

void initSD() {
  SPIClass *sdSpi = new SPIClass(HSPI);
  sdSpi->begin(14, 12, 13, SD_CS_PIN);
  if (!SD.begin(SD_CS_PIN, *sdSpi)) {
    Serial.println(F("[SD] init failed!"));
    return;
  }
  // Filename = /YYYYMMDD.csv based on RTC
  DateTime n = rtc.now();
  char buf[20];
  sprintf(buf, "/%04d%02d%02d.csv", n.year(), n.month(), n.day());
  logFileName = String(buf);

  if (!SD.exists(logFileName)) {
    File f = SD.open(logFileName, FILE_WRITE);
    if (f) {
      f.println(F("ts,lat,lon,spd,rpm,coolC,fuel,boost,odo,dtc,ign"));
      f.close();
    }
  }
  Serial.printf("[SD] log file: %s\n", logFileName.c_str());
}

void initCAN() {
  byte rc = CAN.begin(MCP_ANY, CAN_BITRATE, CAN_CRYSTAL);
  if (rc == CAN_OK) {
    CAN.setMode(MCP_NORMAL);
    pinMode(MCP_INT_PIN, INPUT);
    Serial.println(F("[CAN] OK @ 250 kbps"));
  } else {
    Serial.printf("[CAN] init FAIL (%d). Check wiring/crystal.\n", rc);
  }
}

void initGPS() {
  gpsSerial.begin(9600, SERIAL_8N1, 32, 33);
  Serial.println(F("[GPS] UART started @ 9600"));
}

void initModem() {
  // Power on the SIM7600 (PWRKEY pulse 1 s)
  digitalWrite(SIM_PWRKEY_PIN, LOW);
  delay(1100);
  digitalWrite(SIM_PWRKEY_PIN, HIGH);
  delay(3000);

  simSerial.begin(115200, SERIAL_8N1, 16, 17);
  Serial.println(F("[GSM] init modem..."));
  if (!modem.restart()) {
    Serial.println(F("[GSM] restart failed"));
    return;
  }
  Serial.printf("[GSM] modem: %s\n", modem.getModemName().c_str());
  Serial.print(F("[GSM] connecting to network..."));
  if (!modem.waitForNetwork(60000L)) {
    Serial.println(F(" FAIL"));
    return;
  }
  Serial.println(F(" OK"));

  Serial.printf("[GSM] connecting GPRS '%s'...", APN);
  if (!modem.gprsConnect(APN, APN_USER, APN_PASS)) {
    Serial.println(F(" FAIL"));
    return;
  }
  Serial.println(F(" OK"));
  digitalWrite(LED_NET, HIGH);
}

void connectMQTT() {
  if (!modem.isGprsConnected()) {
    digitalWrite(LED_NET, LOW);
    return;
  }
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setBufferSize(1024);
  Serial.print(F("[MQTT] connecting..."));
  if (mqtt.connect(DEVICE_ID, MQTT_USER, MQTT_PASS)) {
    Serial.println(F(" OK"));
  } else {
    Serial.printf(" FAIL rc=%d\n", mqtt.state());
  }
}

// -----------------------------------------------------------------------------
// CAN FRAME PARSING
// -----------------------------------------------------------------------------
void readCanFrames() {
  uint32_t id;
  uint8_t  len;
  uint8_t  buf[8];

  while (CAN_MSGAVAIL == CAN.checkReceive()) {
    if (CAN.readMsgBuf(&id, &len, buf) != CAN_OK) break;
    digitalWrite(LED_CAN, HIGH);
    parseFrame(id, len, buf);
    digitalWrite(LED_CAN, LOW);
  }
}

void parseFrame(uint32_t id, uint8_t len, uint8_t *d) {
  // ---- OBD-II response (0x7E8..0x7EF) ----
  if (id >= 0x7E8 && id <= 0x7EF && len >= 3 && d[1] == 0x41) {
    uint8_t pid = d[2];
    switch (pid) {
      case 0x0C:  // RPM    A*256+B / 4
        if (len >= 5) tele.rpm = ((d[3] << 8) | d[4]) / 4;
        break;
      case 0x0D:  // Speed km/h
        if (len >= 4) {
          updateHarshEvents(d[3]);
          tele.speedKph = d[3];
        }
        break;
      case 0x05:  // Coolant temp = A - 40
        if (len >= 4) tele.coolantC = (int16_t)d[3] - 40;
        break;
      case 0x2F:  // Fuel %  = A * 100/255
        if (len >= 4) tele.fuelPct = (uint16_t)d[3] * 100 / 255;
        break;
      case 0x0B:  // MAP / boost (kPa)
        if (len >= 4) tele.boostKpa = d[3];
        break;
    }
    return;
  }

  // ---- J1939 PGNs (29-bit IDs on heavy trucks) ----
  uint32_t pgn = (id >> 8) & 0xFFFF;
  switch (pgn) {
    case 0xF004:                 // EEC1: engine RPM @ bytes 3-4
      if (len >= 5) tele.rpm = ((d[4] << 8) | d[3]) / 8;
      break;
    case 0xFEF1:                 // CCVS: speed @ bytes 1-2 (1/256 km/h)
      if (len >= 3) {
        uint16_t raw = (d[2] << 8) | d[1];
        uint8_t kph = raw / 256;
        updateHarshEvents(kph);
        tele.speedKph = kph;
      }
      break;
    case 0xFEEE:                 // ET1: coolant temp byte 0 (1 °C/bit, -40 offset)
      if (len >= 1) tele.coolantC = (int16_t)d[0] - 40;
      break;
    case 0xFEFC:                 // DD: fuel level byte 1 (0.4 %/bit)
      if (len >= 2) tele.fuelPct = (uint16_t)d[1] * 4 / 10;
      break;
    case 0xFEEC:                 // VDHR: high-resolution odometer
      if (len >= 4) {
        uint32_t raw = ((uint32_t)d[3] << 24) | ((uint32_t)d[2] << 16)
                     | ((uint32_t)d[1] << 8)  |  d[0];
        tele.odometerKm = raw / 200;   // 5 m/bit
      }
      break;
    case 0xFECA:                 // DM1: active DTCs — count lamp-on faults
      if (len >= 2) tele.dtcCount = d[1] & 0x0F;
      break;
  }
}

void updateHarshEvents(uint8_t newSpeed) {
  uint32_t now = millis();
  if (tele.lastSpeedTs > 0) {
    float dt = (now - tele.lastSpeedTs) / 1000.0f;
    if (dt > 0.05f && dt < 5.0f) {
      float dv = (float)newSpeed - tele.lastSpeed;
      float accel = dv / dt;          // km/h per second
      if (accel >  10.0f) tele.harshAccel++;
      if (accel < -12.0f) tele.harshBrake++;
    }
  }
  if (newSpeed == 0 && tele.rpm > 0) tele.idleSecs++;
  tele.lastSpeed   = newSpeed;
  tele.lastSpeedTs = now;
}

// -----------------------------------------------------------------------------
// LOGGING
// -----------------------------------------------------------------------------
String isoTimestamp() {
  if (!rtc.begin()) return String(millis());
  DateTime n = rtc.now();
  char buf[25];
  sprintf(buf, "%04d-%02d-%02dT%02d:%02d:%02dZ",
          n.year(), n.month(), n.day(), n.hour(), n.minute(), n.second());
  return String(buf);
}

void writeLogSample() {
  File f = SD.open(logFileName, FILE_APPEND);
  if (!f) {
    Serial.println(F("[SD] open fail"));
    return;
  }
  double lat = gps.location.isValid() ? gps.location.lat() : 0.0;
  double lon = gps.location.isValid() ? gps.location.lng() : 0.0;
  f.printf("%s,%.6f,%.6f,%u,%u,%d,%u,%u,%lu,%u,%u\n",
           isoTimestamp().c_str(), lat, lon,
           tele.speedKph, tele.rpm, tele.coolantC,
           tele.fuelPct, tele.boostKpa, tele.odometerKm,
           tele.dtcCount, tele.ignitionOn ? 1 : 0);
  f.close();
}

void publishTelemetry() {
  StaticJsonDocument<512> doc;
  doc["device"]   = DEVICE_ID;
  doc["vehicle"]  = VEHICLE_ID;
  doc["ts"]       = isoTimestamp();
  doc["lat"]      = gps.location.isValid() ? gps.location.lat() : 0;
  doc["lon"]      = gps.location.isValid() ? gps.location.lng() : 0;
  doc["spd"]      = tele.speedKph;
  doc["rpm"]      = tele.rpm;
  doc["coolant"]  = tele.coolantC;
  doc["fuel"]     = tele.fuelPct;
  doc["boost"]    = tele.boostKpa;
  doc["odo"]      = tele.odometerKm;
  doc["dtc"]      = tele.dtcCount;
  doc["ha"]       = tele.harshAccel;
  doc["hb"]       = tele.harshBrake;
  doc["idle"]     = tele.idleSecs;

  char payload[512];
  size_t n = serializeJson(doc, payload, sizeof(payload));
  if (mqtt.publish(MQTT_TOPIC, payload, n)) {
    Serial.printf("[MQTT] sent %u B\n", (unsigned)n);
  } else {
    Serial.println(F("[MQTT] publish fail"));
  }
}
