#include <Wire.h>
#include "QGPMaker_MotorShield.h"
#include "QGPMaker_Encoder.h"

QGPMaker_MotorShield AFMS = QGPMaker_MotorShield();

// Exact mapped motors (M1=FL, M2=RL, M3=RR, M4=FR)
QGPMaker_DCMotor *motorFL = AFMS.getMotor(1);
QGPMaker_DCMotor *motorRL = AFMS.getMotor(2);
QGPMaker_DCMotor *motorRR = AFMS.getMotor(3);
QGPMaker_DCMotor *motorFR = AFMS.getMotor(4);

// Exact mapped encoders initialized with calibrated 2880 ticks/rev (30:1 gearbox, 24 PPR)
QGPMaker_Encoder encFL(1, 2880);
QGPMaker_Encoder encRL(2, 2880);
QGPMaker_Encoder encRR(3, 2880);
QGPMaker_Encoder encFR(4, 2880);

// Calibrated 60mm wheel constants
const float WHEEL_DIAMETER_M = 0.060;
const float WHEEL_CIRCUM_M   = PI * WHEEL_DIAMETER_M;
const float TICKS_PER_REV    = 1440.0;
const float METERS_PER_TICK  = WHEEL_CIRCUM_M / TICKS_PER_REV;

uint8_t currentSpeed = 160;
unsigned long lastCmdTime = 0;
const unsigned long FAILSAFE_MS = 2500;
unsigned long lastTelemetryTime = 0;

String inputBuffer = "";
String robotState = "IDLE";

void setup() {
  Serial.begin(9600);
  AFMS.begin();
  resetOdometry();
  stopRobot();
}

void resetOdometry() {
  encFL.write(0);
  encRL.write(0);
  encRR.write(0);
  encFR.write(0);
}

float getAverageTicks() {
  long fl = -encFL.read();
  long rl = -encRL.read();
  long fr =  encFR.read();
  long rr =  encRR.read();
  return (fl + rl + fr + rr) / 4.0;
}

float getDistanceMeters() {
  return getAverageTicks() * METERS_PER_TICK;
}

void drive(uint8_t leftSpeed, uint8_t leftDir, uint8_t rightSpeed, uint8_t rightDir) {
  motorFL->setSpeed(leftSpeed);
  motorRL->setSpeed(leftSpeed);
  motorFL->run(leftDir);
  motorRL->run(leftDir);

  motorFR->setSpeed(rightSpeed);
  motorRR->setSpeed(rightSpeed);
  motorFR->run(rightDir);
  motorRR->run(rightDir);
}

void stopRobot() {
  drive(0, BRAKE, 0, BRAKE);
  robotState = "IDLE";
}

void sendTelemetry(float targetM = 0.0) {
  // Compact CSV line parsed by ESP32-C3: DATA,<distance_m>,<target_m>,<speed>,<state>
  Serial.print("DATA,");
  Serial.print(getDistanceMeters(), 3);
  Serial.print(",");
  Serial.print(targetM, 3);
  Serial.print(",");
  Serial.print(currentSpeed);
  Serial.print(",");
  Serial.println(robotState);
}

void driveExactMeters(float targetMeters, uint8_t baseSpeed) {
  resetOdometry();
  uint8_t dir = (targetMeters >= 0) ? FORWARD : BACKWARD;
  float goal = abs(targetMeters);
  robotState = "MOVING_DIST";
  unsigned long lastUpdate = 0;

  while (true) {
    // Allow immediate emergency stop ('S') from external app during a distance move
    if (Serial.available() > 0) {
      char peekChar = Serial.peek();
      if (peekChar == 'S') {
        while (Serial.available() > 0) Serial.read();
        break;
      }
    }

    float traveled = abs(getDistanceMeters());
    float remaining = goal - traveled;
    if (remaining <= 0.0) {
      break;
    }

    uint8_t speed = baseSpeed;
    if (remaining < 0.12 && speed > 90) {
      speed = 90;
    }

    long leftAvg  = (abs(-encFL.read()) + abs(-encRL.read())) / 2;
    long rightAvg = (abs( encFR.read()) + abs( encRR.read())) / 2;
    long diff = leftAvg - rightAvg;

    int leftPWM  = constrain(speed - (diff / 4), 70, 255);
    int rightPWM = constrain(speed + (diff / 4), 70, 255);

    drive(leftPWM, dir, rightPWM, dir);

    if (millis() - lastUpdate >= 200) {
      lastUpdate = millis();
      sendTelemetry(targetMeters);
    }
    delay(15);
  }

  stopRobot();
  delay(200);
  lastCmdTime = millis();
  sendTelemetry(targetMeters);
}

void processLine(String line) {
  line.trim();
  if (line.length() == 0) return;

  lastCmdTime = millis();
  char cmd = line.charAt(0);

  switch (cmd) {
    case 'F':
      drive(currentSpeed, FORWARD, currentSpeed, FORWARD);
      robotState = "FORWARD";
      break;
    case 'B':
      drive(currentSpeed, BACKWARD, currentSpeed, BACKWARD);
      robotState = "BACKWARD";
      break;
    case 'L':
      drive(currentSpeed, BACKWARD, currentSpeed, FORWARD);
      robotState = "LEFT";
      break;
    case 'R':
      drive(currentSpeed, FORWARD, currentSpeed, BACKWARD);
      robotState = "RIGHT";
      break;
    case 'S':
      stopRobot();
      break;
    case 'C':
      resetOdometry();
      sendTelemetry();
      break;
    case '1':
      currentSpeed = 110;
      break;
    case '2':
      currentSpeed = 160;
      break;
    case '3':
      currentSpeed = 220;
      break;
    case 'V': {
      // Custom PWM speed: e.g. "V180"
      int spd = line.substring(1).toInt();
      if (spd >= 60 && spd <= 255) currentSpeed = spd;
      break;
    }
    case 'M': {
      // Exact distance in meters: e.g. "M1.0" or "M-0.5"
      float dist = line.substring(1).toFloat();
      if (dist != 0.0) {
        driveExactMeters(dist, currentSpeed);
      }
      break;
    }
  }
}

void loop() {
  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      processLine(inputBuffer);
      inputBuffer = "";
    } else {
      inputBuffer += c;
    }
  }

  // Safety stop for manual hold-button driving
  if (robotState != "IDLE" && (millis() - lastCmdTime > FAILSAFE_MS)) {
    stopRobot();
  }

  // Stream live telemetry to ESP32-C3 every 250ms
  if (millis() - lastTelemetryTime >= 250) {
    lastTelemetryTime = millis();
    sendTelemetry();
  }
}