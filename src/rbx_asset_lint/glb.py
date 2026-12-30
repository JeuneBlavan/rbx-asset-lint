"""Reads binary glTF 2.0 files (.glb)."""

from __future__ import annotations

import json
import struct
from typing import Any, Dict, List, Optional

from .images import read_image
from .model import Mesh, ReadError, Scene

_COMPONENTS = {5120: "b", 5121: "B", 5122: "h", 5123: "H", 5125: "I", 5126: "f"}
_WIDTHS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}
_NORMALIZED = {"b": 127.0, "B": 255.0, "h": 32767.0, "H": 65535.0}
_COMPRESSED = {"KHR_draco_mesh_compression", "EXT_meshopt_compression", "KHR_meshopt_compression"}
_TRIANGLES, _STRIP, _FAN = 4, 5, 6


class _File:
    def __init__(self, data: bytes):
        if data[:4] != b"glTF":
            raise ReadError("not a GLB file")
        if struct.unpack_from("<I", data, 4)[0] != 2:
            raise ReadError("only glTF 2.0 is supported")
        chunks: Dict[int, bytes] = {}
        offset = 12
        while offset + 8 <= len(data):
            size, kind = struct.unpack_from("<II", data, offset)
            chunks.setdefault(kind, data[offset + 8:offset + 8 + size])
            offset += 8 + size
        self.json: Dict[str, Any] = json.loads(chunks[0x4E4F534A].decode("utf-8"))
        self.binary: bytes = chunks.get(0x004E4942, b"")
        blocked = _COMPRESSED.intersection(self.json.get("extensionsRequired", []))
        if blocked:
            raise ReadError("%s is not supported; export without mesh compression" % ", ".join(sorted(blocked)))

    def entries(self, key: str) -> List[Dict[str, Any]]:
        return self.json.get(key, [])

    def view(self, index: int) -> bytes:
        view = self.entries("bufferViews")[index]
        if view["buffer"] != 0 or "uri" in self.entries("buffers")[0]:
            raise ReadError("external buffers are not supported; export a self-contained .glb")
        start = view.get("byteOffset", 0)
        end = start + view["byteLength"]
        if not 0 <= start <= end <= len(self.binary):
            raise ReadError("buffer view %d points outside the file" % index)
        return self.binary[start:end]

    def accessor(self, index: int) -> list:
        accessor = self.entries("accessors")[index]
        if "sparse" in accessor or "bufferView" not in accessor:
            raise ReadError("sparse accessors are not supported")
        code = _COMPONENTS[accessor["componentType"]]
        layout = struct.Struct("<%d%s" % (_WIDTHS[accessor["type"]], code))
        data, count = self.view(accessor["bufferView"]), accessor["count"]
        start = accessor.get("byteOffset", 0)
        stride = self.entries("bufferViews")[accessor["bufferView"]].get("byteStride") or layout.size
        end = start + stride * (count - 1) + layout.size if count else start
        if min(start, count) < 0 or stride < layout.size or end > len(data):
            raise ReadError("accessor %d points outside the file" % index)
        rows = [layout.unpack_from(data, start + stride * k) for k in range(count)]
        if accessor.get("normalized") and code in _NORMALIZED:
            rows = [tuple(c / _NORMALIZED[code] for c in row) for row in rows]
        return rows


def _faces(corners: List[int], mode: int) -> list:
    if mode == _TRIANGLES:
        return list(zip(corners[::3], corners[1::3], corners[2::3]))
    if mode == _STRIP:
        return list(zip(corners, corners[1:], corners[2:]))
    if mode == _FAN:
        return [(corners[0], a, b) for a, b in zip(corners[1:], corners[2:])]
    return []  # points and lines


def _has_texture(material: Dict[str, Any]) -> bool:
    pbr = material.get("pbrMetallicRoughness", {})
    return ("baseColorTexture" in pbr or "metallicRoughnessTexture" in pbr
            or "normalTexture" in material or "occlusionTexture" in material or "emissiveTexture" in material)


def _mesh(file: _File, name: str, primitives: List[Dict[str, Any]], joints: Optional[List[str]]) -> Mesh:
    # Studio makes one MeshPart per primitive, and a primitive has one material. The faces stay together here,
    # because the cut between two primitives is not a hole in the model.
    mesh = Mesh(name, [], [], [], 1, [])
    materials = file.entries("materials")
    for primitive in primitives:
        attributes = primitive["attributes"]
        positions = file.accessor(attributes["POSITION"])
        if "indices" in primitive:
            corners = [row[0] for row in file.accessor(primitive["indices"])]
        else:
            corners = list(range(len(positions)))
        if corners and max(corners) >= len(positions):
            raise ReadError("mesh %r has a face that points to a missing vertex" % name)
        base = len(mesh.positions)
        mesh.positions += positions
        faces = _faces([base + corner for corner in corners], primitive.get("mode", _TRIANGLES))
        mesh.faces += faces
        mesh.parts.append(len(faces))
        material = primitive.get("material", -1)
        if 0 <= material < len(materials) and _has_texture(materials[material]):
            mesh.has_texture = True
            if "TEXCOORD_0" not in attributes:
                mesh.textured_part_without_uvs = True
        while "TEXCOORD_%d" % len(mesh.uv_sets) in attributes:
            mesh.uv_sets.append([])
        for k, uvs in enumerate(mesh.uv_sets):
            if "TEXCOORD_%d" % k in attributes:
                uvs += file.accessor(attributes["TEXCOORD_%d" % k])
        if joints:
            rows: List[Dict[str, float]] = [{} for _ in positions]
            part = 0
            while "JOINTS_%d" % part in attributes:
                indices = file.accessor(attributes["JOINTS_%d" % part])
                weights = file.accessor(attributes["WEIGHTS_%d" % part])
                for row, joint_row, weight_row in zip(rows, indices, weights):
                    for joint, weight in zip(joint_row, weight_row):
                        if weight:
                            row[joints[joint]] = row.get(joints[joint], 0.0) + weight
                part += 1
            mesh.influences += [row for row in rows if row]
    return mesh


def read_glb(data: bytes) -> Scene:
    file = _File(data)
    nodes = file.entries("nodes")
    names = [node.get("name") or "node %d" % k for k, node in enumerate(nodes)]
    parent = {child: k for k, node in enumerate(nodes) for child in node.get("children", [])}
    joints = [skin["joints"] for skin in file.entries("skins")]
    bones = {joint for skin in joints for joint in skin}

    scene = Scene()
    scene.bones = {names[j]: names[parent[j]] if parent.get(j) in bones else None for j in sorted(bones)}
    scene.animations = [a.get("name") or "animation %d" % k for k, a in enumerate(file.entries("animations"))]
    for k, node in enumerate(nodes):
        if "mesh" in node:
            skin = [names[j] for j in joints[node["skin"]]] if "skin" in node else None
            scene.meshes.append(_mesh(file, names[k], file.entries("meshes")[node["mesh"]]["primitives"], skin))
    for k, entry in enumerate(file.entries("images")):
        if "bufferView" in entry:
            image = read_image(file.view(entry["bufferView"]), entry.get("name") or "image %d" % k)
            if image:
                scene.images.append(image)
    return scene
