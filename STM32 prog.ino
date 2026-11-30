
#include <SPI.h>
#include <math.h>

// =====================================================
// PINS
// =====================================================

#define CS_PIN PB0
#define LED_PIN PC13

// =====================================================
// RM3100 CONFIGURATION
// =====================================================

#define CYCLE_COUNT 200
#define STATUS_REG  0x34
#define REVID_REG   0x36
#define MEAS_REG    0x24
#define MAX_MEASUREMENT_RATE 100

const float GAIN = 75.0f;

// =====================================================
// HARD IRON CALIBRATION
// =====================================================

const float OFFSET_X = 72.470f;
const float OFFSET_Y = 43.565f;
const float OFFSET_Z = -18.245f;

// =====================================================
// SOFT IRON MATRIX
// =====================================================

const float M00 =  1.001378f;
const float M01 =  0.004415f;
const float M02 = -0.008825f;

const float M10 =  0.003579f;
const float M11 =  1.007212f;
const float M12 = -0.006520f;

const float M20 = -0.004877f;
const float M21 = -0.004445f;
const float M22 =  0.997336f;

// =====================================================
// RUNTIME
// =====================================================

bool sensorReady = false;
bool measurementPending = false;

uint8_t measurementRate = 20;

unsigned long measurementInterval = 50;
unsigned long measurementStartedAt = 0;
unsigned long nextMeasurementTime = 0;

uint8_t serialBuffer[32];
uint8_t serialIndex = 0;

uint32_t measurementCounter = 0;

// =====================================================
// LED STATE MACHINE
// PC13: LOW = ON, HIGH = OFF
// =====================================================

bool ledActive = false;
bool ledState = false;

uint8_t ledPulses = 0;

uint16_t ledOnTime = 40;
uint16_t ledOffTime = 100;

unsigned long ledTimer = 0;

void ledOff() {
  digitalWrite(LED_PIN, HIGH);
  ledState = false;
  ledActive = false;
}

void ledPattern(
  uint8_t pulses,
  uint16_t onTime = 40,
  uint16_t offTime = 100
) {
  ledPulses = pulses;
  ledOnTime = onTime;
  ledOffTime = offTime;

  ledState = false;
  ledActive = true;
  ledTimer = 0;
}

void updateLed() {
  if (!ledActive) return;

  unsigned long now = millis();

  if (ledTimer != 0) {
    unsigned long duration =
      ledState ? ledOnTime : ledOffTime;

    if (now - ledTimer < duration) {
      return;
    }
  }

  ledTimer = now;

  if (!ledState) {
    if (ledPulses == 0) {
      ledOff();
      return;
    }

    digitalWrite(LED_PIN, LOW);
    ledState = true;
  } else {
    digitalWrite(LED_PIN, HIGH);
    ledState = false;
    ledPulses--;
  }
}

// =====================================================
// SPI REGISTER FUNCTIONS
// =====================================================

uint8_t readRegister(uint8_t reg) {
  SPI.beginTransaction(
    SPISettings(1000000, MSBFIRST, SPI_MODE3)
  );

  digitalWrite(CS_PIN, LOW);

  SPI.transfer(reg | 0x80);
  uint8_t value = SPI.transfer(0x00);

  digitalWrite(CS_PIN, HIGH);

  SPI.endTransaction();

  return value;
}

void readRegisters(
  uint8_t reg,
  uint8_t *buffer,
  uint8_t length
) {
  SPI.beginTransaction(
    SPISettings(1000000, MSBFIRST, SPI_MODE3)
  );

  digitalWrite(CS_PIN, LOW);

  SPI.transfer(reg | 0x80);

  for (uint8_t i = 0; i < length; i++) {
    buffer[i] = SPI.transfer(0x00);
  }

  digitalWrite(CS_PIN, HIGH);

  SPI.endTransaction();
}

void writeCycleCounts(uint16_t cc) {
  SPI.beginTransaction(
    SPISettings(1000000, MSBFIRST, SPI_MODE3)
  );

  digitalWrite(CS_PIN, LOW);

  SPI.transfer(0x04);

  for (uint8_t i = 0; i < 3; i++) {
    SPI.transfer((cc >> 8) & 0xFF);
    SPI.transfer(cc & 0xFF);
  }

  digitalWrite(CS_PIN, HIGH);

  SPI.endTransaction();
}

// =====================================================
// 24-BIT SIGNED CONVERSION
// =====================================================

int32_t decode24(
  uint8_t b0,
  uint8_t b1,
  uint8_t b2
) {
  int32_t value =
    ((int32_t)b0 << 16) |
    ((int32_t)b1 << 8) |
    (int32_t)b2;

  if (value & 0x800000) {
    value |= 0xFF000000;
  }

  return value;
}

// =====================================================
// MAGNETOMETER CALIBRATION
// =====================================================

void calibrateMagnetometer(
  int32_t x,
  int32_t y,
  int32_t z,
  float &bx,
  float &by,
  float &bz
) {
  float dx = x - OFFSET_X;
  float dy = y - OFFSET_Y;
  float dz = z - OFFSET_Z;

  float cx =
    dx * M00 +
    dy * M10 +
    dz * M20;

  float cy =
    dx * M01 +
    dy * M11 +
    dz * M21;

  float cz =
    dx * M02 +
    dy * M12 +
    dz * M22;

  bx = cx / GAIN;
  by = cy / GAIN;
  bz = cz / GAIN;
}

// =====================================================
// SERIAL COMMAND PROCESSING
// =====================================================

void processCommand(char *command) {
  if (strncmp(command, "RATE=", 5) != 0) {
    return;
  }

  int newRate = atoi(command + 5);

  if (newRate < 1 || newRate > MAX_MEASUREMENT_RATE) {
    Serial.print("ERROR,RATE_RANGE,1-");
    Serial.println(MAX_MEASUREMENT_RATE);
    ledPattern(5, 40, 40);
    return;
  }

  measurementRate = newRate;
  measurementInterval = 1000UL / measurementRate;

  Serial.print("ACK,RATE,");
  Serial.println(measurementRate);

  ledPattern(3, 40, 40);
}

void processSerial() {
  while (Serial.available()) {
    char c = Serial.read();

    if (c == '\n' || c == '\r') {
      if (serialIndex > 0) {
        serialBuffer[serialIndex] = '\0';

        processCommand((char*)serialBuffer);

        serialIndex = 0;
      }
    } else {
      if (serialIndex < sizeof(serialBuffer) - 1) {
        serialBuffer[serialIndex++] = c;
      } else {
        serialIndex = 0;
        Serial.println("ERROR,COMMAND_TOO_LONG");
      }
    }
  }
}

// =====================================================
// START MEASUREMENT
// =====================================================

void startMeasurement() {
  SPI.beginTransaction(
    SPISettings(1000000, MSBFIRST, SPI_MODE3)
  );

  digitalWrite(CS_PIN, LOW);

  SPI.transfer(0x00);
  SPI.transfer(0x70);

  digitalWrite(CS_PIN, HIGH);

  SPI.endTransaction();

  measurementPending = true;
  measurementStartedAt = millis();

  nextMeasurementTime =
    measurementStartedAt + measurementInterval;
}

// =====================================================
// UPDATE MEASUREMENT
// =====================================================

void updateMeasurement() {
  unsigned long now = millis();

  // Start a new measurement when possible.

  if (!measurementPending) {
    if (now >= nextMeasurementTime) {
      startMeasurement();
    }

    return;
  }

  // Check measurement timeout.

  if (now - measurementStartedAt > 250) {
    measurementPending = false;

    Serial.println("ERROR,MEASUREMENT_TIMEOUT");

    ledPattern(5, 50, 50);

    return;
  }

  // Check STATUS register.

  uint8_t status = readRegister(STATUS_REG);

  if (!(status & 0x80)) {
    return;
  }

  // Read XYZ data.

  uint8_t data[9];

  readRegisters(MEAS_REG, data, 9);

  int32_t x = decode24(data[0], data[1], data[2]);
  int32_t y = decode24(data[3], data[4], data[5]);
  int32_t z = decode24(data[6], data[7], data[8]);

  // Apply calibration.

  float bx, by, bz;

  calibrateMagnetometer(
    x, y, z,
    bx, by, bz
  );

  float magnitude = sqrt(
    bx * bx +
    by * by +
    bz * bz
  );

  // Output CSV.

  Serial.print(bx, 3);
  Serial.print(",");

  Serial.print(by, 3);
  Serial.print(",");

  Serial.print(bz, 3);
  Serial.print(",");

  Serial.println(magnitude, 3);

  measurementPending = false;

  // Activity indication: one pulse per 10 samples.

  measurementCounter++;

  if (measurementCounter >= 10) {
    measurementCounter = 0;

    if (!ledActive) {
      ledPattern(1, 20, 20);
    }
  }
}

// =====================================================
// SETUP
// =====================================================

void setup() {
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, HIGH);

  ledPattern(3, 100, 100);

  Serial.begin(115200);

  pinMode(CS_PIN, OUTPUT);
  digitalWrite(CS_PIN, HIGH);

  SPI.begin();

  Serial.println("INFO,RM3100_STARTING");

  // Check sensor revision.

  uint8_t revision = readRegister(REVID_REG);

  Serial.print("INFO,REVID,");
  Serial.println(revision, HEX);

  if (revision != 0x22) {
    Serial.println("ERROR,SENSOR_NOT_FOUND");

    sensorReady = false;

    ledPattern(10, 50, 50);

    return;
  }

  // Configure Cycle Count.

  writeCycleCounts(CYCLE_COUNT);

  // Verify Cycle Count.

  uint8_t ccData[6];

  readRegisters(0x04, ccData, 6);

  uint16_t ccX =
    ((uint16_t)ccData[0] << 8) | ccData[1];

  uint16_t ccY =
    ((uint16_t)ccData[2] << 8) | ccData[3];

  uint16_t ccZ =
    ((uint16_t)ccData[4] << 8) | ccData[5];

  Serial.print("INFO,CC_X,");
  Serial.println(ccX);

  Serial.print("INFO,CC_Y,");
  Serial.println(ccY);

  Serial.print("INFO,CC_Z,");
  Serial.println(ccZ);

  if (
    ccX != CYCLE_COUNT ||
    ccY != CYCLE_COUNT ||
    ccZ != CYCLE_COUNT
  ) {
    Serial.println("ERROR,CYCLE_COUNT_CONFIG");

    ledPattern(10, 50, 50);

    return;
  }

  sensorReady = true;

  measurementInterval =
    1000UL / measurementRate;

  nextMeasurementTime = millis();

  Serial.println("INFO,RM3100_READY");
  Serial.println("INFO,DEFAULT_RATE,20");
  Serial.print("INFO,MAX_RATE,");
  Serial.println(MAX_MEASUREMENT_RATE);

  // Sensor detected: two pulses.

  ledPattern(2, 100, 100);
}

// =====================================================
// MAIN LOOP
// =====================================================

void loop() {
  updateLed();

  processSerial();

  if (sensorReady) {
    updateMeasurement();
  }

  updateLed();
}
