"""Reads binary FBX files (7.x), as written by Blender and Maya."""

from __future__ import annotations

import struct
import zlib
from collections import defaultdict
from typing import Any, Dict, List

from .images import read_image
from .model import Mesh, ReadError, Scene

_MAGIC = b"Kaydara FBX Binary  \x00"
_MAX_DEPTH = 32
_MAX_ARRAY_BYTES = 1 << 29
_SCALARS = {"Y": "<h", "C": "<?", "I": "<i", "F": "<f", "D": "<d", "L": "<q"}
_ARRAYS = {"f": "f", "d": "d", "l": "q", "i": "i", "b": "?"}


class _Array:
    """An array property, decoded on demand: animation curves are large and no rule needs them."""

    def __init__(self, code: str, count: int, compressed: int, data: bytes):
        self.code, self.count, self.compressed, self.data = _ARRAYS[code], count, compressed, data

    def values(self) -> tuple:
        layout = struct.Struct("<%d%s" % (self.count, self.code))
        if layout.size > _MAX_ARRAY_BYTES:
            raise ReadError("array too large (%d bytes)" % layout.size)
        data = self.data
        if self.compressed:
            # One byte more than declared is enough to notice a stream that expands past its declared size.
            data = zlib.decompressobj().decompress(data, layout.size + 1)
        if len(data) != layout.size:
            raise ReadError("an array does not have its declared size")
        return layout.unpack(data)


class _Node:
    __slots__ = ("name", "properties", "children")

    def __init__(self, name: str, properties: List[Any], children: List[_Node]):
        self.name, self.properties, self.children = name, properties, children

    def all(self, name: str) -> List[_Node]:
        return [child for child in self.children if child.name == name]

    def value(self, name: str) -> Any:
        """The first property of the child of that name; an empty tuple when there is none."""
        for child in self.children:
            if child.name == name and child.properties:
                found = child.properties[0]
                return found.values() if isinstance(found, _Array) else found
        return ()


def _parse(data: bytes) -> List[_Node]:
    if not data.startswith(_MAGIC):
        if data.lstrip()[:5] == b"; FBX":
            raise ReadError("ASCII FBX is not supported; export the file as binary FBX")
        raise ReadError("not an FBX file")
    head = struct.Struct("<QQQ" if struct.unpack_from("<I", data, 23)[0] >= 7500 else "<III")

    def properties(offset: int, count: int) -> tuple:
        found: List[Any] = []
        for _ in range(count):
            code = chr(data[offset])
            offset += 1
            if code in _SCALARS:
                found.append(struct.unpack_from(_SCALARS[code], data, offset)[0])
                offset += struct.calcsize(_SCALARS[code])
            elif code in "SR":
                size = struct.unpack_from("<I", data, offset)[0]
                offset += 4
                raw = data[offset:offset + size]
                found.append(raw.decode("utf-8", "replace") if code == "S" else raw)
                offset += size
            elif code in _ARRAYS:
                length, compressed, size = struct.unpack_from("<III", data, offset)
                offset += 12
                found.append(_Array(code, length, compressed, data[offset:offset + size]))
                offset += size
            else:
                raise ReadError("unknown property type %r" % code)
        return found, offset

    def nodes(offset: int, end: int, depth: int) -> List[_Node]:
        if depth > _MAX_DEPTH:
            raise ReadError("nodes are nested too deeply")
        found = []
        while offset + head.size < end:
            node_end, count, _ = head.unpack_from(data, offset)
            if node_end == 0:
                break
            name_start = offset + head.size + 1
            name_end = name_start + data[name_start - 1]
            if not name_end <= node_end <= end:
                raise ReadError("corrupt or truncated file")
            values, offset = properties(name_end, count)
            found.append(_Node(data[name_start:name_end].decode("ascii", "replace"), values,
                               nodes(offset, node_end, depth + 1)))
            offset = node_end
        return found

    return nodes(27, len(data), 0)


def _name(node: _Node) -> str:
    return node.properties[1].split("\0")[0]


def _pairs(flat: tuple) -> list:
    return list(zip(flat[::2], flat[1::2]))


def _mesh(name: str, geometry: _Node, influences: List[Dict[str, float]], textures: List[bool]) -> Mesh:
    flat = geometry.value("Vertices")
    positions = list(zip(flat[::3], flat[1::3], flat[2::3]))
    faces, face = [], []
    for index in geometry.value("PolygonVertexIndex"):
        face.append(index if index >= 0 else ~index)  # the last corner of a face is stored inverted
        if index < 0:
            faces.append(tuple(face))
            face = []
    if any(index >= len(positions) for corners in faces for index in corners):
        raise ReadError("mesh %r has a face that points to a missing vertex" % name)
    layers = geometry.all("LayerElementMaterial")
    used = {slot for layer in layers for slot in layer.value("Materials")}
    uv_sets = [_pairs(layer.value("UV")) for layer in geometry.all("LayerElementUV")]
    if not layers and len(textures) == 1 and faces:
        used.add(0)
    has_texture = any(textures[slot] for slot in used if 0 <= slot < len(textures))
    return Mesh(name, positions, faces, uv_sets, len(used), influences, has_texture=has_texture)


def read_fbx(data: bytes) -> Scene:
    top = {node.name: node for node in _parse(data)}
    empty = _Node("", [], [])
    objects = {node.properties[0]: node for node in top.get("Objects", empty).children if node.properties}
    children, parents = defaultdict(list), defaultdict(list)
    textured_materials = set()
    for link in top.get("Connections", empty).children:
        if link.properties[0] not in ("OO", "OP"):
            continue
        kind, child, parent = link.properties[:3]
        if child not in objects or parent not in objects:
            continue
        if kind == "OO":
            children[parent].append(child)
            parents[child].append(parent)
        if objects[child].name in ("Texture", "LayeredTexture") and objects[parent].name == "Material":
            textured_materials.add(parent)

    def is_a(key: int, kind: str, subtype: str) -> bool:
        node = objects[key]
        return node.name == kind and node.properties[-1] == subtype

    scene = Scene()
    for key, node in objects.items():
        if is_a(key, "Model", "LimbNode"):
            scene.bones[_name(node)] = next(
                (_name(objects[p]) for p in parents[key] if is_a(p, "Model", "LimbNode")), None)
        elif node.name == "AnimationStack":
            scene.animations.append(_name(node))
        elif node.name == "Video":
            content = node.value("Content")
            image = read_image(content, _name(node)) if content else None
            if image:
                scene.images.append(image)

    for key, node in objects.items():
        if not is_a(key, "Model", "Mesh"):
            continue
        # The geometry refers to material slots in connection order.
        textures = [c in textured_materials for c in children[key] if objects[c].name == "Material"]
        for geometry in children[key]:
            if is_a(geometry, "Geometry", "Mesh"):
                weights: Dict[int, Dict[str, float]] = defaultdict(dict)
                for skin in children[geometry]:
                    for cluster in children[skin] if is_a(skin, "Deformer", "Skin") else []:
                        bone = next((_name(objects[b]) for b in children[cluster] if objects[b].name == "Model"), None)
                        if bone is None:
                            continue
                        for vertex, weight in zip(objects[cluster].value("Indexes"), objects[cluster].value("Weights")):
                            if weight:
                                weights[vertex][bone] = weights[vertex].get(bone, 0.0) + weight
                scene.meshes.append(_mesh(_name(node), objects[geometry], list(weights.values()), textures))
    return scene
