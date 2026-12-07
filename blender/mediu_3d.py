"""
mediu_3d.py — Construiește mediul 3D (digital twin) al muzeului pentru heribot.

Pornește de la cele două modele glTF din `models/`:
  - muzeu_bucovina.glb : coridorul de muzeu (3 m x 14 m), cu exponatele L1..L3
    pe peretele stâng (x negativ) și R1..R3 pe peretele drept (x pozitiv)
  - robot_mecanum.glb  : platforma robotică heribot (avansul este pe axa locală +Y)

Scena rezultată conține câte o ancoră `Obiectiv_<id>` în fața fiecărui exponat,
robotul poziționat pe un traseu animat prin toate cele 6 obiective și o cameră
de ansamblu. Fișierul este salvat ca `heribot_digital_twin.blend` și se randează
o previzualizare PNG în `blender/randari/`.

Rulare (din rădăcina proiectului):
    blender --background --factory-startup --python blender/mediu_3d.py
"""

import os
import re
from collections import defaultdict

import bpy
from mathutils import Vector

# --- Căi -------------------------------------------------------------------
CALE_BLINDER = os.path.dirname(os.path.abspath(__file__))
CALE_RADACINA = os.path.dirname(CALE_BLINDER)
CALE_MODELE = os.path.join(CALE_RADACINA, "models")
CALE_MUZEU = os.path.join(CALE_MODELE, "muzeu_bucovina.glb")
CALE_ROBOT = os.path.join(CALE_MODELE, "robot_mecanum.glb")
CALE_BLEND = os.path.join(CALE_BLINDER, "heribot_digital_twin.blend")
CALE_RANDARI = os.path.join(CALE_BLINDER, "randari")

# --- Traseul turului ---------------------------------------------------------
# Oglindă din Python/obiective.py (OBIECTIVE_MUZEU): id-ul obiectivului, prefixul
# exponatului din modelul muzeului și partea pe care se află în sala de muzeu.
# Coridorul este pe axa Y, intrarea la y ≈ 0, "înainte" = +Y; stânga = -X, dreapta = +X.
ORDINE_OBIECTIVE = [
    (1, "L1", "Stânga"),
    (2, "R1", "Dreapta"),
    (3, "L2", "Stânga"),
    (4, "R2", "Dreapta"),
    (5, "L3", "Stânga"),
    (6, "R3", "Dreapta"),
]

DISTANTA_ANCHORA = 0.55   # la ce distanță de perete se oprește robotul (m)
FRAME_PAUZA = 40          # câte frame-uri stă robotul la fiecare obiectiv
Z_BALIZA = 0.45           # înălțimea balizei luminoase de deasupra robotului


def curata_scena() -> None:
    """Șterge tot din scena implicită."""
    bpy.ops.wm.read_factory_settings(use_empty=True)


def importa_model(cale: str) -> list:
    """Importă un fișier .glb și returnează obiectele noi create."""
    inainte = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=cale)
    return [o for o in bpy.data.objects if o not in inainte]


def calculeaza_grupuri_exponate() -> dict:
    """
    Grupează mesh-urile muzeului după prefixul L1..L3 / R1..R3 și calculează
    centrul fiecărui exponat în coordonate lume (folosit pentru ancore).
    """
    grupuri = defaultdict(lambda: {"xs": [], "ys": [], "zs": []})
    for o in bpy.data.objects:
        if o.type != "MESH":
            continue
        potrivire = re.match(r"^([LR]\d+)_", o.name)
        if not potrivire:
            continue
        for colt in o.bound_box:
            v = o.matrix_world @ Vector(colt)
            grupuri[potrivire.group(1)]["xs"].append(v.x)
            grupuri[potrivire.group(1)]["ys"].append(v.y)
            grupuri[potrivire.group(1)]["zs"].append(v.z)

    centre = {}
    for prefix, g in grupuri.items():
        centre[prefix] = Vector((
            (min(g["xs"]) + max(g["xs"])) / 2,
            (min(g["ys"]) + max(g["ys"])) / 2,
            (min(g["zs"]) + max(g["zs"])) / 2,
        ))
    return centre


def pozitie_ancora(centru_exponat: Vector) -> Vector:
    """Ancoră pe podea, în fața exponatului, deplasată spre centrul coridorului."""
    semn = 1.0 if centru_exponat.x > 0 else -1.0
    return Vector((semn * DISTANTA_ANCHORA, centru_exponat.y, 0.0))


def rotatie_spre_exponat(parte: str) -> float:
    """
    Unghiul de rotație pe Z pentru robot (avansul local este +Y):
    spre stânga (-X) = +90°, spre dreapta (+X) = -90°.
    """
    return 90.0 if parte == "Stânga" else -90.0


def creeaza_ancore(centre: dict) -> list:
    """Creează câte un empty `Obiectiv_<id>` + un marcaj vizibil pe podea."""
    ancore = []
    scena = bpy.context.scene
    for id_ob, prefix, parte in ORDINE_OBIECTIVE:
        centru = centre[prefix]
        pozitie = pozitie_ancora(centru)

        ancora = bpy.data.objects.new(f"Obiectiv_{id_ob}", None)
        ancora.empty_display_type = "SPHERE"
        ancora.empty_display_size = 0.15
        ancora.location = pozitie
        ancora["id"] = id_ob
        ancora["parte"] = parte
        ancora["prefix_exponat"] = prefix
        scena.collection.objects.link(ancora)
        ancore.append(ancora)

        # Inel plat, luminos, pe podea — marchează punctul de oprire în randări
        bpy.ops.mesh.primitive_cylinder_add(
            radius=0.3, depth=0.02, location=(pozitie.x, pozitie.y, 0.01)
        )
        marcaj = bpy.context.active_object
        marcaj.name = f"Marcaj_{id_ob}"
        material = bpy.data.materials.new(f"Marcaj_{id_ob}_Mat")
        material.use_nodes = True
        nod = material.node_tree.nodes["Principled BSDF"]
        nod.inputs["Base Color"].default_value = (0.05, 0.6, 0.95, 1.0)
        nod.inputs["Emission Color"].default_value = (0.05, 0.6, 0.95, 1.0)
        nod.inputs["Emission Strength"].default_value = 4.0
        marcaj.data.materials.append(material)

    return ancore


def plaseaza_robot() -> object:
    """
    Importă robotul, îl prinde într-un empty `heribot` și îl centrează:
    centrul bazei robotului ajunge în originea empty-ului, iar roțile ating podeaua.
    """
    obiecte_noi = importa_model(CALE_ROBOT)
    radacina = next(
        (o for o in obiecte_noi if o.parent is None and o.type == "EMPTY"),
        obiecte_noi[0],
    )

    # Centrul și cota minimă ale robotului în spațiul local al rădăcinii
    minime = Vector((1e9, 1e9, 1e9))
    maxime = Vector((-1e9, -1e9, -1e9))
    for o in [radacina] + list(radacina.children_recursive):
        if o.type != "MESH":
            continue
        for colt in o.bound_box:
            v = radacina.matrix_world.inverted() @ o.matrix_world @ Vector(colt)
            minime = Vector(map(min, minime, v))
            maxime = Vector(map(max, maxime, v))
    centru = (minime + maxime) / 2

    scena = bpy.context.scene
    ghid = bpy.data.objects.new("heribot", None)
    ghid.empty_display_type = "CIRCLE"
    ghid.empty_display_size = 0.25
    scena.collection.objects.link(ghid)

    radacina.parent = ghid  # `ghid` este identitate, deci poziția lumii se păstrează
    radacina.location = Vector((-centru.x, -centru.y, -minime.z))

    # Baliză luminoasă deasupra robotului — vizibilă și în vederea de ansamblu
    bpy.ops.mesh.primitive_ico_sphere_add(radius=0.06, location=(0, 0, Z_BALIZA))
    baliza = bpy.context.active_object
    baliza.name = "Baliza_heribot"
    material = bpy.data.materials.new("Baliza_Mat")
    material.use_nodes = True
    nod = material.node_tree.nodes["Principled BSDF"]
    nod.inputs["Base Color"].default_value = (1.0, 0.55, 0.1, 1.0)
    nod.inputs["Emission Color"].default_value = (1.0, 0.55, 0.1, 1.0)
    nod.inputs["Emission Strength"].default_value = 8.0
    baliza.data.materials.append(material)
    baliza.parent = ghid

    return ghid


def animeaza_traseul(ghid: object, ancore: list) -> None:
    """
    Animează deplasarea robotului: intră pe ușă (y ≈ 1, orientat înainte),
    apoi se oprește la fiecare ancoră, orientat spre exponatul aferent.
    """
    scena = bpy.context.scene

    def cheie(frame: int, pozitie: Vector, rot_z: float) -> None:
        ghid.location = pozitie
        ghid.rotation_euler = (0.0, 0.0, rot_z)
        ghid.keyframe_insert("location", frame=frame)
        ghid.keyframe_insert("rotation_euler", frame=frame)

    cheie(1, Vector((0.0, 1.0, 0.0)), 0.0)  # pornire de la intrare, orientat +Y
    for i, ancora in enumerate(ancore):
        frame = 1 + (i + 1) * FRAME_PAUZA
        cheie(frame, ancora.location.copy(), rotatie_spre_exponat(ancora["parte"]) * 3.141592653589793 / 180.0)

    scena.frame_start = 1
    scena.frame_end = 1 + len(ancore) * FRAME_PAUZA
    for fcurve in _fcurves(ghid.animation_data.action):
        for punct in fcurve.keyframe_points:
            punct.interpolation = "BEZIER"
    scena.frame_set(1)


def _fcurves(actiune) -> list:
    """Returnează toate fcurve-urile unei acțiuni (API clasic și slotted din Blender 4.4+)."""
    if hasattr(actiune, "fcurves"):
        return list(actiune.fcurves)
    rezultat = []
    for layer in actiune.layers:
        for strip in layer.strips:
            for channelbag in strip.channelbags:
                rezultat.extend(channelbag.fcurves)
    return rezultat


def adauga_camera_ansamblu() -> object:
    """Cameră fixă de ansamblu, poziționată în fața intrării în coridor."""
    scena = bpy.context.scene
    date_camera = bpy.data.cameras.new("Camera_Ansamblu")
    date_camera.lens = 24
    camera = bpy.data.objects.new("Camera_Ansamblu", date_camera)
    scena.collection.objects.link(camera)
    camera.location = (0.0, -4.2, 2.4)

    tinta = bpy.data.objects.new("Tinta_Ansamblu", None)
    tinta.location = (0.0, 7.0, 0.9)
    scena.collection.objects.link(tinta)

    constrangere = camera.constraints.new("TRACK_TO")
    constrangere.target = tinta
    constrangere.track_axis = "TRACK_NEGATIVE_Z"
    constrangere.up_axis = "UP_Y"
    scena.camera = camera
    return camera


def ajusteaza_lumini() -> None:
    """
    Lumina din glTF vine cu energii mici (wați); o amplificăm ca sala să fie
    bine iluminată în randare, și adăugăm un fundal ambiental discret.
    """
    for lumina in bpy.data.lights:
        lumina.energy *= 80.0

    lume = bpy.data.worlds.new("Lume_Muzeu")
    lume.use_nodes = True
    fundal = lume.node_tree.nodes["Background"]
    fundal.inputs["Color"].default_value = (0.04, 0.05, 0.07, 1.0)
    fundal.inputs["Strength"].default_value = 0.6
    bpy.context.scene.world = lume


def seteaza_randarea(scena) -> None:
    """Setări de randare: EEVEE (headless), PNG, rezoluție 16:9."""
    scena.render.engine = "BLENDER_EEVEE"
    scena.render.resolution_x = 960
    scena.render.resolution_y = 540
    scena.render.resolution_percentage = 100
    scena.render.image_settings.file_format = "PNG"
    scena.render.film_transparent = False


def construieste_scena():
    """
    Construiește scena twin-ului (muzeu + ancore + robot + cameră + lumină),
    fără animație și fără salvare. Returnează (ghid, ancore).
    Folosită și de `twin_live.py` pentru modul live.
    """
    curata_scena()
    importa_model(CALE_MUZEU)
    centre = calculeaza_grupuri_exponate()
    print("Exponate detectate:", {k: tuple(round(v, 2) for v in c) for k, c in sorted(centre.items())})

    ancore = creeaza_ancore(centre)
    ghid = plaseaza_robot()
    adauga_camera_ansamblu()
    ajusteaza_lumini()
    seteaza_randarea(bpy.context.scene)
    return ghid, ancore


def main() -> None:
    ghid, ancore = construieste_scena()
    animeaza_traseul(ghid, ancore)

    os.makedirs(CALE_RANDARI, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=CALE_BLEND)
    print("Scenă salvată:", CALE_BLEND)

    scena = bpy.context.scene
    scena.render.filepath = os.path.join(CALE_RANDARI, "preview.png")
    bpy.ops.render.render(write_still=True)
    print("Previzualizare randată:", scena.render.filepath)


if __name__ == "__main__":
    main()
