#include <WiFi.h>
#include <WebServer.h>
#include <ESPmDNS.h>

const char* ssid = "**";
const char* password = "***";

WebServer server(80);

// Live telemetry state from Arduino UNO
float currentDistanceM  = 0.0;
float targetDistanceM   = 0.0;
float headingDeg        = 0.0;
float remainingDistanceM = 0.0;
float frontObstacleCm   = -1.0;
int   currentSpeed      = 160;
String currentState     = "IDLE";
String lastEvent        = "BOOT";
String uartRxBuffer     = "";

// Connected Server-Sent Events (SSE) stream clients (supports up to 4 simultaneous external apps)
#define MAX_SSE_CLIENTS 4
WiFiClient sseClients[MAX_SSE_CLIENTS];

const char INDEX_HTML[] PROGMEM = R"rawliteral(
<!DOCTYPE html>
<html>
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1, user-scalable=no">
  <title>Heribot Live Stream Control</title>
  <style>
    body { font-family: sans-serif; text-align: center; background: #18181b; color: #fff; margin: 0; padding: 18px; }
    h2 { margin: 0 0 8px 0; }
    .telemetry { background: #27272a; border-radius: 12px; padding: 12px; max-width: 330px; margin: 10px auto; font-size: 14px; }
    .dist-val { font-size: 28px; font-weight: bold; color: #4ade80; }
    .badge { display: inline-block; padding: 3px 10px; border-radius: 999px; font-weight: bold; font-size: 12px; background: #3f3f46; margin-top: 6px; }
    .grid { display: grid; grid-template-columns: repeat(3, 95px); gap: 12px; justify-content: center; margin: 18px auto; }
    button { height: 80px; font-size: 17px; font-weight: bold; border: none; border-radius: 14px; background: #2563eb; color: white; touch-action: none; user-select: none; -webkit-user-select: none; cursor: pointer; }
    button:active { background: #1d4ed8; transform: scale(0.96); }
    .stop { background: #dc2626; }
    .row { margin: 12px auto; max-width: 330px; display: flex; gap: 8px; justify-content: center; }
    .row button { height: 44px; flex: 1; font-size: 14px; background: #3f3f46; }
    input[type="number"] { width: 110px; height: 42px; border-radius: 10px; border: 1px solid #52525b; background: #27272a; color: #fff; font-size: 16px; text-align: center; }
    .go-btn { background: #16a34a !important; }
  </style>
</head>
<body>
  <h2>Heribot Control</h2>
  <div class="telemetry">
    <div>Moved: <span class="dist-val" id="dist">0.000</span> m</div>
    <div id="sub">Target: 0.000 m | Left: 0.000 m | Front: -- cm</div>
    <div class="badge" id="stateBadge">STATE: IDLE (BOOT)</div>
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

    // Real-time push stream via Server-Sent Events (/events)
    const evtSource = new EventSource('/events');
    evtSource.onmessage = (e) => {
      const d = JSON.parse(e.data);
      document.getElementById('dist').innerText = d.distance_m.toFixed(3);
      const frontTxt = d.front_cm > 0 ? d.front_cm.toFixed(1) + ' cm' : 'Clear';
      document.getElementById('sub').innerText =
        `Target: ${d.target_m.toFixed(3)} m | Left: ${d.remaining_m.toFixed(3)} m | Front: ${frontTxt}`;
      const badge = document.getElementById('stateBadge');
      badge.innerText = `STATE: ${d.state} (${d.event})`;
      badge.style.background =
        d.event === 'TARGET_REACHED' ? '#16a34a' :
        d.state === 'OBSTACLE_WAIT' ? '#d97706' :
        d.state === 'IDLE' ? '#3f3f46' : '#2563eb';
    };
  </script>
</body>
</html>
)rawliteral";

String buildStatusJson() {
  String json = "{";
  json += "\"robot\":\"Heribot\",";
  json += "\"distance_m\":"  + String(currentDistanceM, 3)   + ",";
  json += "\"target_m\":"    + String(targetDistanceM, 3)    + ",";
  json += "\"remaining_m\":" + String(remainingDistanceM, 3) + ",";
  json += "\"front_cm\":"    + String(frontObstacleCm, 1)    + ",";
  json += "\"speed\":"       + String(currentSpeed)          + ",";
  json += "\"state\":\""     + currentState                  + "\",";
  json += "\"event\":\""     + lastEvent                     + "\",";
  json += "\"heading_deg\":" + String(headingDeg, 1)         + "";
  json += "}";
  return json;
}

void broadcastSSE(const String& json) {
  String payload = "event: message\ndata: " + json + "\n\n";
  for (int i = 0; i < MAX_SSE_CLIENTS; i++) {
    if (sseClients[i] && sseClients[i].connected()) {
      sseClients[i].print(payload);
    } else if (sseClients[i]) {
      sseClients[i].stop();
    }
  }
}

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

// Live SSE Streaming Endpoint: GET /events
void handleEvents() {
  WiFiClient client = server.client();
  client.println("HTTP/1.1 200 OK");
  client.println("Content-Type: text/event-stream");
  client.println("Cache-Control: no-cache");
  client.println("Connection: keep-alive");
  client.println("Access-Control-Allow-Origin: *");
  client.println();
  client.print("data: " + buildStatusJson() + "\n\n");

  for (int i = 0; i < MAX_SSE_CLIENTS; i++) {
    if (!sseClients[i] || !sseClients[i].connected()) {
      sseClients[i] = client;
      return;
    }
  }
  // Replace oldest slot if all 4 slots are full
  sseClients[0].stop();
  sseClients[0] = client;
}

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

void handleReset() {
  addCorsHeaders();
  Serial1.println("C");
  server.send(200, "application/json", "{\"ok\":true,\"robot\":\"Heribot\",\"distance_m\":0.0}");
}

void handleStatus() {
  addCorsHeaders();
  server.send(200, "application/json", buildStatusJson());
}

void parseArduinoLine(String line) {
  line.trim();
  // Format: DATA,<distance_m>,<target_m>,<remaining_m>,<front_cm>,<speed>,<state>,<event>,<heading_deg>
  if (!line.startsWith("DATA,")) return;

  int idx[8];
  int start = 5;
  for (int i = 0; i < 7; i++) {
    idx[i] = line.indexOf(',', start);
    if (idx[i] < 0) return;
    start = idx[i] + 1;
  }

  currentDistanceM   = line.substring(5, idx[0]).toFloat();
  targetDistanceM    = line.substring(idx[0] + 1, idx[1]).toFloat();
  remainingDistanceM = line.substring(idx[1] + 1, idx[2]).toFloat();
  frontObstacleCm    = line.substring(idx[2] + 1, idx[3]).toFloat();
  currentSpeed       = line.substring(idx[3] + 1, idx[4]).toInt();
  currentState       = line.substring(idx[4] + 1, idx[5]);
  lastEvent          = line.substring(idx[5] + 1, idx[6]);
  headingDeg         = line.substring(idx[6] + 1).toFloat();

  // Immediately push every Arduino update to all connected SSE stream listeners
  broadcastSSE(buildStatusJson());
}

void setup() {
  Serial.begin(115200);
  delay(1500);
  Serial.println("Starting Heribot Controller + Live SSE Stream...");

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
  server.on("/events", HTTP_GET, handleEvents);
  server.on("/events", HTTP_OPTIONS, handleOptions);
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