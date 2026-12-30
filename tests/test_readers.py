import tempfile
import tracemalloc
import unittest
from pathlib import Path

from rbx_asset_lint.readers import ReadError, read
from rbx_asset_lint.rules import Settings, check

from . import builders as b


class ReaderCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def load(self, name, data):
        path = self.folder / name
        path.write_bytes(data)
        return read(path)

    def refuse(self, name, data):
        with self.assertRaises(ReadError) as caught:
            self.load(name, data)
        return str(caught.exception)


class SceneTests(ReaderCase):
    """FBX and GLB files describing the same scene must read the same way."""

    WRITERS = (("a.fbx", b.fbx), ("a.glb", b.glb))

    def each(self, **scene):
        for name, write in self.WRITERS:
            with self.subTest(name):
                yield self.load(name, write(**scene))

    def test_counts_triangles_of_a_quad_cube(self):
        for scene in self.each(meshes=[b.cube("Crate")]):
            self.assertEqual([(m.name, m.triangles) for m in scene.meshes], [("Crate", 12)])

    def test_reads_every_uv_set(self):
        two = [b.QUAD_UVS * 6, [(u + 2, v) for u, v in b.QUAD_UVS * 6]]
        for scene in self.each(meshes=[b.cube(uv_sets=two)]):
            self.assertEqual([max(u for u, _ in uvs) for uvs in scene.meshes[0].uv_sets], [1.0, 3.0])

    def test_counts_only_materials_used_by_faces(self):
        scene = self.load("a.fbx", b.fbx(meshes=[b.cube(face_materials=[0, 0, 0, 2, 2, 2])]))
        self.assertEqual(scene.meshes[0].materials, 2)

    def test_reads_skin_weights_and_bone_parents(self):
        weights = {"Root": {0: 0.25}, "Arm": {0: 0.75, 1: 1.0}}
        for scene in self.each(meshes=[b.cube(weights=weights)], bones=[("Root", None), ("Arm", "Root")]):
            self.assertEqual(scene.bones, {"Root": None, "Arm": "Root"})
            influences = {tuple(sorted(row.items())) for row in scene.meshes[0].influences}
            self.assertEqual(influences, {(("Arm", 0.75), ("Root", 0.25)), (("Arm", 1.0),)})

    def test_reads_more_than_four_influences_per_vertex(self):
        names = ["B%d" % k for k in range(6)]
        cube = b.cube(weights={name: {0: 0.125} for name in names})
        for scene in self.each(meshes=[cube], bones=[(name, None) for name in names]):
            self.assertEqual({len(row) for row in scene.meshes[0].influences}, {6})

    def test_lists_animations(self):
        for scene in self.each(animations=["Walk", "Run"]):
            self.assertEqual(scene.animations, ["Walk", "Run"])

    def test_reads_embedded_textures(self):
        for scene in self.each(textures=[("Skin", b.png(256, 128))]):
            self.assertEqual([(i.name, i.width, i.height) for i in scene.images], [("Skin", 256, 128)])

    def test_only_the_mesh_using_the_texture_needs_uvs(self):
        meshes = [b.cube("Bare", uv_sets=[]), b.cube("Painted", textured=[0], uv_sets=[]),
                  b.cube("Mapped", textured=[0])]
        for name, write in self.WRITERS:
            with self.subTest(name):
                scene = self.load(name, write(meshes=meshes, textures=[("Paint", b.png())]))
                self.assertEqual([(f.subject, f.rule) for f in check(scene, Settings())], [("Painted", "RBX108")])


class FbxTests(ReaderCase):
    def test_ignores_a_texture_on_an_unused_material_slot(self):
        meshes = [b.cube("Bare", uv_sets=[], textured=[1]),
                  b.cube("Painted", uv_sets=[], textured=[1], face_materials=[1] * 6)]
        scene = self.load("a.fbx", b.fbx(meshes=meshes))
        self.assertEqual([(f.subject, f.rule) for f in check(scene, Settings())], [("Painted", "RBX108")])

    def test_reads_64_bit_headers_and_compressed_arrays(self):
        scene = self.load("a.fbx", b.fbx(meshes=[b.cube()], version=7500, compress=True))
        self.assertEqual(scene.meshes[0].triangles, 12)

    def test_explains_that_ascii_fbx_is_not_supported(self):
        self.assertIn("ASCII", self.refuse("a.fbx", b"; FBX 7.4.0 project file\n"))

    def test_refuses_an_array_that_expands_past_its_declared_size_without_expanding_it(self):
        bomb = b.Array("d", [0.0] * 1_000_000, compress=True, declared=3)
        nodes = [("Objects", [], [("Geometry", [1, "G\0\1Geometry", "Mesh"], [("Vertices", [bomb], [])]),
                                  ("Model", [2, "M\0\1Model", "Mesh"], [])]),
                 ("Connections", [], [("C", ["OO", 1, 2], [])])]
        data = b.fbx_from_nodes(nodes)
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        self.assertIn("array", self.refuse("a.fbx", data))
        self.assertLess(tracemalloc.get_traced_memory()[1], 1_000_000)  # the array would take 8 MB

    def test_refuses_a_truncated_file(self):
        self.refuse("a.fbx", b.fbx(meshes=[b.cube()])[:600])

    def test_refuses_a_face_that_points_to_a_missing_vertex(self):
        self.assertIn("vertex", self.refuse("a.fbx", b.fbx(meshes=[b.cube(faces=[(0, 1, 99)])])))


class GlbTests(ReaderCase):
    def test_uvs_must_belong_to_the_textured_primitive(self):
        for slot, expected in [(0, []), (1, ["RBX108"])]:
            cube = b.cube(face_materials=[0, 0, 0, 1, 1, 1], textured=[slot], without_uvs=[1])
            scene = self.load("a.glb", b.glb(meshes=[cube], textures=[("Paint", b.png())]))
            self.assertEqual([f.rule for f in check(scene, Settings())], expected)

    def test_each_primitive_counts_as_its_own_mesh_part(self):
        scene = self.load("a.glb", b.glb(meshes=[b.cube(face_materials=[0, 0, 0, 0, 1, 1])]))
        self.assertEqual([(m.name, m.triangles, m.materials) for m in scene.meshes], [("Cube", 8, 1)])
        self.assertEqual(check(scene, Settings()), [])  # the cut between two primitives is not a hole

    def test_refuses_draco_compression_by_name(self):
        data = b.glb_from({"asset": {"version": "2.0"}, "extensionsRequired": ["KHR_draco_mesh_compression"]})
        self.assertIn("KHR_draco_mesh_compression", self.refuse("a.glb", data))

    def test_refuses_an_accessor_larger_than_the_file(self):
        document = {
            "asset": {"version": "2.0"}, "nodes": [{"mesh": 0}],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
            "accessors": [{"bufferView": 0, "componentType": 5126, "count": 10 ** 9, "type": "VEC3"}],
            "bufferViews": [{"buffer": 0, "byteLength": 12}], "buffers": [{"byteLength": 12}],
        }
        self.assertIn("accessor", self.refuse("a.glb", b.glb_from(document, b"\0" * 12)))

    def test_refuses_json_nested_too_deeply(self):
        text = b"[" * 200_000
        chunk = len(text).to_bytes(4, "little") + b"JSON" + text
        self.refuse("a.glb", b"glTF" + (2).to_bytes(4, "little") + (12 + len(chunk)).to_bytes(4, "little") + chunk)

    def test_refuses_garbage(self):
        self.refuse("a.glb", b"not a model")


class ImageTests(ReaderCase):
    def test_reads_size_and_channels_of_each_format(self):
        cases = {
            "a.png": (b.png(320, 200, 8, 6), (320, 200, 4, 8)),
            "gray.png": (b.png(16, 16, 16, 0), (16, 16, 1, 16)),
            "a.jpg": (b.jpeg(640, 480, 3), (640, 480, 3, 8)),
            "tables_first.jpg": (b.jpeg(640, 480, 1, tables_first=True), (640, 480, 1, 8)),
            "a.tga": (b.tga(128, 64, 32), (128, 64, 4, 8)),
            "a.bmp": (b.bmp(100, 50, 24), (100, 50, 3, 8)),
        }
        for name, (data, expected) in cases.items():
            with self.subTest(name):
                image = self.load(name, data).images[0]
                self.assertEqual((image.width, image.height, image.channels, image.depth), expected)

    def test_refuses_an_image_without_a_valid_header(self):
        for name in ("a.png", "a.jpg", "a.tga", "a.bmp"):
            with self.subTest(name):
                self.refuse(name, b"\0" * 40)


class LfsTests(ReaderCase):
    def test_tells_the_user_to_pull_a_git_lfs_pointer(self):
        pointer = b"version https://git-lfs.github.com/spec/v1\noid sha256:00\nsize 1\n"
        for name in ("a.fbx", "a.glb", "a.png"):
            with self.subTest(name):
                self.assertIn("git lfs pull", self.refuse(name, pointer))


if __name__ == "__main__":
    unittest.main()
