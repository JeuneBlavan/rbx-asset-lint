"""Builds small FBX, GLB, PNG, JPEG, TGA and BMP files in memory, so the tests need no binary fixtures."""

from __future__ import annotations

import json
import struct
import zlib

CUBE_POSITIONS = [
    (-1.0, -1.0, -1.0), (1.0, -1.0, -1.0), (1.0, 1.0, -1.0), (-1.0, 1.0, -1.0),
    (-1.0, -1.0, 1.0), (1.0, -1.0, 1.0), (1.0, 1.0, 1.0), (-1.0, 1.0, 1.0),
]
CUBE_FACES = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
QUAD_UVS = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]


def cube(name="Cube", **changes):
    """One closed cube with one UV set and one material; keyword arguments replace any of its fields."""
    mesh = {
        "name": name,
        "positions": CUBE_POSITIONS,
        "faces": CUBE_FACES,
        "uv_sets": [QUAD_UVS * 6],
        "face_materials": [0] * 6,
        "weights": {},
    }
    mesh.update(changes)
    return mesh


# --- FBX ------------------------------------------------------------------------------------------------------


class Array:
    """A typed FBX array property. code is d, f, i, l or b."""

    def __init__(self, code, values, compress=False, declared=None):
        self.code, self.values, self.compress, self.declared = code, list(values), compress, declared


def _property(value):
    if isinstance(value, Array):
        code = {"l": "q", "b": "?"}.get(value.code, value.code)
        raw = struct.pack("<%d%s" % (len(value.values), code), *value.values)
        data = zlib.compress(raw) if value.compress else raw
        count = len(value.values) if value.declared is None else value.declared
        return value.code.encode() + struct.pack("<III", count, int(value.compress), len(data)) + data
    if isinstance(value, bytes):
        return b"R" + struct.pack("<I", len(value)) + value
    if isinstance(value, str):
        data = value.encode("utf-8")
        return b"S" + struct.pack("<I", len(data)) + data
    if isinstance(value, float):
        return b"D" + struct.pack("<d", value)
    return b"L" + struct.pack("<q", value)


def _node(name, properties, children, offset, wide):
    head = struct.Struct("<QQQ" if wide else "<III")
    null = b"\0" * (head.size + 1)
    props = b"".join(_property(p) for p in properties)
    start = offset + head.size + 1 + len(name)
    body = props
    if children:
        for child in children:
            body += _node(child[0], child[1], child[2], start + len(body), wide)
        body += null
    return head.pack(start + len(body), len(properties), len(props)) + bytes([len(name)]) + name.encode() + body


def fbx_from_nodes(nodes, version=7400):
    wide = version >= 7500
    out = b"Kaydara FBX Binary  \x00\x1a\x00" + struct.pack("<I", version)
    for name, properties, children in nodes:
        out += _node(name, properties, children, len(out), wide)
    return out + b"\0" * (25 if wide else 13) + b"\0" * 176


def fbx(meshes=(), bones=(), animations=(), textures=(), version=7400, compress=False):
    """bones: (name, parent name or None). A mesh's weights: {bone name: {vertex index: weight}}."""
    objects, links, property_links, ids = [], [], [], iter(range(1000, 10_000_000))
    bone_ids = {}
    for name, parent in bones:
        bone_ids[name] = next(ids)
        objects.append(("Model", [bone_ids[name], name + "\0\1Model", "LimbNode"], []))
        links.append((bone_ids[name], bone_ids[parent] if parent else 0))
    for mesh in meshes:
        geometry, model = next(ids), next(ids)
        index = [i if k < len(face) - 1 else ~i for face in mesh["faces"] for k, i in enumerate(face)]
        children = [
            ("Vertices", [Array("d", [c for p in mesh["positions"] for c in p], compress)], []),
            ("PolygonVertexIndex", [Array("i", index, compress)], []),
        ]
        for k, uvs in enumerate(mesh["uv_sets"]):
            children.append(("LayerElementUV", [k], [
                ("Name", ["UV%d" % k], []),
                ("UV", [Array("d", [c for uv in uvs for c in uv], compress)], []),
            ]))
        children.append(("LayerElementMaterial", [0], [("Materials", [Array("i", mesh["face_materials"])], [])]))
        objects.append(("Geometry", [geometry, mesh["name"] + "\0\1Geometry", "Mesh"], children))
        objects.append(("Model", [model, mesh["name"] + "\0\1Model", "Mesh"], []))
        links += [(model, 0), (geometry, model)]
        textured = mesh.get("textured", ())
        for k in range(max([*mesh["face_materials"], *textured], default=-1) + 1):
            material = next(ids)
            objects.append(("Material", [material, "Mat%d\0\1Material" % k, ""], []))
            links.append((material, model))
            if k in textured:
                texture = next(ids)
                objects.append(("Texture", [texture, "Paint\0\1Texture", ""], []))
                property_links.append(("C", ["OP", texture, material, "DiffuseColor"], []))
        if mesh["weights"]:
            skin = next(ids)
            objects.append(("Deformer", [skin, "\0\1Deformer", "Skin"], []))
            links.append((skin, geometry))
            for bone, weights in mesh["weights"].items():
                cluster = next(ids)
                objects.append(("Deformer", [cluster, "\0\1SubDeformer", "Cluster"], [
                    ("Indexes", [Array("i", weights.keys())], []),
                    ("Weights", [Array("d", weights.values())], []),
                ]))
                links += [(cluster, skin), (bone_ids[bone], cluster)]
    for name in animations:
        objects.append(("AnimationStack", [next(ids), name + "\0\1AnimStack", ""], []))
    for name, content in textures:
        objects.append(("Video", [next(ids), name + "\0\1Video", "Clip"], [("Content", [content], [])]))
    return fbx_from_nodes([
        ("Objects", [], objects),
        ("Connections", [], [("C", ["OO", a, b], []) for a, b in links] + property_links),
    ], version)


# --- GLB ------------------------------------------------------------------------------------------------------


def glb_from(document, binary=b""):
    text = json.dumps(document).encode()
    text += b" " * (-len(text) % 4)
    binary += b"\0" * (-len(binary) % 4)
    chunks = struct.pack("<II", len(text), 0x4E4F534A) + text
    if binary:
        chunks += struct.pack("<II", len(binary), 0x004E4942) + binary
    return b"glTF" + struct.pack("<II", 2, 12 + len(chunks)) + chunks


def glb(meshes=(), bones=(), animations=(), textures=()):
    """Same arguments as fbx(). Faces are fan-triangulated, and every corner gets its own vertex."""
    binary, views, accessors = bytearray(), [], []

    def view(data):
        binary.extend(b"\0" * (-len(binary) % 4))
        views.append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(data)})
        binary.extend(data)
        return len(views) - 1

    def accessor(rows, code, component, kind):
        flat = [c for row in rows for c in row]
        accessors.append({"bufferView": view(struct.pack("<%d%s" % (len(flat), code), *flat)),
                          "componentType": component, "count": len(rows), "type": kind})
        return len(accessors) - 1

    bone_names = [name for name, _ in bones]
    nodes = [{"name": name, "children": [bone_names.index(n) for n, p in bones if p == name]} for name in bone_names]
    for node in nodes:
        if not node["children"]:
            del node["children"]
    document = {"asset": {"version": "2.0"}, "nodes": nodes, "meshes": []}
    materials = document["materials"] = []
    if bones:
        document["skins"] = [{"joints": list(range(len(bones)))}]
    for mesh in meshes:
        primitives = []
        for material in sorted(set(mesh["face_materials"])):
            corners, triangles, first = [], [], 0
            for face, face_material in zip(mesh["faces"], mesh["face_materials"]):
                if face_material == material:
                    base = len(corners)
                    corners += [(vertex, first + k) for k, vertex in enumerate(face)]
                    triangles += [i for k in range(1, len(face) - 1) for i in (base, base + k, base + k + 1)]
                first += len(face)
            attributes = {"POSITION": accessor([mesh["positions"][v] for v, _ in corners], "f", 5126, "VEC3")}
            if material not in mesh.get("without_uvs", ()):
                for k, uvs in enumerate(mesh["uv_sets"]):
                    attributes["TEXCOORD_%d" % k] = accessor([uvs[c] for _, c in corners], "f", 5126, "VEC2")
            if mesh["weights"]:
                rows = []
                for vertex, _ in corners:
                    row = [(bone_names.index(b), w[vertex]) for b, w in mesh["weights"].items() if vertex in w]
                    rows.append(row + [(0, 0.0)] * (8 - len(row)))
                for part in (0, 1):
                    piece = [row[part * 4:part * 4 + 4] for row in rows]
                    attributes["JOINTS_%d" % part] = accessor([[j for j, _ in r] for r in piece], "B", 5121, "VEC4")
                    attributes["WEIGHTS_%d" % part] = accessor([[w for _, w in r] for r in piece], "f", 5126, "VEC4")
            if material in mesh.get("textured", ()):
                document["textures"] = [{"source": 0}]
                materials.append({"pbrMetallicRoughness": {"baseColorTexture": {"index": 0}}})
            else:
                materials.append({})
            primitives.append({"attributes": attributes, "material": len(materials) - 1,
                               "indices": accessor([(i,) for i in triangles], "H", 5123, "SCALAR")})
        document["meshes"].append({"name": mesh["name"], "primitives": primitives})
        node = {"name": mesh["name"], "mesh": len(document["meshes"]) - 1}
        if mesh["weights"]:
            node["skin"] = 0
        nodes.append(node)
    if animations:
        document["animations"] = [{"name": name, "channels": [], "samplers": []} for name in animations]
    if textures:
        document["images"] = [{"name": n, "mimeType": "image/png", "bufferView": view(data)} for n, data in textures]
    document.update(bufferViews=views, accessors=accessors, buffers=[{"byteLength": len(binary)}])
    return glb_from(document, bytes(binary))


# --- Images ---------------------------------------------------------------------------------------------------


def png(width=64, height=64, depth=8, color=2):
    """color: 0 gray, 2 RGB, 3 palette, 4 gray + alpha, 6 RGBA. Only the header is meaningful."""
    header = struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, 0)
    crc = zlib.crc32(b"IHDR" + header)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + header + struct.pack(">I", crc)


def jpeg(width=64, height=64, components=3, tables_first=False):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0" + b"\0" * 9
    frame = struct.pack(">BHHB", 8, height, width, components) + b"\0" * (3 * components)
    if tables_first:
        app0 += b"\xff\xc4" + struct.pack(">H", 21) + b"\0" * 19  # a Huffman table, its marker is close to a frame's
    return b"\xff\xd8" + app0 + b"\xff\xc2" + struct.pack(">H", 2 + len(frame)) + frame


def tga(width=64, height=64, bits=24, kind=2):
    return struct.pack("<BBBHHBHHHHBB", 0, 0, kind, 0, 0, 0, 0, 0, width, height, bits, 0)


def bmp(width=64, height=64, bits=24):
    return b"BM" + b"\0" * 12 + struct.pack("<IiiHH", 40, width, -height, 1, bits) + b"\0" * 24
