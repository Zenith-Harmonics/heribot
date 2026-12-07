#include <WiFi.h>
#include <WebServer.h>
#include <ESPmDNS.h>

const char* ssid = "TP-Link_9E20";
const char* password = "13342999";

WebServer server(80);

// Latest telemetry received from Arduino UNO
float currentDistanceM = 0.0;
float targetDistanceM  = 0.0;
int   currentSpeed     = 160;
String currentState    = "IDLE";
String uartRxBuffer    = "";

const char INDEX_HTML[] PROGMEM = R"rawliteral(
<!DOCTYPE html>
<html>
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1, user-scalable=no">
  <title>Heribot Control</title>
  <style>
    body { font-family: sans-serif; text-align: center; background: #18181b; color: #fff; margin: 0; padding: 18px; }
    h2 { margin: 0 0 8px 0; }
    .telemetry { background: #27272a; border-radius: 12px; padding: 12px; max-width: 320px; margin: 10px auto; font-size: 15px; }
    .dist-val { font-size: 26px; font-weight: bold; color: #4ade80; }
    .grid { display: grid; grid-template-columns: repeat(3, 95px); gap: 12px; justify-content: center; margin: 18px auto; }
    button { height: 80px; font-size: 17px; font-weight: bold; border: none; border-radius: 14px; background: #2563eb; color: white; touch-action: none; user-select: none; -webkit-user-select: none; cursor: pointer; }
    button:active { background: #1d4ed8; transform: scale(0.96); }
    .stop { background: #dc2626; }
    .row { margin: 12px auto; max-width: 320px; display: flex; gap: 8px; justify-content: center; }
    .row button { height: 44px; flex: 1; font-size: 14px; background: #3f3f46; }
    input[type="number"] { width: 110px; height: 42px; border-radius: 10px; border: 1px solid #52525b; background: #27272a; color: #fff; font-size: 16px; text-align: center; }
    .go-btn { background: #16a34a !important; }
  </style>
</head>
<body>
  <h2>Heribot Control</h2>
  <div class="telemetry">
    <div>Distance: <span class="dist-val" id="dist">0.000</span> m</div>
    <div id="state">State: IDLE | Speed: 160</div>
  </div>

  <div class="grid">
    <div></div>
    <button onpointerdown="startMove('F')" onpointerup="stopMove()" onpointercancel="stopMove()">FWD</button>
    <div></div>
    <button onpointerdown="startMove('L')" onpointerup="stopMove()" onpointercancel="stopMove()">LEFT</button>
    <button class="stop" onclick="stopMove()">STOP</button>
    <button onpointerdown="startMove('R')" onpointerup="stopMove()" onpointercancel="stopMove()">RIGHT</button>
    <div></div>
    <button onpointerdown="startMove('B')" onpointerup="stopMove()" onpointercancel="stopMove()">BACK</button>
    <div></div>
  </div>

  <div class="row">
    <input type="number" id="metersInput" step="0.1" value="1.0" placeholder="Meters">
    <button class="go-btn" onclick="driveMeters()">Drive (m)</button>
    <button onclick="sendCmd('C')">Reset 0m</button>
  </div>

  <div class="row">
    <button onclick="sendCmd('1')">Slow</button>
    <button onclick="sendCmd('2')">Med</button>
    <button onclick="sendCmd('3')">Fast</button>
  </div>

  <script>
    let activeCmd = 'S';
    let keepAlive = null;
    let inFlight = false;

    function sendCmd(c, force = false) {
      if (inFlight && !force) return;
      inFlight = true;
      fetch('/cmd?c=' + encodeURIComponent(c))
        .catch(() => {})
        .finally(() => { inFlight = false; });
    }

    function startMove(c) {
      if (activeCmd === c) return;
      activeCmd = c;
      sendCmd(c, true);
      if (keepAlive) clearInterval(keepAlive);
      keepAlive = setInterval(() => {
        if (activeCmd !== 'S') sendCmd(activeCmd, false);
      }, 1000);
    }

    function stopMove() {
      activeCmd = 'S';
      if (keepAlive) { clearInterval(keepAlive); keepAlive = null; }
      sendCmd('S', true);
    }

    function driveMeters() {
      const m = parseFloat(document.getElementById('metersInput').value);
      if (!isNaN(m) && m !== 0) {
        sendCmd('M' + m, true);
      }
    }

    setInterval(() => {
      fetch('/status')
        .then(r => r.json())
        .then(d => {
          document.getElementById('dist').innerText = d.distance_m.toFixed(3);
          document.getElementById('state').innerText = 'State: ' + d.state + ' | Speed: ' + d.speed;
        })
        .catch(() => {});
    }, 300);
  </script>
</body>
</html>
)rawliteral";

void addCorsHeaders() {
  server.sendHeader("Access-Control-Allow-Origin", "*");
  server.sendHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
  server.sendHeader("Access-Control-Allow-Headers", "Content-Type");
}

void handleOptions() {
  addCorsHeaders();
  server.send(204);
}

void handleRoot() {
  server.send_P(200, "text/html", INDEX_HTML);
}

// Endpoint 1: Raw command (/cmd?c=F, /cmd?c=M1.0, /cmd?c=S, /cmd?c=C, /cmd?c=V180)
void handleCmd() {
  addCorsHeaders();
  if (server.hasArg("c")) {
    String c = server.arg("c");
    c.trim();
    if (c.length() > 0) {
      Serial1.println(c);
      server.send(200, "application/json", "{\"ok\":true,\"robot\":\"Heribot\",\"sent\":\"" + c + "\"}");
      return;
    }
  }
  server.send(400, "application/json", "{\"ok\":false,\"error\":\"Missing parameter c\"}");
}

// Endpoint 2: Clean REST endpoint (/move?dir=forward&speed=180 or /move?meters=1.5)
void handleMove() {
  addCorsHeaders();
  if (server.hasArg("speed")) {
    int spd = server.arg("speed").toInt();
    if (spd >= 60 && spd <= 255) {
      Serial1.println("V" + String(spd));
      delay(15);
    }
  }

  if (server.hasArg("meters")) {
    float m = server.arg("meters").toFloat();
    Serial1.println("M" + String(m, 3));
    server.send(200, "application/json", "{\"ok\":true,\"robot\":\"Heribot\",\"action\":\"drive_meters\",\"meters\":" + String(m, 3) + "}");
    return;
  }

  if (server.hasArg("dir")) {
    String dir = server.arg("dir");
    dir.toLowerCase();
    char cmd = 'S';
    if (dir == "forward" || dir == "f") cmd = 'F';
    else if (dir == "backward" || dir == "back" || dir == "b") cmd = 'B';
    else if (dir == "left" || dir == "l") cmd = 'L';
    else if (dir == "right" || dir == "r") cmd = 'R';
    else if (dir == "stop" || dir == "s") cmd = 'S';

    Serial1.println(cmd);
    server.send(200, "application/json", "{\"ok\":true,\"robot\":\"Heribot\",\"dir\":\"" + dir + "\"}");
    return;
  }

  server.send(400, "application/json", "{\"ok\":false,\"error\":\"Provide dir or meters\"}");
}

// Endpoint 3: Reset distance to 0.000m (/reset)
void handleReset() {
  addCorsHeaders();
  Serial1.println("C");
  server.send(200, "application/json", "{\"ok\":true,\"robot\":\"Heribot\",\"distance_m\":0.0}");
}

// Endpoint 4: Live JSON telemetry (/status)
void handleStatus() {
  addCorsHeaders();
  String json = "{";
  json += "\"robot\":\"Heribot\",";
  json += "\"distance_m\":" + String(currentDistanceM, 3) + ",";
  json += "\"target_m\":"   + String(targetDistanceM, 3)  + ",";
  json += "\"speed\":"      + String(currentSpeed)        + ",";
  json += "\"state\":\""    + currentState                + "\"";
  json += "}";
  server.send(200, "application/json", json);
}

void parseArduinoLine(String line) {
  line.trim();
  // Expected format: DATA,<distance_m>,<target_m>,<speed>,<state>
  if (!line.startsWith("DATA,")) return;

  int p1 = line.indexOf(',', 5);
  int p2 = line.indexOf(',', p1 + 1);
  int p3 = line.indexOf(',', p2 + 1);
  if (p1 < 0 || p2 < 0 || p3 < 0) return;

  currentDistanceM = line.substring(5, p1).toFloat();
  targetDistanceM  = line.substring(p1 + 1, p2).toFloat();
  currentSpeed     = line.substring(p2 + 1, p3).toInt();
  currentState     = line.substring(p3 + 1);
}

void setup() {
  Serial.begin(115200);
  delay(1500);
  Serial.println("Starting Heribot Controller + REST API...");

  // RX = GPIO 20, TX = GPIO 21
  Serial1.begin(9600, SERIAL_8N1, 20, 21);

  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setHostname("heribot");
  WiFi.begin(ssid, password);
  WiFi.setTxPower(WIFI_POWER_8_5dBm);

  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
  }

  Serial.print("\nHeribot Connected! IP: http://");
  Serial.println(WiFi.localIP());
  if (MDNS.begin("heribot")) {
    Serial.println("mDNS active: http://heribot.local");
  }

  server.on("/", HTTP_GET, handleRoot);
  server.on("/cmd", HTTP_GET, handleCmd);
  server.on("/cmd", HTTP_OPTIONS, handleOptions);
  server.on("/move", HTTP_GET, handleMove);
  server.on("/move", HTTP_OPTIONS, handleOptions);
  server.on("/reset", HTTP_GET, handleReset);
  server.on("/reset", HTTP_OPTIONS, handleOptions);
  server.on("/status", HTTP_GET, handleStatus);
  server.on("/status", HTTP_OPTIONS, handleOptions);
  server.begin();
}

void loop() {
  server.handleClient();

  while (Serial1.available() > 0) {
    char c = Serial1.read();
    if (c == '\n') {
      parseArduinoLine(uartRxBuffer);
      uartRxBuffer = "";
    } else if (c != '\r') {
      uartRxBuffer += c;
    }
  }
}