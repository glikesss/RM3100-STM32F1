#include <SPI.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>

// =====================================================
// PINS
// =====================================================

#define CS_PIN PB0
#define LED_PIN PC13

// =====================================================
// RM3100 CONFIGURATION
// =====================================================

#define CYCLE_COUNT 200
#define STATUS_REG 0x34
#define REVID_REG 0x36
#define MEAS_REG 0x24
#define MAX_MEASUREMENT_RATE 100

const float GAIN = 75.0f;

bool streamEnabled = true;

// =====================================================
// CALIBRATION
// Convention:
// corrected = (raw - offset) @ matrix
// The matrix is stored row-major.
// =====================================================

float OFFSET_X = 72.470f;
float OFFSET_Y = 43.565f;
float OFFSET_Z = -18.245f;

float M00 = 1.001378f;
float M01 = 0.004415f;
float M02 = -0.008825f;

float M10 = 0.003579f;
float M11 = 1.007212f;
float M12 = -0.006520f;

float M20 = -0.004877f;
float M21 = -0.004445f;
float M22 = 0.997336f;

// false = calibrated XYZ + magnitude
// true  = raw integer XYZ
bool rawOutput = false;

// =====================================================
// RUNTIME
// =====================================================

bool sensorReady = false;
bool measurementPending = false;

uint8_t measurementRate = 20;
unsigned long measurementInterval = 50;
unsigned long measurementStartedAt = 0;
unsigned long nextMeasurementTime = 0;

char serialBuffer[160];
uint8_t serialIndex = 0;
bool serialOverflow = false;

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
  uint16_t offTime = 100) {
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
    unsigned long duration = ledState ? ledOnTime : ledOffTime;
    if (now - ledTimer < duration) return;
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
    SPISettings(1000000, MSBFIRST, SPI_MODE3));

  digitalWrite(CS_PIN, LOW);
  SPI.transfer(reg | 0x80);
  uint8_t value = SPI.transfer(0x00);
  digitalWrite(CS_PIN, HIGH);

  SPI.endTransaction();
  return value;
}

void readRegisters(uint8_t reg, uint8_t *buffer, uint8_t length) {
  SPI.beginTransaction(
    SPISettings(1000000, MSBFIRST, SPI_MODE3));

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
    SPISettings(1000000, MSBFIRST, SPI_MODE3));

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

int32_t decode24(uint8_t b0, uint8_t b1, uint8_t b2) {
  int32_t value =
    ((int32_t)b0 << 16) | ((int32_t)b1 << 8) | (int32_t)b2;

  if (value & 0x800000) {
    value |= 0xFF000000;
  }

  return value;
}

// =====================================================
// MAGNETOMETER CALIBRATION
// Row-vector convention:
// [cx cy cz] = [dx dy dz] @ M
// =====================================================

void calibrateMagnetometer(
  int32_t x, int32_t y, int32_t z,
  float &bx, float &by, float &bz) {
  float dx = (float)x - OFFSET_X;
  float dy = (float)y - OFFSET_Y;
  float dz = (float)z - OFFSET_Z;

  float cx = dx * M00 + dy * M10 + dz * M20;
  float cy = dx * M01 + dy * M11 + dz * M21;
  float cz = dx * M02 + dy * M12 + dz * M22;

  bx = cx / GAIN;
  by = cy / GAIN;
  bz = cz / GAIN;
}

// =====================================================
// SERIAL COMMAND PROCESSING
// =====================================================

bool parseFloatValues(
  const char *input,
  float *values,
  uint8_t expectedCount) {
  char *endPtr;

  for (uint8_t i = 0; i < expectedCount; i++) {
    values[i] = strtof(input, &endPtr);

    if (endPtr == input || !isfinite(values[i])) {
      return false;
    }

    input = endPtr;

    if (i < expectedCount - 1) {
      if (*input != ',') {
        return false;
      }

      input++;
    }
  }

  // После последнего числа допускается только конец строки.
  return *input == '\0';
}

void processCommand(char *command) {



  if (strcmp(command, "STREAM=0") == 0) {
    streamEnabled = false;
    Serial.println("ACK,STREAM,OFF");
    return;
  }

  if (strcmp(command, "STREAM=1") == 0) {
    streamEnabled = true;
    Serial.println("ACK,STREAM,ON");
    return;
  }

  // RATE=1..MAX_MEASUREMENT_RATE
  if (strncmp(command, "RATE=", 5) == 0) {
    char *endPtr = NULL;
    long newRate = strtol(command + 5, &endPtr, 10);

    if (endPtr == command + 5 || *endPtr != '\0' || newRate < 1 || newRate > MAX_MEASUREMENT_RATE) {
      Serial.print("ERROR,RATE_RANGE,1-");
      Serial.println(MAX_MEASUREMENT_RATE);
      return;
    }

    measurementRate = (uint8_t)newRate;
    measurementInterval = 1000UL / measurementRate;

    Serial.print("ACK,RATE,");
    Serial.println(measurementRate);
    ledPattern(3, 40, 40);
    return;
  }

  // MODE=RAW
  if (strcmp(command, "MODE=RAW") == 0) {
    rawOutput = true;
    Serial.println("ACK,MODE,RAW");
    return;
  }

  // MODE=CAL
  if (strcmp(command, "MODE=CAL") == 0) {
    rawOutput = false;
    Serial.println("ACK,MODE,CAL");
    return;
  }

  // OFFSET=x,y,z
  if (strncmp(command, "OFFSET=", 7) == 0) {
    float values[3];

    if (!parseFloatValues(command + 7, values, 3)) {
      Serial.println("ERROR,OFFSET_FORMAT");
      return;
    }

    OFFSET_X = values[0];
    OFFSET_Y = values[1];
    OFFSET_Z = values[2];

    Serial.println("ACK,OFFSET");
    return;
  }

  // MATRIX=m00,m01,...,m22 (row-major)
  if (strncmp(command, "MATRIX=", 7) == 0) {
    float m[9];

    if (!parseFloatValues(command + 7, m, 9)) {
      Serial.println("ERROR,MATRIX_FORMAT");
      return;
    }

    M00 = m[0];
    M01 = m[1];
    M02 = m[2];

    M10 = m[3];
    M11 = m[4];
    M12 = m[5];

    M20 = m[6];
    M21 = m[7];
    M22 = m[8];

    Serial.println("ACK,MATRIX");
    return;
  }

  // GET_CAL
  if (strcmp(command, "GET_CAL") == 0) {
    Serial.print("CAL,OFFSET,");
    Serial.print(OFFSET_X, 6);
    Serial.print(",");
    Serial.print(OFFSET_Y, 6);
    Serial.print(",");
    Serial.println(OFFSET_Z, 6);

    Serial.print("CAL,MATRIX,");
    Serial.print(M00, 6);
    Serial.print(",");
    Serial.print(M01, 6);
    Serial.print(",");
    Serial.print(M02, 6);
    Serial.print(",");
    Serial.print(M10, 6);
    Serial.print(",");
    Serial.print(M11, 6);
    Serial.print(",");
    Serial.print(M12, 6);
    Serial.print(",");
    Serial.print(M20, 6);
    Serial.print(",");
    Serial.print(M21, 6);
    Serial.print(",");
    Serial.println(M22, 6);

    Serial.println("ACK,GET_CAL");
    return;
  }

  Serial.println("ERROR,UNKNOWN_COMMAND");
}

void processSerial() {
  while (Serial.available()) {
    char c = (char)Serial.read();

    if (c == '\n' || c == '\r') {
      if (serialOverflow) {
        Serial.println("ERROR,COMMAND_TOO_LONG");
      } else if (serialIndex > 0) {
        serialBuffer[serialIndex] = '\0';
        processCommand(serialBuffer);
      }

      serialIndex = 0;
      serialOverflow = false;
    } else if (!serialOverflow) {
      if (serialIndex < sizeof(serialBuffer) - 1) {
        serialBuffer[serialIndex++] = c;
      } else {
        serialOverflow = true;
      }
    }
  }
}

// =====================================================
// START MEASUREMENT
// =====================================================

void startMeasurement() {
  SPI.beginTransaction(
    SPISettings(1000000, MSBFIRST, SPI_MODE3));

  digitalWrite(CS_PIN, LOW);
  SPI.transfer(0x00);
  SPI.transfer(0x70);
  digitalWrite(CS_PIN, HIGH);

  SPI.endTransaction();

  measurementPending = true;
  measurementStartedAt = millis();
  nextMeasurementTime = measurementStartedAt + measurementInterval;
}

// =====================================================
// UPDATE MEASUREMENT
// =====================================================

void updateMeasurement() {
  if (streamEnabled) {
    // Здесь существующий вывод RAW/CAL
    unsigned long now = millis();

    if (!measurementPending) {
      if ((long)(now - nextMeasurementTime) >= 0) {
        startMeasurement();
      }
      return;
    }

    if (now - measurementStartedAt > 250) {
      measurementPending = false;
      Serial.println("ERROR,MEASUREMENT_TIMEOUT");
      ledPattern(5, 50, 50);
      return;
    }

    uint8_t status = readRegister(STATUS_REG);
    if (!(status & 0x80)) return;

    uint8_t data[9];
    readRegisters(MEAS_REG, data, 9);

    int32_t x = decode24(data[0], data[1], data[2]);
    int32_t y = decode24(data[3], data[4], data[5]);
    int32_t z = decode24(data[6], data[7], data[8]);

    if (rawOutput) {
      // Python calibration input: raw sensor counts.
      Serial.print(x);
      Serial.print(",");
      Serial.print(y);
      Serial.print(",");
      Serial.println(z);
    } else {
      float bx, by, bz;
      calibrateMagnetometer(x, y, z, bx, by, bz);

      float magnitude = sqrtf(bx * bx + by * by + bz * bz);

      // Calibrated output in approximately microtesla.
      Serial.print(bx, 3);
      Serial.print(",");
      Serial.print(by, 3);
      Serial.print(",");
      Serial.print(bz, 3);
      Serial.print(",");
      Serial.println(magnitude, 3);
    }

    measurementPending = false;

    measurementCounter++;
    if (measurementCounter >= 10) {
      measurementCounter = 0;
      if (!ledActive) ledPattern(1, 20, 20);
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

  uint8_t revision = readRegister(REVID_REG);
  Serial.print("INFO,REVID,");
  Serial.println(revision, HEX);

  if (revision != 0x22) {
    Serial.println("ERROR,SENSOR_NOT_FOUND");
    sensorReady = false;
    ledPattern(10, 50, 50);
    return;
  }

  writeCycleCounts(CYCLE_COUNT);

  uint8_t ccData[6];
  readRegisters(0x04, ccData, 6);

  uint16_t ccX = ((uint16_t)ccData[0] << 8) | ccData[1];
  uint16_t ccY = ((uint16_t)ccData[2] << 8) | ccData[3];
  uint16_t ccZ = ((uint16_t)ccData[4] << 8) | ccData[5];

  Serial.print("INFO,CC_X,");
  Serial.println(ccX);
  Serial.print("INFO,CC_Y,");
  Serial.println(ccY);
  Serial.print("INFO,CC_Z,");
  Serial.println(ccZ);

  if (ccX != CYCLE_COUNT || ccY != CYCLE_COUNT || ccZ != CYCLE_COUNT) {
    Serial.println("ERROR,CYCLE_COUNT_CONFIG");
    ledPattern(10, 50, 50);
    return;
  }

  sensorReady = true;
  measurementInterval = 1000UL / measurementRate;
  nextMeasurementTime = millis();

  Serial.println("INFO,RM3100_READY");
  Serial.println("INFO,DEFAULT_RATE,20");
  Serial.print("INFO,MAX_RATE,");
  Serial.println(MAX_MEASUREMENT_RATE);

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
