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
const unsigned long PING_TIMEOUT_US = 12000;

// Speed-adaptive obstacle thresholds
const float MIN_STOP_CM    = 12.0;
const float MAX_STOP_CM    = 32.0;
const float HYSTERESIS_CM  = 6.0;
const uint8_t CONFIRM_HITS = 2;

// Calibrated 60mm wheel constants
const float WHEEL_DIAMETER_M = 0.060;
const float WHEEL_CIRCUM_M   = PI * WHEEL_DIAMETER_M;
const float TICKS_PER_REV    = 1440.0;
const float METERS_PER_TICK  = WHEEL_CIRCUM_M / TICKS_PER_REV;

// Tick-uri per viraj 90° în loc (diferențial stânga/dreapta) — CALIBRABIL:
// măsurați cu robotul: marcați poziția, virați 90°, citiți |encFL-start|.
const float TURN_90_TICKS = 960.0;

// Distanța dintre roțile stânga și dreapta (m) — CALIBRABILĂ cu metrul.
// Cu ea, din encodere rezultă și HEADING-ul: unghi = (dreapta-stânga)*METERS_PER_TICK/TRACK_WIDTH.
const float TRACK_WIDTH_M = 0.16;

// Heading curent (grade, + = viraj stânga). Cu 4 encodere putem distinge translația
// de rotație: la translație toate roțile au același semn; la rotație stânga/dreapta
// au semne opuse, deci heading-ul vine din diferențial, nu din medie.
float headingDeg = 0.0;
long lastLeftTicks = 0;
long lastRightTicks = 0;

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

float activeTargetM = 0.0;
String inputBuffer = "";
String robotState = "IDLE";
String lastSentState = "";

// Forward declarations (prevents Arduino IDE default-argument prototype errors)
void resetOdometry();
void sendTelemetry(const char* eventName = "UPDATE");
void setRobotState(String newState, const char* eventName = "STATE_CHANGE");
void stopRobot(const char* eventName = "STOPPED");

void setup() {
  Serial.begin(9600);
  AFMS.begin();

  pinMode(TRIG_FRONT, OUTPUT);
  pinMode(ECHO_FRONT, INPUT);
  digitalWrite(TRIG_FRONT, LOW);

  resetOdometry();
  stopRobot("BOOT");
}

float pingSingleCm() {
  digitalWrite(TRIG_FRONT, LOW);
  delayMicroseconds(2);
  digitalWrite(TRIG_FRONT, HIGH);
  delayMicroseconds(10);
  digitalWrite(TRIG_FRONT, LOW);

  unsigned long duration = pulseIn(ECHO_FRONT, HIGH, PING_TIMEOUT_US);
  if (duration == 0) return 999.0;

  float cm = (duration * 0.0343) / 2.0;
  return (cm < 2.5) ? 999.0 : cm;
}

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

float leftAvgTicks()  { return (-encFL.read() - encRL.read()) / 2.0; }
float rightAvgTicks() { return ( encFR.read() + encRR.read()) / 2.0; }

// Actualizează headingDeg din diferențialul stânga/dreapta (apelată la fiecare telemetrie).
void updateHeading() {
  float l = leftAvgTicks();
  float r = rightAvgTicks();
  float dl = l - lastLeftTicks;
  float dr = r - lastRightTicks;
  lastLeftTicks = l;
  lastRightTicks = r;
  // viraj stânga: dreapta merge înainte (dr>0), stânga înapoi (dl<0) => heading crește
  headingDeg += (dr - dl) * METERS_PER_TICK / TRACK_WIDTH_M * 180.0 / PI;
}

void resetOdometry() {
  encFL.write(0);
  encRL.write(0);
  encRR.write(0);
  encFR.write(0);
  headingDeg = 0.0;
  lastLeftTicks = 0;
  lastRightTicks = 0;
}

float getAverageTicks() {
  return (leftAvgTicks() + rightAvgTicks()) / 2.0;
}

float getDistanceMeters() {
  return getAverageTicks() * METERS_PER_TICK;
}

// Streams: DATA,<distance_m>,<target_m>,<remaining_m>,<front_cm>,<speed>,<state>,<event>,<heading_deg>
void sendTelemetry(const char* eventName) {
  updateHeading();
  float dist = getDistanceMeters();
  float rem = (robotState == "MOVING_DIST" || robotState == "OBSTACLE_WAIT") ? abs(activeTargetM - dist) : 0.0;
  float safeFront = (frontDistCm > 400.0) ? -1.0 : frontDistCm;

  Serial.print("DATA,");
  Serial.print(dist, 3);
  Serial.print(",");
  Serial.print(activeTargetM, 3);
  Serial.print(",");
  Serial.print(rem, 3);
  Serial.print(",");
  Serial.print(safeFront, 1);
  Serial.print(",");
  Serial.print(currentSpeed);
  Serial.print(",");
  Serial.print(robotState);
  Serial.print(",");
  Serial.print(eventName);
  Serial.print(",");
  Serial.println(headingDeg, 1);

  lastSentState = robotState;
  lastTelemetryTime = millis();
}

void setRobotState(String newState, const char* eventName) {
  if (robotState != newState) {
    robotState = newState;
    sendTelemetry(eventName);
  }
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

void stopRobot(const char* eventName) {
  wantForward = false;
  activeTargetM = 0.0;
  brakeMotors();
  robotState = "IDLE";
  sendTelemetry(eventName);
}

void driveExactMeters(float deltaMeters, uint8_t baseSpeed) {
  // Odometria rămâne ABSOLUTĂ pe tot coridorul (reset doar la 'C' din aplicație).
  // M e delta RELATIV față de poziția curentă — dacă am face resetOdometry() aici,
  // telemetria distance_m ar deveni relativă și aplicația (twin 3D) s-ar desincroniza.
  float startDist = getDistanceMeters();
  activeTargetM = startDist + deltaMeters;
  uint8_t dir = (deltaMeters >= 0) ? FORWARD : BACKWARD;
  float goal = abs(deltaMeters);
  setRobotState("MOVING_DIST", "MOVE_STARTED");

  while (true) {
    updateFrontSensor();

    if (Serial.available() > 0) {
      if (Serial.peek() == 'S') {
        while (Serial.available() > 0) Serial.read();
        stopRobot("ABORTED");
        return;
      }
    }

    if (dir == FORWARD && obstacleBlocked) {
      brakeMotors();
      setRobotState("OBSTACLE_WAIT", "OBSTACLE_PAUSED");
      if (millis() - lastTelemetryTime >= 250) {
        sendTelemetry("OBSTACLE_WAIT");
      }
      delay(20);
      continue;
    }

    setRobotState("MOVING_DIST", "MOVE_RESUMED");

    float traveled = abs(getDistanceMeters() - startDist);
    float remaining = goal - traveled;
    if (remaining <= 0.0) break;

    uint8_t speed = baseSpeed;
    if (remaining < 0.12 && speed > 90) speed = 90;
    if (dir == FORWARD && frontDistCm < (getDynamicStopCm(speed) + 15.0) && speed > 85) {
      speed = 85;
    }

    long leftAvg  = (abs(-encFL.read()) + abs(-encRL.read())) / 2;
    long rightAvg = (abs( encFR.read()) + abs( encRR.read())) / 2;
    long diff = leftAvg - rightAvg;

    int leftPWM  = constrain(speed - (diff / 4), 70, 255);
    int rightPWM = constrain(speed + (diff / 4), 70, 255);

    drive(leftPWM, dir, rightPWM, dir);

    if (millis() - lastTelemetryTime >= 200) {
      sendTelemetry("MOVING");
    }
    delay(15);
  }

  brakeMotors();
  delay(200);
  wantForward = false;
  robotState = "IDLE";
  lastCmdTime = millis();
  sendTelemetry("TARGET_REACHED");
  activeTargetM = 0.0;
}

// Viraj 90° CLOSED-LOOP pe encodere (nu temporizat): până când diferențialul
// stânga/dreapta ajunge la TURN_90_TICKS. Rezolvă problema "robotul a rămas la 45°".
void turn90ClosedLoop(bool stanga) {
  long startFL = encFL.read();
  long startFR = encFR.read();
  float tinta = TURN_90_TICKS;
  uint8_t dirL = stanga ? BACKWARD : FORWARD;
  uint8_t dirR = stanga ? FORWARD : BACKWARD;
  setRobotState(stanga ? "LEFT" : "RIGHT", "TURN_STARTED");

  while (true) {
    if (Serial.available() > 0 && Serial.peek() == 'S') {
      while (Serial.available() > 0) Serial.read();
      stopRobot("ABORTED");
      return;
    }
    long dFL = labs(encFL.read() - startFL);
    long dFR = labs(encFR.read() - startFR);
    float progres = (dFL + dFR) / 2.0;
    if (progres >= tinta) break;
    uint8_t sp = currentSpeed;
    if (tinta - progres < 120 && sp > 90) sp = 90;  // încetinește la apropiere
    drive(sp, dirL, sp, dirR);
    if (millis() - lastTelemetryTime >= 200) sendTelemetry("TURNING");
    delay(15);
  }
  brakeMotors();
  delay(150);
  robotState = "IDLE";
  lastCmdTime = millis();
  sendTelemetry("TURN_DONE");
}

void processLine(String line) {
  line.trim();
  if (line.length() == 0) return;

  lastCmdTime = millis();
  char cmd = line.charAt(0);

  switch (cmd) {
    case 'F':
      wantForward = true;
      activeTargetM = 0.0;
      if (obstacleBlocked) {
        brakeMotors();
        setRobotState("OBSTACLE_WAIT", "OBSTACLE_PAUSED");
      } else {
        drive(currentSpeed, FORWARD, currentSpeed, FORWARD);
        setRobotState("FORWARD", "MOVING");
      }
      break;
    case 'B':
      wantForward = false;
      activeTargetM = 0.0;
      drive(currentSpeed, BACKWARD, currentSpeed, BACKWARD);
      setRobotState("BACKWARD", "MOVING");
      break;
    case 'L':
      wantForward = false;
      activeTargetM = 0.0;
      drive(currentSpeed, BACKWARD, currentSpeed, FORWARD);
      setRobotState("LEFT", "MOVING");
      break;
    case 'R':
      wantForward = false;
      activeTargetM = 0.0;
      drive(currentSpeed, FORWARD, currentSpeed, BACKWARD);
      setRobotState("RIGHT", "MOVING");
      break;
    case 'Q':  // viraj 90° stânga, closed-loop pe encodere
      turn90ClosedLoop(true);
      break;
    case 'P':  // viraj 90° dreapta, closed-loop pe encodere
      turn90ClosedLoop(false);
      break;
    case 'S':
      stopRobot("STOPPED");
      break;
    case 'C':
      resetOdometry();
      activeTargetM = 0.0;
      sendTelemetry("ODOMETRY_RESET");
      break;
    case '1': currentSpeed = 110; sendTelemetry("SPEED_CHANGED"); break;
    case '2': currentSpeed = 160; sendTelemetry("SPEED_CHANGED"); break;
    case '3': currentSpeed = 220; sendTelemetry("SPEED_CHANGED"); break;
    case 'V': {
      int spd = line.substring(1).toInt();
      if (spd >= 60 && spd <= 255) {
        currentSpeed = spd;
        sendTelemetry("SPEED_CHANGED");
      }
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
      setRobotState("OBSTACLE_WAIT", "OBSTACLE_PAUSED");
    } else if (!obstacleBlocked && robotState == "OBSTACLE_WAIT") {
      drive(currentSpeed, FORWARD, currentSpeed, FORWARD);
      setRobotState("FORWARD", "MOVE_RESUMED");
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
    stopRobot("FAILSAFE_STOP");
  }

  // Stream every 200ms while moving, or every 1000ms while idle
  unsigned long interval = (robotState == "IDLE") ? 1000 : 200;
  if (millis() - lastTelemetryTime >= interval) {
    sendTelemetry(robotState == "IDLE" ? "HEARTBEAT" : "MOVING");
  }
}