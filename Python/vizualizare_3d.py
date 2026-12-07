"""
vizualizare_3d.py — Widget OpenGL nativ (PySide6) pentru digital twin-ul muzeului.

Încarcă modelele din `models/` cu trimesh și le desenează cu PyOpenGL într-un
QOpenGLWidget (60 fps pe GPU, 30+ și pe randare software). Widget-ul poate fi:

  - încorporat direct în GUI-ul aplicației (folosit așa în gui.py, tab-ul „Muzeu 3D”);
  - rulat standalone într-o fereastră proprie, caz în care primește starea live
    prin socket TCP, același protocol JSON ca `blender/twin_live.py`:

        {"tip": "stare",   "stare": "VORBESTE", "nivel": 0.7}
        {"tip": "obiectiv", "id": 3}
        {"tip": "camera",  "mod": "urmarire" | "ansamblu"}

    python Python/vizualizare_3d.py --port 9878
    python Python/vizualizare_3d.py --self-test /tmp/frame.png   # măsoară fps și salvează un frame

API thread-safe al widget-ului (apelabil și din worker threads):
    seteaza_stare(stare, nivel_audio=0.0)
    actualizeaza_obiectiv(obiectiv, index, total)
    seteaza_camera(mod)
    inchide()

Notă coordonate: trimesh folosește convenția glTF Y-up → în acest fișier Y este
în sus, iar coridorul muzeului se întinde spre -Z.
"""

import json
import math
import os
import socket
import sys
import threading

import numpy as np
import trimesh
from OpenGL import GL
from PySide6.QtCore import QTimer
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QApplication, QMainWindow

from config import CALE_RADACINA_PROIECT

CALE_MUZEU = os.path.join(CALE_RADACINA_PROIECT, "models", "muzeu_bucovina.glb")
CALE_ROBOT = os.path.join(CALE_RADACINA_PROIECT, "models", "robot_mecanum.glb")

# Aceleași culori de stare ca în gui.py
CULORI_STARE = {
    "INIT": (0.984, 0.749, 0.141),
    "CALIBRARE": (0.984, 0.749, 0.141),
    "ASCULTA": (0.204, 0.827, 0.600),
    "CAPTEAZA_VOCE": (0.639, 0.898, 0.208),
    "PROCESEAZA": (0.984, 0.749, 0.141),
    "VORBESTE": (0.220, 0.745, 0.973),
    "INTRERUPT": (0.973, 0.443, 0.443),
    "MUT": (0.392, 0.455, 0.545),
}

# Ancorele obiectivelor (poziții pe podea, în fața exponatelor), măsurate din
# muzeu_bucovina.glb; id-ul corespunde cu OBIECTIVE_MUZEU din obiective.py.
# Coordonate trimesh: (x, y=0, z) cu z = -y_blender; (poziție, rotație pe Y în grade)
ANCORE = {
    1: ((-0.55, 0.0, -2.50), 90.0),    # L1 — Stânga
    2: ((0.55, 0.0, -2.72), -90.0),    # R1 — Dreapta
    3: ((-0.55, 0.0, -6.00), 90.0),    # L2 — Stânga
    4: ((0.55, 0.0, -6.00), -90.0),    # R2 — Dreapta
    5: ((-0.55, 0.0, -9.50), 90.0),    # L3 — Stânga
    6: ((0.55, 0.0, -9.50), -90.0),    # R3 — Dreapta
}

CULOARE_MARCAJ = (0.05, 0.60, 0.95)
Z_BALIZA = 0.45

# --- Matrici 4x4 (row-major, trimise la OpenGL cu transpose=GL_TRUE) ------------


def mat4_id() -> np.ndarray:
    return np.eye(4, dtype=np.float32)


def translatie(x: float, y: float, z: float) -> np.ndarray:
    m = np.eye(4, dtype=np.float32)
    m[0, 3], m[1, 3], m[2, 3] = x, y, z
    return m


def rot_y(grad: float) -> np.ndarray:
    r = math.radians(grad)
    c, s = math.cos(r), math.sin(r)
    m = np.eye(4, dtype=np.float32)
    m[0, 0], m[0, 2] = c, s
    m[2, 0], m[2, 2] = -s, c
    return m


def perspectiva(fovy: float, aspect: float, aproape: float, departe: float) -> np.ndarray:
    t = 1.0 / math.tan(math.radians(fovy) / 2.0)
    m = np.zeros((4, 4), dtype=np.float32)
    m[0, 0] = t / aspect
    m[1, 1] = t
    m[2, 2] = (departe + aproape) / (aproape - departe)
    m[2, 3] = 2.0 * departe * aproape / (aproape - departe)
    m[3, 2] = -1.0
    return m


def lookat(ochi: np.ndarray, tinta: np.ndarray, sus: np.ndarray) -> np.ndarray:
    f = tinta - ochi
    f = f / np.linalg.norm(f)
    s = np.cross(f, sus)
    s = s / np.linalg.norm(s)
    u = np.cross(s, f)
    m = np.eye(4, dtype=np.float32)
    m[0, :3], m[1, :3], m[2, :3] = s, u, -f
    m[0, 3] = -s @ ochi
    m[1, 3] = -u @ ochi
    m[2, 3] = f @ ochi
    return m


# --- Încărcare modele ------------------------------------------------------------


def culoare_material(mesh: trimesh.Trimesh) -> tuple:
    """Culoare medie a materialului glTF: textura (dacă există) × baseColorFactor."""
    try:
        mat = mesh.visual.material
        factor = np.array(getattr(mat, "baseColorFactor", [255, 255, 255, 255]), dtype=np.float32) / 255.0
        textura = getattr(mat, "baseColorTexture", None)
        if textura is not None:
            arr = np.asarray(textura.convert("RGB"), dtype=np.float32).reshape(-1, 3).mean(axis=0) / 255.0
            return tuple(np.clip(arr * factor[:3], 0.0, 1.0))
        return tuple(factor[:3])
    except Exception:
        return (0.8, 0.8, 0.8)


def incarca_meshuri_din_glb(cale: str) -> list:
    """Returnează [(trimesh.Trimesh în coordonate lume, culoare), ...] pentru un .glb."""
    scena = trimesh.load(cale, force="scene")
    rezultat = []
    for nod in scena.graph.nodes_geometry:
        matrice, nume_geom = scena.graph[nod]
        mesh = scena.geometry[nume_geom].copy()
        mesh.apply_transform(matrice)
        rezultat.append((mesh, culoare_material(mesh)))
    return rezultat


# --- Shader ----------------------------------------------------------------------

VERTEX_SHADER = """
#version 330 core
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
uniform mat4 uModel, uView, uProj;
out vec3 vNormal;
void main() {
    vec4 lume = uModel * vec4(aPos, 1.0);
    vNormal = mat3(uModel) * aNormal;
    gl_Position = uProj * uView * lume;
}
"""

FRAGMENT_SHADER = """
#version 330 core
in vec3 vNormal;
uniform vec3 uColor;
out vec4 FragColor;
void main() {
    vec3 lumina_dir = normalize(vec3(0.3, -1.0, 0.4));
    float dif = max(dot(normalize(vNormal), -lumina_dir), 0.0);
    vec3 col = uColor * (0.35 + 0.75 * dif);
    FragColor = vec4(col, 1.0);
}
"""


def compileaza_program() -> int:
    def shader(tip, sursa):
        sh = GL.glCreateShader(tip)
        GL.glShaderSource(sh, sursa)
        GL.glCompileShader(sh)
        if not GL.glGetShaderiv(sh, GL.GL_COMPILE_STATUS):
            raise RuntimeError(GL.glGetShaderInfoLog(sh).decode())
        return sh

    prog = GL.glCreateProgram()
    GL.glAttachShader(prog, shader(GL.GL_VERTEX_SHADER, VERTEX_SHADER))
    GL.glAttachShader(prog, shader(GL.GL_FRAGMENT_SHADER, FRAGMENT_SHADER))
    GL.glLinkProgram(prog)
    if not GL.glGetProgramiv(prog, GL.GL_LINK_STATUS):
        raise RuntimeError(GL.glGetProgramInfoLog(prog).decode())
    return prog


class MeshGL:
    """Un mesh trimesh uploadat pe GPU (VAO/VBO/IBO) cu culoare uniformă."""

    def __init__(self, mesh: trimesh.Trimesh, culoare: tuple):
        self.culoare = culoare
        self.n_faces = len(mesh.faces)
        self._inter = np.hstack([mesh.vertices, mesh.vertex_normals]).astype(np.float32)
        self._faces = mesh.faces.astype(np.uint32)
        self._vao = None

    def upload(self):
        self._vao = GL.glGenVertexArrays(1)
        GL.glBindVertexArray(self._vao)
        vbo = GL.glGenBuffers(1)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, vbo)
        GL.glBufferData(GL.GL_ARRAY_BUFFER, self._inter.nbytes, self._inter, GL.GL_STATIC_DRAW)
        ibo = GL.glGenBuffers(1)
        GL.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, ibo)
        GL.glBufferData(GL.GL_ELEMENT_ARRAY_BUFFER, self._faces.nbytes, self._faces, GL.GL_STATIC_DRAW)
        stride = 6 * 4
        GL.glVertexAttribPointer(0, 3, GL.GL_FLOAT, GL.GL_FALSE, stride, None)
        GL.glEnableVertexAttribArray(0)
        GL.glVertexAttribPointer(1, 3, GL.GL_FLOAT, GL.GL_FALSE, stride, GL.ctypes.c_void_p(3 * 4))
        GL.glEnableVertexAttribArray(1)
        GL.glBindVertexArray(0)

    def draw(self, program: int, model: np.ndarray, view: np.ndarray, proj: np.ndarray):
        GL.glUniformMatrix4fv(GL.glGetUniformLocation(program, "uModel"), 1, GL.GL_TRUE, model)
        GL.glUniformMatrix4fv(GL.glGetUniformLocation(program, "uView"), 1, GL.GL_TRUE, view)
        GL.glUniformMatrix4fv(GL.glGetUniformLocation(program, "uProj"), 1, GL.GL_TRUE, proj)
        GL.glUniform3f(GL.glGetUniformLocation(program, "uColor"), *self.culoare)
        GL.glBindVertexArray(self._vao)
        GL.glDrawElements(GL.GL_TRIANGLES, self.n_faces * 3, GL.GL_UNSIGNED_INT, None)
        GL.glBindVertexArray(0)


# --- Widget OpenGL ----------------------------------------------------------------


class Twin3DWidget(QOpenGLWidget):
    """
    Widget OpenGL care randează muzeul + robotul și reacționează la starea live.
    Poate fi încorporat într-o altă fereastră (gui.py) sau rulat standalone (main()).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(640, 360)
        self._lock = threading.Lock()
        self._stare = "INIT"
        self._nivel = 0.0
        self._camera = "urmarire"
        self._id_obiectiv = 1
        self._tinta_poz = np.array(ANCORE[1][0], dtype=np.float32)
        self._tinta_rot = ANCORE[1][1]

        # Poziția robotului (pornire la intrare, orientat înspre coridor = -Z)
        self.robot_poz = np.array([0.0, 0.0, -1.0], dtype=np.float32)
        self.robot_rot = 0.0

        self._incarca_modele()
        self._frame_count = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.update)
        self._timer.start(16)  # ~60 fps

    # --- API public thread-safe ---------------------------------------------------

    def seteaza_stare(self, stare: str, nivel_audio: float = 0.0):
        """Starea curentă a robotului (INIT, ASCULTA, VORBESTE, ...) + nivel audio 0..1."""
        with self._lock:
            self._stare = stare
            self._nivel = max(0.0, min(1.0, float(nivel_audio)))

    def actualizeaza_obiectiv(self, obiectiv: dict, index: int, total: int):
        """Robotul se deplasează lin la ancora obiectivului curent."""
        id_ob = obiectiv.get("id", 1)
        if id_ob in ANCORE:
            with self._lock:
                self._id_obiectiv = id_ob
                self._tinta_poz = np.array(ANCORE[id_ob][0], dtype=np.float32)
                self._tinta_rot = ANCORE[id_ob][1]

    def seteaza_camera(self, mod: str):
        """Comută camera: "urmarire" (robot) sau "ansamblu"."""
        with self._lock:
            self._camera = "ansamblu" if mod == "ansamblu" else "urmarire"

    def inchide(self):
        """Oprește bucla de randare (la închiderea aplicației)."""
        self._timer.stop()

    # --- Intern -------------------------------------------------------------------

    def _incarca_modele(self):
        self.meshuri_muzeu = incarca_meshuri_din_glb(CALE_MUZEU)
        self.meshuri_robot = incarca_meshuri_din_glb(CALE_ROBOT)

        # Centrul robotului în spațiul local (ca să-l așezăm cu centrul pe poziția curentă)
        toate = trimesh.util.concatenate([m for m, _ in self.meshuri_robot])
        minime, maxime = toate.bounds
        self.robot_offset = np.array(
            [-(minime[0] + maxime[0]) / 2, -minime[1], -(minime[2] + maxime[2]) / 2], dtype=np.float32
        )

        cilindru = trimesh.creation.cylinder(radius=0.3, height=0.02, sections=48)
        self.marcaje = []
        for poz, _ in ANCORE.values():
            m = cilindru.copy()
            m.apply_translation([poz[0], 0.01, poz[2]])
            self.marcaje.append((m, CULOARE_MARCAJ))
        self.baliza_mesh = trimesh.creation.icosphere(subdivisions=2, radius=0.06)

    def initializeGL(self):
        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glClearColor(0.04, 0.05, 0.07, 1.0)
        self.program = compileaza_program()
        self._gl_muzeu = [self._upload(m, c) for m, c in self.meshuri_muzeu]
        self._gl_robot = [self._upload(m, c) for m, c in self.meshuri_robot]
        self._gl_marcaje = [self._upload(m, c) for m, c in self.marcaje]
        self._gl_baliza = self._upload(self.baliza_mesh, (1.0, 0.55, 0.1))

    def _upload(self, mesh, culoare) -> MeshGL:
        mg = MeshGL(mesh, culoare)
        mg.upload()
        return mg

    def resizeGL(self, w: int, h: int):
        GL.glViewport(0, 0, w, h)

    def _matrice_robot(self) -> np.ndarray:
        return translatie(*self.robot_poz) @ rot_y(self.robot_rot) @ translatie(*self.robot_offset)

    def paintGL(self):
        with self._lock:
            stare = self._stare
            nivel = self._nivel
            camera_mod = self._camera
            tinta_poz = self._tinta_poz.copy()
            tinta_rot = self._tinta_rot

        # Glide lin spre țintă
        self.robot_poz += (tinta_poz - self.robot_poz) * 0.12
        diferenta = (tinta_rot - self.robot_rot + 180) % 360 - 180
        self.robot_rot += diferenta * 0.12

        aspect = self.width() / max(1, self.height())
        proj = perspectiva(55.0, aspect, 0.05, 100.0)

        if camera_mod == "urmarire":
            rot = rot_y(self.robot_rot)

            def roteste(offset: tuple) -> np.ndarray:
                # rotație 4x4 aplicată unui punct 3D (w=1)
                return (rot @ np.array([*offset, 1.0], dtype=np.float32))[:3]

            ochi = self.robot_poz + roteste((0.0, 1.7, 2.2))
            # camera rămâne în interiorul coridorului (x: ±1.45, z: 0 .. -14)
            ochi[0] = float(np.clip(ochi[0], -1.2, 1.2))
            ochi[2] = float(np.clip(ochi[2], -13.5, -0.3))
            tinta_cam = self.robot_poz + roteste((0.0, 0.5, -1.5))
        else:
            ochi = np.array([0.0, 2.8, -0.6], dtype=np.float32)
            tinta_cam = np.array([0.0, 0.7, -8.0], dtype=np.float32)
        view = lookat(ochi, tinta_cam, np.array([0.0, 1.0, 0.0], dtype=np.float32))

        GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
        GL.glUseProgram(self.program)

        ident = mat4_id()
        for mg in self._gl_muzeu:
            mg.draw(self.program, ident, view, proj)
        for mg in self._gl_marcaje:
            mg.draw(self.program, ident, view, proj)

        model_robot = self._matrice_robot()
        for mg in self._gl_robot:
            mg.draw(self.program, model_robot, view, proj)

        # Baliza: culoare după stare, puls pe nivel audio
        culoare = CULORI_STARE.get(stare, CULORI_STARE["INIT"])
        self._gl_baliza.culoare = culoare
        puls = 1.0 + nivel * 1.2 if stare in ("CAPTEAZA_VOCE", "VORBESTE") else 1.0
        model_baliza = model_robot @ translatie(0.0, Z_BALIZA, 0.0) @ np.diag([puls, puls, puls, 1.0]).astype(np.float32)
        self._gl_baliza.draw(self.program, model_baliza, view, proj)

        self._frame_count += 1


# --- Server socket standalone (același protocol ca blender/twin_live.py) -----------


def porneste_server_socket(port: int, widget: Twin3DWidget, oprit: threading.Event):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(1)
    server.settimeout(0.5)
    print(f"VIZ 3D: aștept client pe 127.0.0.1:{port} ...", flush=True)

    conn = None
    while conn is None and not oprit.is_set():
        try:
            conn, adresa = server.accept()
        except socket.timeout:
            continue
    if conn is None:
        server.close()
        return
    print(f"VIZ 3D: client conectat de la {adresa}", flush=True)

    buf = b""
    while not oprit.is_set():
        try:
            date = conn.recv(65536)
        except OSError:
            break
        if not date:
            break
        buf += date
        while b"\n" in buf:
            linie, buf = buf.split(b"\n", 1)
            try:
                msg = json.loads(linie.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if msg.get("tip") == "stare":
                widget.seteaza_stare(str(msg.get("stare", "INIT")), float(msg.get("nivel", 0.0)))
            elif msg.get("tip") == "obiectiv":
                widget.actualizeaza_obiectiv({"id": int(msg.get("id", 1))}, 0, 6)
            elif msg.get("tip") == "camera":
                widget.seteaza_camera(str(msg.get("mod", "urmarire")))
    conn.close()
    server.close()


# --- Main standalone ----------------------------------------------------------------


def parseaza_argumente() -> dict:
    argv = sys.argv[1:]
    argumente = {"port": 9878, "self_test": None}
    for i, fanion in enumerate(argv):
        if fanion == "--port" and i + 1 < len(argv):
            argumente["port"] = int(argv[i + 1])
        elif fanion == "--self-test" and i + 1 < len(argv):
            argumente["self_test"] = argv[i + 1]
    return argumente


def main():
    argumente = parseaza_argumente()
    oprit = threading.Event()

    format = QSurfaceFormat()
    format.setVersion(3, 3)
    format.setProfile(QSurfaceFormat.CoreProfile)
    QSurfaceFormat.setDefaultFormat(format)

    app = QApplication(sys.argv)
    widget = Twin3DWidget()
    threading.Thread(
        target=porneste_server_socket, args=(argumente["port"], widget, oprit), daemon=True
    ).start()

    fereastra = QMainWindow()
    fereastra.setWindowTitle("heribot — Digital Twin 3D (live)")
    fereastra.setCentralWidget(widget)
    fereastra.resize(960, 540)
    fereastra.show()

    if argumente["self_test"]:
        import time as _time

        def self_test():
            t0 = _time.time()
            while _time.time() - t0 < 2.0:
                app.processEvents()
                _time.sleep(0.01)
            widget.makeCurrent()
            w_, h_ = widget.width(), widget.height()
            buf = GL.glReadPixels(0, 0, w_, h_, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE)
            from PIL import Image

            arr = np.frombuffer(buf, dtype=np.uint8).reshape(h_, w_, 4)[::-1]
            Image.fromarray(arr, "RGBA").save(argumente["self_test"])
            print(f"SELF-TEST: frame salvat în {argumente['self_test']} | fps: {widget._frame_count / 2.0:.1f}", flush=True)
            app.quit()

        QTimer.singleShot(500, self_test)

    app.exec()
    oprit.set()
    widget.inchide()


if __name__ == "__main__":
    main()
