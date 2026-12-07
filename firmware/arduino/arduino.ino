#include <Wire.h>
#include "QGPMaker_MotorShield.h"
#include "QGPMaker_Encoder.h"

QGPMaker_MotorShield AFMS = QGPMaker_MotorShield();

// Exact mapped motors (M1=FL, M2=RL, M3=RR, M4=FR)
QGPMaker_DCMotor *motorFL = AFMS.getMotor(1);
QGPMaker_DCMotor *motorRL = AFMS.getMotor(2);
QGPMaker_DCMotor *motorRR = AFMS.getMotor(3);
QGPMaker_DCMotor *motorFR = AFMS.getMotor(4);

// Exact mapped encoders (1440 ticks/rev for 30:1 gearbox)
QGPMaker_Encoder encFL(1, 1440);
QGPMaker_Encoder encRL(2, 1440);
QGPMaker_Encoder encRR(3, 1440);
QGPMaker_Encoder encFR(4, 1440);

// Front HC-SR04 Pins
const int TRIG_FRONT = A0;
const int ECHO_FRONT = A1;
const unsigned long PING_TIMEOUT_US = 12000;  // ~2m max range

// Speed-adaptive obstacle thresholds (scales linearly with PWM speed 60..255)
const float MIN_STOP_CM        = 12.0;  // Stop distance at lowest speed (PWM 60)
const float MAX_STOP_CM        = 32.0;  // Stop distance at full speed (PWM 255)
const float HYSTERESIS_CM      = 6.0;   // Extra clear distance required before resuming
const uint8_t CONFIRM_HITS     = 2;     // Require 2 consecutive blocked readings to eliminate false stops

// Calibrated 60mm wheel constants
const float WHEEL_DIAMETER_M = 0.060;
const float WHEEL_CIRCUM_M   = PI * WHEEL_DIAMETER_M;
const float TICKS_PER_REV    = 1440.0;
const float METERS_PER_TICK  = WHEEL_CIRCUM_M / TICKS_PER_REV;

uint8_t currentSpeed = 160;
uint8_t activeDrivePWM = 160;
unsigned long lastCmdTime = 0;
const unsigned long FAILSAFE_MS = 2500;
unsigned long lastTelemetryTime = 0;
unsigned long lastSensorTime = 0;

float frontDistCm = 999.0;
uint8_t blockedHitCount = 0;
uint8_t clearHitCount = 0;
bool obstacleBlocked = false;
bool wantForward = false;

String inputBuffer = "";
String robotState = "IDLE";

void setup() {
  Serial.begin(9600);
  AFMS.begin();

  pinMode(TRIG_FRONT, OUTPUT);
  pinMode(ECHO_FRONT, INPUT);
  digitalWrite(TRIG_FRONT, LOW);

  resetOdometry();
  stopRobot();
}

// Single raw ultrasonic reading in cm (ignores impossible < 2.5cm transducer ringing)
float pingSingleCm() {
  digitalWrite(TRIG_FRONT, LOW);
  delayMicroseconds(2);
  digitalWrite(TRIG_FRONT, HIGH);
  delayMicroseconds(10);
  digitalWrite(TRIG_FRONT, LOW);

  unsigned long duration = pulseIn(ECHO_FRONT, HIGH, PING_TIMEOUT_US);
  if (duration == 0) return 999.0;

  float cm = (duration * 0.0343) / 2.0;
  if (cm < 2.5) return 999.0;  // Filter out acoustic ringing / impossible zero-range spikes
  return cm;
}

// 3-sample median filter to reject single-ping vibration or floor bounce noise
float readFilteredUltrasonicCm() {
  float a = pingSingleCm();
  delayMicroseconds(400);
  float b = pingSingleCm();
  delayMicroseconds(400);
  float c = pingSingleCm();

  if ((a <= b && b <= c) || (c <= b && b <= a)) return b;
  if ((b <= a && a <= c) || (c <= a && a <= b)) return a;
  return c;
}

// Calculates dynamic stop distance in cm based on current motor PWM speed
float getDynamicStopCm(uint8_t pwm) {
  int clamped = constrain((int)pwm, 60, 255);
  float ratio = (clamped - 60.0) / (255.0 - 60.0);
  return MIN_STOP_CM + ratio * (MAX_STOP_CM - MIN_STOP_CM);
}

void updateFrontSensor() {
  if (millis() - lastSensorTime < 45) return;
  lastSensorTime = millis();

  frontDistCm = readFilteredUltrasonicCm();

  uint8_t effectivePWM = (robotState == "IDLE" || robotState == "OBSTACLE_WAIT") ? currentSpeed : activeDrivePWM;
  float stopThresholdCm = getDynamicStopCm(effectivePWM);
  float resumeThresholdCm = stopThresholdCm + HYSTERESIS_CM;

  if (!obstacleBlocked) {
    if (frontDistCm <= stopThresholdCm) {
      blockedHitCount++;
      if (blockedHitCount >= CONFIRM_HITS) {
        obstacleBlocked = true;
        clearHitCount = 0;
      }
    } else {
      blockedHitCount = 0;
    }
  } else {
    if (frontDistCm >= resumeThresholdCm) {
      clearHitCount++;
      if (clearHitCount >= CONFIRM_HITS) {
        obstacleBlocked = false;
        blockedHitCount = 0;
      }
    } else {
      clearHitCount = 0;
    }
  }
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
  activeDrivePWM = max(leftSpeed, rightSpeed);
  motorFL->setSpeed(leftSpeed);
  motorRL->setSpeed(leftSpeed);
  motorFL->run(leftDir);
  motorRL->run(leftDir);

  motorFR->setSpeed(rightSpeed);
  motorRR->setSpeed(rightSpeed);
  motorFR->run(rightDir);
  motorRR->run(rightDir);
}

void brakeMotors() {
  activeDrivePWM = 0;
  drive(0, BRAKE, 0, BRAKE);
}

void stopRobot() {
  wantForward = false;
  brakeMotors();
  robotState = "IDLE";
}

void sendTelemetry(float targetM = 0.0) {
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
    updateFrontSensor();

    if (Serial.available() > 0) {
      if (Serial.peek() == 'S') {
        while (Serial.available() > 0) Serial.read();
        stopRobot();
        sendTelemetry(targetMeters);
        return;
      }
    }

    if (dir == FORWARD && obstacleBlocked) {
      brakeMotors();
      robotState = "OBSTACLE_WAIT";
      if (millis() - lastUpdate >= 250) {
        lastUpdate = millis();
        sendTelemetry(targetMeters);
      }
      delay(20);
      continue;
    }

    robotState = "MOVING_DIST";

    float traveled = abs(getDistanceMeters());
    float remaining = goal - traveled;
    if (remaining <= 0.0) break;

    uint8_t speed = baseSpeed;
    if (remaining < 0.12 && speed > 90) speed = 90;

    // Proportional slowdown if an object is detected within 15cm ahead of the dynamic stop zone
    if (dir == FORWARD && frontDistCm < (getDynamicStopCm(speed) + 15.0) && speed > 85) {
      speed = 85;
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
      wantForward = true;
      if (obstacleBlocked) {
        brakeMotors();
        robotState = "OBSTACLE_WAIT";
      } else {
        drive(currentSpeed, FORWARD, currentSpeed, FORWARD);
        robotState = "FORWARD";
      }
      break;
    case 'B':
      wantForward = false;
      drive(currentSpeed, BACKWARD, currentSpeed, BACKWARD);
      robotState = "BACKWARD";
      break;
    case 'L':
      wantForward = false;
      drive(currentSpeed, BACKWARD, currentSpeed, FORWARD);
      robotState = "LEFT";
      break;
    case 'R':
      wantForward = false;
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
    case '1': currentSpeed = 110; break;
    case '2': currentSpeed = 160; break;
    case '3': currentSpeed = 220; break;
    case 'V': {
      int spd = line.substring(1).toInt();
      if (spd >= 60 && spd <= 255) currentSpeed = spd;
      break;
    }
    case 'M': {
      wantForward = false;
      float dist = line.substring(1).toFloat();
      if (dist != 0.0) {
        driveExactMeters(dist, currentSpeed);
      }
      break;
    }
  }
}

void loop() {
  updateFrontSensor();

  if (wantForward) {
    if (obstacleBlocked && robotState != "OBSTACLE_WAIT") {
      brakeMotors();
      robotState = "OBSTACLE_WAIT";
    } else if (!obstacleBlocked && robotState == "OBSTACLE_WAIT") {
      drive(currentSpeed, FORWARD, currentSpeed, FORWARD);
      robotState = "FORWARD";
    }
  }

  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      processLine(inputBuffer);
      inputBuffer = "";
    } else {
      inputBuffer += c;
    }
  }

  if (robotState != "IDLE" && (millis() - lastCmdTime > FAILSAFE_MS)) {
    stopRobot();
  }

  if (millis() - lastTelemetryTime >= 250) {
    lastTelemetryTime = millis();
    sendTelemetry();
  }
}