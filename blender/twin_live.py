"""
twin_live.py — Digital twin LIVE: server Blender care randează continuu scena și
o transmite (frame-uri PNG) către aplicația Python prin socket TCP local.

Aplicația trimite mesaje JSON delimitate prin „\\n”:
    {"tip": "stare",   "stare": "VORBESTE", "nivel": 0.7}   # stare + nivel audio 0..1
    {"tip": "obiectiv", "id": 3}                              # robotul se deplasează la Obiectiv_3
    {"tip": "camera",  "mod": "urmarire" | "ansamblu"}       # cameră urmărire robot / vedere de ansamblu

Robotul se mișcă lin (glide) spre ancora obiectivului curent, baliza își schimbă
culoarea după stare (aceleași culori ca în gui.py), iar lumina de pe robot
pulsează cu nivelul audio. Frame-urile sunt trimise ca: 4 octeți lungime (big-endian)
+ payload PNG.

Rulare (pornire automată din Python/digital_twin.py, sau manual):
    blender --background --factory-startup --python blender/twin_live.py -- --port 9877
"""

import json
import os
import socket
import struct
import sys
import threading
import time

import bpy
from mathutils import Matrix, Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mediu_3d as mediu  # refolosim construcția scenei (fără main, e protejat de __name__)


def parseaza_argumente() -> dict:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    argumente = {"port": 9877, "motor": "workbench"}
    for i, fanion in enumerate(argv):
        if fanion == "--port" and i + 1 < len(argv):
            argumente["port"] = int(argv[i + 1])
        elif fanion == "--motor" and i + 1 < len(argv):
            argumente["motor"] = argv[i + 1]
    return argumente


# Aceleași culori de stare ca în Python/gui.py (ACCENT_*)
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

REZOLUTIE_X = 640
REZOLUTIE_Y = 360
FPS_TINTA = 12
CALE_FRAME_TMP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "randari", "frame_live.png")


def pregateste_scena_live():
    """Construiește scena și returnează toate handle-urile necesare rulării live."""
    ghid, ancore = mediu.construieste_scena()
    scena = bpy.context.scene
    scena.render.resolution_x = REZOLUTIE_X
    scena.render.resolution_y = REZOLUTIE_Y
    scena.render.resolution_percentage = 100

    # Motor de randare: implicit Workbench (rapid chiar și pe randare software ~10fps);
    # "eevee" pentru lumină/umbrii mai realiste, dar mai lent fără GPU dedicat.
    motor = parseaza_argumente()["motor"]
    if motor == "eevee":
        scena.render.engine = "BLENDER_EEVEE"
        for lumina in bpy.data.lights:
            lumina.use_shadow = False
        if hasattr(scena.eevee, "taa_render_samples"):
            scena.eevee.taa_render_samples = 8
    else:
        scena.render.engine = "BLENDER_WORKBENCH"
        scena.display.shading.light = "STUDIO"
        scena.display.shading.color_type = "MATERIAL"  # culorile materialelor din glTF
        scena.display.shading.show_shadows = False
        scena.display.shading.show_cavity = True
        scena.display.shading.background_type = "WORLD"
    print(f"TWIN LIVE: motor randare = {scena.render.engine}", flush=True)

    # Robotul pornește la intrare, orientat înainte (+Y)
    ghid.location = Vector((0.0, 1.0, 0.0))
    ghid.rotation_euler = (0.0, 0.0, 0.0)

    # Cameră fără constraint — o orientăm manual în fiecare frame
    camera = bpy.data.objects["Camera_Ansamblu"]
    for constrangere in list(camera.constraints):
        camera.constraints.remove(constrangere)
    tinta_ansamblu = bpy.data.objects["Tinta_Ansamblu"].location.copy()

    # Baliza: material cu emisie (culoare după stare)
    baliza = bpy.data.objects["Baliza_heribot"]
    nod_bsdf = baliza.data.materials[0].node_tree.nodes["Principled BSDF"]

    # Lumina punctiformă de pe robot — pulsează cu nivelul audio
    date_lumina = bpy.data.lights.new("Lumina_heribot", type="POINT")
    date_lumina.energy = 0.5
    lumina = bpy.data.objects.new("Lumina_heribot", date_lumina)
    scena.collection.objects.link(lumina)
    lumina.parent = ghid
    lumina.location = (0.0, 0.0, 0.4)

    # Țintele obiectivelor precalculate (folosite doar din thread-ul server, fără bpy)
    tinte_obiective = {}
    for ancora in ancore:
        tinte_obiective[ancora["id"]] = (
            ancora.location.copy(),
            mediu.rotatie_spre_exponat(ancora["parte"]) * 3.141592653589793 / 180.0,
        )

    os.makedirs(os.path.dirname(CALE_FRAME_TMP), exist_ok=True)
    return scena, camera, tinta_ansamblu, ghid, baliza, nod_bsdf, date_lumina, tinte_obiective


def porneste_server(port: int, stare: dict, tinta_robot: dict, oprit: threading.Event):
    """Așteaptă un client TCP și pornește thread-ul care citește mesajele JSON linie-cu-linie."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(1)
    server.settimeout(0.5)
    print(f"TWIN LIVE: aștept client pe 127.0.0.1:{port} ...", flush=True)

    conn = None
    while conn is None and not oprit.is_set():
        try:
            conn, adresa = server.accept()
        except socket.timeout:
            continue
    if conn is None:
        server.close()
        return None
    print(f"TWIN LIVE: client conectat de la {adresa}", flush=True)
    conn.settimeout(None)

    def fir():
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
                with stare["lock"]:
                    if msg.get("tip") == "stare":
                        stare["stare"] = str(msg.get("stare", "INIT"))
                        stare["nivel"] = max(0.0, min(1.0, float(msg.get("nivel", 0.0))))
                    elif msg.get("tip") == "obiectiv":
                        id_ob = int(msg.get("id", 1))
                        stare["id_obiectiv"] = id_ob
                        if id_ob in tinta_robot["tinte"]:
                            tinta_robot["poz"], tinta_robot["rot"] = tinta_robot["tinte"][id_ob]
                    elif msg.get("tip") == "camera":
                        stare["camera"] = "ansamblu" if msg.get("mod") == "ansamblu" else "urmarire"

    threading.Thread(target=fir, daemon=True).start()
    return conn, server


def bucla_randare(conn, stare: dict, tinta_robot: dict, oprit: threading.Event, handle: dict):
    """Bucla principală: aplică starea curentă, randează un frame și îl trimite clientului."""
    scena = handle["scena"]
    camera = handle["camera"]
    ghid = handle["ghid"]
    baliza = handle["baliza"]
    nod_bsdf = handle["nod_bsdf"]
    date_lumina = handle["date_lumina"]
    tinta_ansamblu = handle["tinta_ansamblu"]
    scena.render.image_settings.file_format = "PNG"

    while not oprit.is_set():
        inceput = time.time()
        with stare["lock"]:
            snap = {k: stare[k] for k in ("stare", "nivel", "camera")}
            poz_tinta = tinta_robot["poz"].copy()
            rot_tinta = tinta_robot["rot"]

        # Glide lin robotului spre țintă
        ghid.location = ghid.location.lerp(poz_tinta, 0.08)
        ghid.rotation_euler.z += (rot_tinta - ghid.rotation_euler.z) * 0.08

        # Baliza: culoare după stare + puls pe nivel audio.
        # diffuse_color e culoarea afișată de Workbench (MATERIAL), Base Color cea din EEVEE.
        culoare = CULORI_STARE.get(snap["stare"], CULORI_STARE["INIT"])
        nod_bsdf.inputs["Base Color"].default_value = (*culoare, 1.0)
        nod_bsdf.inputs["Emission Color"].default_value = (*culoare, 1.0)
        nod_bsdf.inputs["Emission Strength"].default_value = 8.0 if snap["stare"] == "VORBESTE" else 4.0
        baliza.data.materials[0].diffuse_color = (*culoare, 1.0)
        if snap["stare"] in ("CAPTEAZA_VOCE", "VORBESTE"):
            puls = 1.0 + snap["nivel"] * 1.2
            baliza.scale = (puls, puls, puls)
            date_lumina.energy = 1.0 + snap["nivel"] * 40.0
        else:
            baliza.scale = (1.0, 1.0, 1.0)
            date_lumina.energy = 0.5

        # Cameră: urmărire robot sau vedere de ansamblu
        if snap["camera"] == "urmarire":
            rot = ghid.rotation_euler.z
            offset = Matrix.Rotation(rot, 4, "Z") @ Vector((0.0, -2.4, 1.7))
            poz_camera = ghid.location + offset
            # camera rămâne în interiorul coridorului (nu trece prin peretele frontal)
            poz_camera.y = max(poz_camera.y, 0.8)
            tinta = ghid.location + Matrix.Rotation(rot, 4, "Z") @ Vector((0.0, 1.5, 0.0)) + Vector((0.0, 0.0, 0.5))
        else:
            # Vedere de ansamblu din interiorul coridorului, de la intrare
            poz_camera = Vector((0.0, 0.6, 2.8))
            tinta = Vector((0.0, 8.0, 0.7))
        camera.location = poz_camera
        camera.rotation_euler = (tinta - poz_camera).to_track_quat("-Z", "Y").to_euler()
        scena.camera = camera

        # Randare frame și trimitere: [4 octeți lungime][PNG]
        scena.render.filepath = CALE_FRAME_TMP
        bpy.ops.render.render(write_still=True)
        with open(CALE_FRAME_TMP, "rb") as f:
            payload = f.read()
        try:
            conn.sendall(struct.pack(">I", len(payload)) + payload)
        except OSError:
            break

        durata = time.time() - inceput
        time.sleep(max(0.0, 1.0 / FPS_TINTA - durata))

    oprit.set()


def main() -> None:
    argumente = parseaza_argumente()
    handle = {}
    scena, camera, tinta_ansamblu, ghid, baliza, nod_bsdf, date_lumina, tinte = pregateste_scena_live()
    handle.update(
        scena=scena, camera=camera, tinta_ansamblu=tinta_ansamblu,
        ghid=ghid, baliza=baliza, nod_bsdf=nod_bsdf, date_lumina=date_lumina,
    )

    stare = {"stare": "INIT", "nivel": 0.0, "id_obiectiv": 1, "camera": "urmarire", "lock": threading.Lock()}
    tinta_robot = {"poz": Vector((0.0, 1.0, 0.0)), "rot": 0.0, "tinte": tinte}
    oprit = threading.Event()

    # Așteaptă conectarea clientului (blocant, cu timeout), apoi pornește bucla de randare
    rezultat = porneste_server(argumente["port"], stare, tinta_robot, oprit)
    if rezultat is None:
        print("TWIN LIVE: niciun client conectat, ies.", flush=True)
        return
    conn, server = rezultat
    try:
        bucla_randare(conn, stare, tinta_robot, oprit, handle)
    finally:
        conn.close()
        server.close()
    print("TWIN LIVE: client deconectat, închid Blender.", flush=True)
    bpy.ops.wm.quit_blender()


main()
