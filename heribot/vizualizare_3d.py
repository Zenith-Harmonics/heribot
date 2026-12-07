"""
vizualizare_3d.py — Widget OpenGL nativ (PySide6) pentru digital twin-ul muzeului.

Încarcă modelele din `models/` cu trimesh și le desenează cu PyOpenGL într-un
QOpenGLWidget (60 fps pe GPU, 30+ și pe randare software). Widget-ul poate fi:

  - încorporat direct în GUI-ul aplicației (folosit așa în gui.py, tab-ul „Muzeu 3D”);
  - rulat standalone într-o fereastră proprie, caz în care primește starea live
    prin socket TCP (mesaje JSON, câte unul pe linie):

        {"tip": "stare",   "stare": "VORBESTE", "nivel": 0.7}
        {"tip": "obiectiv", "id": 3}
        {"tip": "camera",  "mod": "urmarire" | "ansamblu"}

    python Python/vizualizare_3d.py --port 9878
    python Python/vizualizare_3d.py --self-test /tmp/frame.png   # măsoară fps și salvează un frame

Interacțiune cameră (modul „urmarire”): drag cu mouse-ul = orbitare în jurul
robotului, rotița = zoom. La schimbarea obiectivului, camera revine în spatele robotului.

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
import re
import socket
import sys
import threading

import numpy as np
import trimesh
from OpenGL import GL
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QApplication, QMainWindow

from config import CALE_RADACINA_PROIECT, VIRAJ_MS

CALE_MUZEU = os.path.join(CALE_RADACINA_PROIECT, "models", "muzeu_bucovina.glb")
CALE_ROBOT = os.path.join(CALE_RADACINA_PROIECT, "models", "robot_mecanum.glb")

# Ordinea obiectivelor din tur (oglindă din obiective.py): id -> (prefix exponat, parte)
ORDINE_OBIECTIVE = {
    1: ("L1", "Stânga"),
    2: ("R1", "Dreapta"),
    3: ("L2", "Stânga"),
    4: ("R2", "Dreapta"),
    5: ("L3", "Stânga"),
    6: ("R3", "Dreapta"),
}

DISTANTA_ANCHORA = 0.55   # la ce distanță de perete se oprește robotul (m)
CULOARE_MARCAJ = (0.05, 0.60, 0.95)
ALPHA_STICLA = 0.22       # transparența vitrinelor

# Pozițiile luminilor punctiforme din tavan, după luminile Point_* din model
# (coordonate trimesh: y în sus, coridorul spre -Z)
POZITII_LUMINI = [
    (0.0, 2.3, -2.5),
    (0.0, 2.3, -7.0),
    (0.0, 2.3, -11.5),
]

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


def rot_x(grad: float) -> np.ndarray:
    r = math.radians(grad)
    c, s = math.cos(r), math.sin(r)
    m = np.eye(4, dtype=np.float32)
    m[1, 1], m[1, 2] = c, -s
    m[2, 1], m[2, 2] = s, c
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


def este_sticla(mesh: trimesh.Trimesh) -> bool:
    """Detectează materialele transparente (vitrine): nume 'glass', alfa < 1 sau transmisie."""
    try:
        mat = mesh.visual.material
        nume = (getattr(mat, "name", "") or "").lower()
        factor = getattr(mat, "baseColorFactor", [255, 255, 255, 255])
        transmisie = getattr(mat, "transmissionFactor", 0.0) or 0.0
        return "glass" in nume or "sticla" in nume or factor[3] < 250 or transmisie > 0
    except Exception:
        return False


def construieste_franghie(x: float, z0: float, z1: float, y_cap: float = 0.88,
                          sag: float = 0.31, segmente: int = 48, latime: float = 0.024) -> trimesh.Trimesh:
    """
    Frânghie netedă (profil catenară) între două bile de stâlp, construită de la zero.
    Înlocuiește geometria din muzeu_bucovina.glb pentru nodurile *Rope* (unele au
    vârfuri corupte — spike în sus peste bilă — și doar 13 stații, deci colțuroase).
    Fațetele sunt duplicate cu ambele orientări ca să fie vizibile din orice parte.
    """
    ts = np.linspace(0.0, 1.0, segmente + 1)
    zs = z0 + (z1 - z0) * ts
    ys = y_cap - sag * (1.0 - (2.0 * ts - 1.0) ** 2)
    verts = np.empty((2 * (segmente + 1), 3), dtype=np.float64)
    verts[0::2] = np.column_stack([np.full_like(zs, x - latime / 2), ys, zs])
    verts[1::2] = np.column_stack([np.full_like(zs, x + latime / 2), ys, zs])
    fete = []
    for i in range(segmente):
        a = 2 * i
        fete.append([a, a + 1, a + 3])
        fete.append([a, a + 3, a + 2])
        fete.append([a, a + 3, a + 1])  # fața inversă
        fete.append([a, a + 2, a + 3])
    # normale explicite spre interiorul coridorului (altfel shader-ul primește ~0 și
    # frânghia iese albă); fațetele duble o fac vizibilă din ambele părți
    normala = np.array([-np.sign(x) if x != 0 else 1.0, 0.0, 0.0])
    return trimesh.Trimesh(
        vertices=verts,
        faces=np.array(fete),
        vertex_normals=np.tile(normala, (len(verts), 1)),
        process=False,
    )


def incarca_meshuri_din_glb(cale: str) -> list:
    """
    Returnează [(trimesh.Trimesh în coordonate lume, culoare, este_sticla), ...]
    pentru un .glb, păstrând ierarhia de noduri (fiecare geometrie în lume).
    """
    scena = trimesh.load(cale, force="scene")
    rezultat = []
    for nod in scena.graph.nodes_geometry:
        matrice, nume_geom = scena.graph[nod]
        mesh = scena.geometry[nume_geom].copy()
        mesh.apply_transform(matrice)
        rezultat.append((mesh, culoare_material(mesh), este_sticla(mesh)))
    return rezultat


def calculeaza_ancore(scena) -> dict:
    """
    Calculează ancorele obiectivelor din nodurile L1..L3 / R1..R3 ale muzeului:
    id -> (poziție pe podea în fața exponatului, rotație pe Y în grade).
    """
    grupuri = {}
    for nod in scena.graph.nodes_geometry:
        potrivire = re.match(r"^([LR]\d+)_", nod)
        if not potrivire:
            continue
        matrice, nume_geom = scena.graph[nod]
        mesh = scena.geometry[nume_geom]
        colturi = trimesh.bounds.corners(mesh.bounds) @ matrice[:3, :3].T + matrice[:3, 3]
        grup = grupuri.setdefault(potrivire.group(1), {"min": colturi.min(axis=0), "max": colturi.max(axis=0)})
        grup["min"] = np.minimum(grup["min"], colturi.min(axis=0))
        grup["max"] = np.maximum(grup["max"], colturi.max(axis=0))

    ancore = {}
    for id_ob, (prefix, parte) in ORDINE_OBIECTIVE.items():
        if prefix not in grupuri:
            continue
        centru = (grupuri[prefix]["min"] + grupuri[prefix]["max"]) / 2
        semn = 1.0 if centru[0] > 0 else -1.0
        pozitie = (semn * DISTANTA_ANCHORA, 0.0, float(centru[2]))
        # după răsturnarea modelului, „înainte” e -Z: RotY(+90) îl îndreaptă spre -X (Stânga)
        rotatie = 90.0 if parte == "Stânga" else -90.0
        ancore[id_ob] = (pozitie, rotatie)
    return ancore


# --- Shader ----------------------------------------------------------------------

VERTEX_SHADER = """
#version 330 core
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
uniform mat4 uModel, uView, uProj;
out vec3 vNormal;
out vec3 vWorld;
void main() {
    vec4 lume = uModel * vec4(aPos, 1.0);
    vWorld = lume.xyz;
    vNormal = mat3(uModel) * aNormal;
    gl_Position = uProj * uView * lume;
}
"""

FRAGMENT_SHADER = """
#version 330 core
in vec3 vNormal;
in vec3 vWorld;
uniform vec3 uColor;
uniform float uAlpha;
uniform vec3 uLuminiPunct[3];
out vec4 FragColor;

void main() {
    vec3 N = normalize(vNormal);
    // lumină ambientală hemisferică (tavan mai deschis, podea mai închisă)
    vec3 hemi = mix(vec3(0.16, 0.15, 0.14), vec3(0.50, 0.55, 0.65), N.y * 0.5 + 0.5);
    vec3 col = uColor * hemi * 1.15;
    // lumină direcțională (umple umbrele)
    vec3 Ldir = normalize(vec3(0.3, -1.0, 0.4));
    col += uColor * max(dot(N, -Ldir), 0.0) * 0.30;
    // cele 3 lumini punctiforme din tavanul coridorului
    for (int i = 0; i < 3; i++) {
        vec3 d = uLuminiPunct[i] - vWorld;
        float dist = length(d);
        float att = 2.5 / (1.0 + 0.6 * dist * dist);
        col += uColor * max(dot(N, d / max(dist, 1e-4)), 0.0) * att;
    }
    FragColor = vec4(col, uAlpha);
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

    def __init__(self, mesh: trimesh.Trimesh, culoare: tuple, alpha: float = 1.0):
        self.culoare = culoare
        self.alpha = alpha
        self.centru = mesh.centroid  # pentru sortarea transparențelor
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
        GL.glUniform1f(GL.glGetUniformLocation(program, "uAlpha"), self.alpha)
        GL.glBindVertexArray(self._vao)
        GL.glDrawElements(GL.GL_TRIANGLES, self.n_faces * 3, GL.GL_UNSIGNED_INT, None)
        GL.glBindVertexArray(0)


# --- Widget OpenGL ----------------------------------------------------------------


class Twin3DWidget(QOpenGLWidget):
    """
    Widget OpenGL care randează muzeul + robotul și reacționează la starea live.
    Poate fi încorporat într-o altă fereastră (gui.py) sau rulat standalone (main()).

    În modul „urmarire”, camera poate fi orbitată cu mouse-ul în jurul robotului
    (drag = yaw/pitch, rotiță = zoom); la fiecare obiectiv nou camera revine în spate.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(640, 360)
        self._lock = threading.Lock()
        self._stare = "INIT"
        self._nivel = 0.0
        self._camera = "urmarire"
        self._id_obiectiv = 1
        self._tinta_poz = None
        self._tinta_rot = 0.0
        self._odometrie_activ = False  # True când poziția vine din telemetria robotului fizic

        # Poziția robotului la intrare. După răsturnarea modelului, „înainte” e -Z
        # (roțile F sunt la z mai mare în glTF, iar răsturnarea inversează sensul),
        # deci rot = 0 îl orientează deja înspre coridor (-Z), nu spre perete.
        self.robot_poz = np.array([0.0, 0.0, -1.0], dtype=np.float32)
        self.robot_rot = 0.0
        # viteză liniară de glide a robotului (unități/s) — mișcare progresivă, fără teleport
        self._viteza_glide = 2.5
        # viteză de rotație a twin-ului (grade/s) — sincronizată cu virajul real:
        # 90° cât durează VIRAJ_MS, ca să nu "o ia înainte" când robotul fizic întârzie
        self._viteza_rot = 90.0 / max(0.3, VIRAJ_MS / 1000.0)

        # Orbită cameră în modul urmărire. Valorile curente sunt „eased” spre ținte,
        # ca mișcarea să fie fluidă (fără sărituri când tragem de mouse sau când
        # robotul se rotește la un exponat nou).
        self._yaw, self._yaw_t = 0.0, 0.0  # camera în spate la start (robotul privește -Z)
        self._pitch, self._pitch_t = 0.45, 0.45
        self._distanta, self._distanta_t = 2.8, 2.8
        self._ochi_actual = None  # poziția camerei, interpolată lin spre cea dorită
        self._drag_activ = None

        self._incarca_modele()
        if self._tinta_poz is None:  # fallback dacă modelul nu are prefixele L/R
            self._tinta_poz = np.array([0.0, 0.0, -2.5], dtype=np.float32)
            self._tinta_rot = 90.0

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
        """Robotul se deplasează lin la ancora obiectivului curent; camera revine în spate."""
        id_ob = obiectiv.get("id", 1)
        ancora = self._ancore.get(id_ob)
        if ancora is None:
            return
        with self._lock:
            self._id_obiectiv = id_ob
            # când robotul fizic e sincronizat prin telemetrie, poziția ȘI orientarea
            # vin de la el (seteaza_distanta/seteaza_heading); ancora dă doar poziția
            # în simulare pură (fără hardware)
            if not self._odometrie_activ:
                self._tinta_poz = np.array(ancora[0], dtype=np.float32)
                self._tinta_rot = ancora[1]
        # camera revine în spatele robotului (în coordonate lume, nu relative la robot)
        self._yaw_t = math.radians(ancora[1])
        self._pitch_t = 0.45
        self._distanta_t = 2.8

    def seteaza_camera(self, mod: str):
        """Comută camera: "urmarire" (robot) sau "ansamblu"."""
        with self._lock:
            self._camera = "ansamblu" if mod == "ansamblu" else "urmarire"

    def seteaza_distanta(self, distanta_m: float):
        """
        Sincronizare cu robotul fizic: poziția pe coridor vine din odometria lui
        (distanță măsurată de encodere, convertită în unități de scenă). Robotul
        virtual glidează progresiv spre z = -distanță (fără teleport); când odometria
        e activă, poziția nu mai e condusă de ancore, doar orientarea (la schimbarea
        obiectivului).
        """
        with self._lock:
            self._odometrie_activ = True
            # distanța vine în UNITĂȚI de scenă; coridorul e z ∈ [0, -14] — clamp ca
            # twin-ul să nu iasă din sală. NU setăm robot_poz direct (fără teleport):
            # doar ținta — robotul glidează progresiv spre ea în paintGL
            d = max(0.0, min(14.0, float(distanta_m)))
            self._tinta_poz = np.array([0.0, 0.0, -d], dtype=np.float32)

    def seteaza_heading(self, grade: float):
        """
        Sincronizare rotație cu robotul fizic: heading măsurat din encodere (diferențial
        stânga/dreapta). + = viraj stânga. Rotația e progresivă (la _viteza_rot),
        ca să urmeze fizicul, nu să sară înaintea lui.
        """
        with self._lock:
            self._tinta_rot = float(grade)

    def inchide(self):
        """Oprește bucla de randare (la închiderea aplicației)."""
        self._timer.stop()

    # --- Interacțiune mouse (orbitare cameră) --------------------------------------

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_activ = (event.position().x(), event.position().y())
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_activ is not None:
            x, y = event.position().x(), event.position().y()
            dx, dy = x - self._drag_activ[0], y - self._drag_activ[1]
            self._drag_activ = (x, y)
            # modificăm doar țintele; valorile curente sunt interpolate lin în paintGL
            self._yaw_t -= dx * 0.006
            self._pitch_t = float(np.clip(self._pitch_t + dy * 0.006, -0.05, 1.35))
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_activ = None
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        self._distanta_t = float(np.clip(self._distanta_t * (1.0 - event.angleDelta().y() * 0.001), 1.2, 7.0))
        self.update()
        super().wheelEvent(event)

    # --- Intern -------------------------------------------------------------------

    def _incarca_modele(self):
        scena_muzeu = trimesh.load(CALE_MUZEU, force="scene")
        self._ancore = calculeaza_ancore(scena_muzeu)
        self.meshuri_muzeu = []
        self.sticle_muzeu = []  # (mesh, culoare) — transparente, randate separat
        for nod in scena_muzeu.graph.nodes_geometry:
            matrice, nume_geom = scena_muzeu.graph[nod]
            mesh = scena_muzeu.geometry[nume_geom].copy()
            mesh.apply_transform(matrice)
            culoare = culoare_material(mesh)
            if "Rope" in nume_geom:
                # geometria frânghiilor din GLB e coruptă/coarse — o reconstruim netedă
                v = mesh.vertices
                mesh = construieste_franghie(
                    x=float(v[:, 0].mean()),
                    z0=float(v[:, 2].min()),
                    z1=float(v[:, 2].max()),
                )
            if este_sticla(mesh):
                self.sticle_muzeu.append((mesh, culoare))
            else:
                self.meshuri_muzeu.append((mesh, culoare))

        self.meshuri_robot = incarca_meshuri_din_glb(CALE_ROBOT)

        # Modelul robotului din glTF are corpul sub axa roților (capul în jos în
        # convenția Y-up): îl răsturnăm 180° în jurul axei X prin centrul lui, ca să
        # stea pe roți. Răsturnarea inversează și sensul „înainte” (devine -Z).
        toate = trimesh.util.concatenate([m for m, _, _ in self.meshuri_robot])
        minime, maxime = toate.bounds
        centru = (minime + maxime) / 2
        matrice_rasturnare = translatie(*centru) @ rot_x(180.0) @ translatie(*(-centru))
        for mesh, _, _ in self.meshuri_robot:
            mesh.apply_transform(matrice_rasturnare)

        # Centrul robotului în spațiul local (ca să-l așezăm cu centrul pe poziția curentă)
        toate = trimesh.util.concatenate([m for m, _, _ in self.meshuri_robot])
        minime, maxime = toate.bounds
        self.robot_offset = np.array(
            [-(minime[0] + maxime[0]) / 2, -minime[1], -(minime[2] + maxime[2]) / 2], dtype=np.float32
        )

        # Marcaje la fiecare obiectiv: inel plat pe podea + punct central. (Cilindrul
        # trimesh e în planul x-y — nerotat ar apărea ca o cupolă verticală ieșind din
        # podea, de asta îl rotesc 90° ca să stea în planul x-z, normala în sus.)
        inel = trimesh.creation.annulus(r_min=0.20, r_max=0.28, height=0.02, sections=48)
        inel.apply_transform(rot_x(-90.0))
        punct = trimesh.creation.cylinder(radius=0.045, height=0.024, sections=24)
        punct.apply_transform(rot_x(-90.0))
        self.marcaje = []
        for poz, _ in self._ancore.values():
            m = inel.copy()
            m.apply_translation([poz[0], 0.012, poz[2]])
            self.marcaje.append((m, CULOARE_MARCAJ, 1.0))
            p = punct.copy()
            p.apply_translation([poz[0], 0.014, poz[2]])
            self.marcaje.append((p, CULOARE_MARCAJ, 1.0))

        # ținta inițială = primul obiectiv
        if self._ancore:
            poz, rot = next(iter(self._ancore.values()))
            self._tinta_poz = np.array(poz, dtype=np.float32)
            self._tinta_rot = rot

    def initializeGL(self):
        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glEnable(GL.GL_CULL_FACE)
        GL.glClearColor(0.04, 0.05, 0.07, 1.0)
        self.program = compileaza_program()
        loc = GL.glGetUniformLocation(self.program, "uLuminiPunct")
        GL.glUseProgram(self.program)
        GL.glUniform3f(loc, *[0.0, 0.0, 0.0])  # placeholder; setăm vectorul mai jos
        lumini = np.array(POZITII_LUMINI, dtype=np.float32)
        GL.glUniform3fv(loc, 3, lumini)
        self._gl_muzeu = [self._upload(m, c, 1.0) for m, c in self.meshuri_muzeu]
        self._gl_sticle = [self._upload(m, c, ALPHA_STICLA) for m, c in self.sticle_muzeu]
        self._gl_robot = [self._upload(m, c, 1.0) for m, c, _ in self.meshuri_robot]
        self._gl_marcaje = [self._upload(m, c, a) for m, c, a in self.marcaje]

    def _upload(self, mesh, culoare, alpha) -> MeshGL:
        mg = MeshGL(mesh, culoare, alpha)
        mg.upload()
        return mg

    def resizeGL(self, w: int, h: int):
        GL.glViewport(0, 0, w, h)

    def _matrice_robot(self) -> np.ndarray:
        return translatie(*self.robot_poz) @ rot_y(self.robot_rot) @ translatie(*self.robot_offset)

    def _camera_urmarire(self):
        """
        Cameră orbitată în jurul robotului, în coordonate lume (nu relative la robot,
        deci nu se rotește când robotul se întoarce spre exponat). Valorile de orbită
        sunt interpolate lin spre ținte, iar poziția camerei este „eased” — fluid.
        """
        self._yaw += (self._yaw_t - self._yaw) * 0.18
        self._pitch += (self._pitch_t - self._pitch) * 0.18
        self._distanta += (self._distanta_t - self._distanta) * 0.18

        cp, sp = math.cos(self._pitch), math.sin(self._pitch)
        offset = np.array(
            [
                self._distanta * math.sin(self._yaw) * cp,
                self._distanta * sp + 0.4,
                self._distanta * math.cos(self._yaw) * cp,
            ],
            dtype=np.float32,
        )
        ochi_dorit = self.robot_poz + offset
        # camera rămâne în interiorul coridorului (x: ±1.45, z: 0 .. -14)
        ochi_dorit[0] = float(np.clip(ochi_dorit[0], -1.2, 1.2))
        ochi_dorit[2] = float(np.clip(ochi_dorit[2], -13.5, -0.3))

        if self._ochi_actual is None:
            self._ochi_actual = ochi_dorit.copy()
        else:
            self._ochi_actual += (ochi_dorit - self._ochi_actual) * 0.25

        tinta = self.robot_poz + np.array([0.0, 0.5, 0.0], dtype=np.float32)
        return self._ochi_actual, tinta

    def paintGL(self):
        with self._lock:
            camera_mod = self._camera
            tinta_poz = None if self._tinta_poz is None else self._tinta_poz.copy()
            tinta_rot = self._tinta_rot

        # Glide progresiv spre țintă: poziție liniară cu viteză constantă (nu teleport,
        # nu exponențial care "sare" repede), rotație eased
        if tinta_poz is not None:
            diff = tinta_poz - self.robot_poz
            dist = float(np.linalg.norm(diff))
            pas = min(dist, self._viteza_glide / 60.0)  # timer ~60 fps
            if dist > 1e-6:
                self.robot_poz += diff * (pas / dist)
            diferenta = (tinta_rot - self.robot_rot + 180) % 360 - 180
            pas = min(abs(diferenta), self._viteza_rot / 60.0)  # rotație progresivă, la viteza reală
            self.robot_rot += pas if diferenta >= 0 else -pas

        aspect = self.width() / max(1, self.height())
        proj = perspectiva(55.0, aspect, 0.05, 100.0)

        if camera_mod == "urmarire":
            ochi, tinta_cam = self._camera_urmarire()
        else:
            # vedere de ansamblu: cât mai în spate și sus, ca să cuprindă tot coridorul
            ochi = np.array([0.0, 3.25, 0.05], dtype=np.float32)
            tinta_cam = np.array([0.0, 0.2, -8.5], dtype=np.float32)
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

        # Sticla (vitrine): transparență, după opace, sortată de la depărtare spre cameră
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glDepthMask(GL.GL_FALSE)
        GL.glDisable(GL.GL_CULL_FACE)
        sticle_sortate = sorted(self._gl_sticle, key=lambda m: -np.linalg.norm(m.centru - ochi))
        for mg in sticle_sortate:
            mg.draw(self.program, ident, view, proj)
        GL.glEnable(GL.GL_CULL_FACE)
        GL.glDepthMask(GL.GL_TRUE)
        GL.glDisable(GL.GL_BLEND)

        self._frame_count += 1


# --- Server socket standalone (mesaje JSON, câte unul pe linie) --------------------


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
                widget.actualizeaza_obiectiv({"id": int(msg.get("id", 1))}, 0, len(ORDINE_OBIECTIVE))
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
