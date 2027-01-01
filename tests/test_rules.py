import unittest

from rbx_asset_lint.model import Image, Mesh, Scene
from rbx_asset_lint.rules import RULES, Settings, check

from . import builders as b


def mesh(name="Crate", **changes):
    fields = {"name": name, "positions": b.CUBE_POSITIONS, "faces": b.CUBE_FACES,
              "uv_sets": [b.QUAD_UVS * 6], "materials": 1, "influences": []}
    fields.update(changes)
    return Mesh(**fields)


def found(scene, **settings):
    return [(f.rule, f.severity) for f in check(scene, Settings(**settings))]


class RuleTests(unittest.TestCase):
    def test_a_clean_cube_has_no_finding(self):
        self.assertEqual(found(Scene(meshes=[mesh()])), [])

    def test_triangle_limit_is_inclusive(self):
        self.assertEqual(found(Scene(meshes=[mesh()]), max_triangles=12), [])
        self.assertEqual(found(Scene(meshes=[mesh()]), max_triangles=11), [("RBX101", "warning")])

    def test_default_triangle_limit_is_the_documented_one(self):
        self.assertEqual(Settings().max_triangles, 20_000)

    def test_flags_ngons(self):
        ring = [(1, 0, 0), (1, 1, 0), (0, 2, 0), (-1, 1, 0), (-1, 0, 0)]
        positions = ring + [(x, y, 1) for x, y, _ in ring]
        sides = [(k, (k + 1) % 5, (k + 1) % 5 + 5, k + 5) for k in range(5)]
        prism = mesh(positions=positions, faces=[(4, 3, 2, 1, 0), (5, 6, 7, 8, 9)] + sides, uv_sets=[])
        self.assertEqual(found(Scene(meshes=[prism])), [("RBX102", "warning")])

    def test_flags_more_than_one_material(self):
        self.assertEqual(found(Scene(meshes=[mesh(materials=2)])), [("RBX103", "error")])

    def test_flags_more_than_one_uv_set(self):
        self.assertEqual(found(Scene(meshes=[mesh(uv_sets=[b.QUAD_UVS, b.QUAD_UVS])])), [("RBX104", "error")])

    def test_flags_uvs_outside_the_unit_square_but_tolerates_rounding(self):
        self.assertEqual(found(Scene(meshes=[mesh(uv_sets=[[(1.00001, -0.00001)]])])), [])
        self.assertEqual(found(Scene(meshes=[mesh(uv_sets=[[(1.5, 0.0)]])])), [("RBX105", "warning")])

    def test_flags_open_edges(self):
        self.assertEqual(found(Scene(meshes=[mesh(faces=b.CUBE_FACES[:-1])])), [("RBX106", "warning")])

    def test_vertices_split_at_the_same_place_do_not_open_an_edge(self):
        positions = [b.CUBE_POSITIONS[i] for face in b.CUBE_FACES for i in face]
        faces = [tuple(range(k, k + 4)) for k in range(0, 24, 4)]
        self.assertEqual(found(Scene(meshes=[mesh(positions=positions, faces=faces)])), [])

    def test_flags_a_flat_mesh_once(self):
        flat = mesh(positions=[(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], faces=[(0, 1, 2, 3)])
        self.assertEqual(found(Scene(meshes=[flat])), [("RBX107", "warning")])

    def test_flags_more_than_four_influences_and_ignores_zero_weights(self):
        four = {"B%d" % k: 0.25 for k in range(4)}
        bones = {"Root": None, **{"B%d" % k: "Root" for k in range(5)}}
        ok = Scene(meshes=[mesh(influences=[{**four, "B4": 0.0}])], bones=bones)
        bad = Scene(meshes=[mesh(influences=[{**four, "B4": 0.1}])], bones=bones)
        self.assertEqual(found(ok), [])
        self.assertEqual(found(bad), [("RBX201", "error")])

    def test_flags_weights_on_a_root_that_has_children(self):
        rigged = Scene(meshes=[mesh(influences=[{"Root": 1.0}])], bones={"Root": None, "Arm": "Root"})
        single = Scene(meshes=[mesh(influences=[{"Root": 1.0}])], bones={"Root": None})
        self.assertEqual(found(rigged), [("RBX202", "warning")])
        self.assertEqual(found(single), [])

    def test_flags_more_than_one_animation(self):
        self.assertEqual(found(Scene(animations=["Walk"])), [])
        self.assertEqual(found(Scene(animations=["Walk", "Run"])), [("RBX301", "warning")])

    def test_flags_textures_over_4096(self):
        self.assertEqual(found(Scene(images=[Image("T", 4096, 4096, 3, 8)])), [])
        self.assertEqual(found(Scene(images=[Image("T", 4097, 16, 3, 8)])), [("RBX401", "warning")])

    def test_flags_color_channels_in_a_single_channel_pbr_map(self):
        for name in ("rock_roughness", "Rock-Metalness", "rock_rgh"):
            with self.subTest(name):
                self.assertEqual(found(Scene(images=[Image(name, 64, 64, 3, 8)])), [("RBX402", "warning")])
                self.assertEqual(found(Scene(images=[Image(name, 64, 64, 1, 8)])), [])
        self.assertEqual(found(Scene(images=[Image("rock_color", 64, 64, 3, 8)])), [])

    def test_flags_a_single_channel_normal_map(self):
        for name in ("rock_normal", "Rock-NormalMap", "rock_normal_map", "rock_nrm"):
            with self.subTest(name):
                self.assertEqual(found(Scene(images=[Image(name, 64, 64, 1, 8)])), [("RBX403", "warning")])
                self.assertEqual(found(Scene(images=[Image(name, 64, 64, 3, 8)])), [])
        # Grayscale plus alpha still has no RGB channels to read a normal from; RGBA is fine.
        self.assertEqual(found(Scene(images=[Image("rock_normal", 64, 64, 2, 8)])), [("RBX403", "warning")])
        self.assertEqual(found(Scene(images=[Image("rock_normal", 64, 64, 4, 8)])), [])
        self.assertEqual(found(Scene(images=[Image("rock_color", 64, 64, 1, 8)])), [])
        self.assertEqual(found(Scene(images=[Image("abnormal", 64, 64, 1, 8)])), [])

    def test_cage_names_must_match_a_mesh_in_the_same_scene(self):
        for suffix in ("_InnerCage", "_OuterCage"):
            with self.subTest(suffix):
                cage = mesh("Blue_Shirt" + suffix)
                self.assertEqual(found(Scene(meshes=[cage, mesh("Blue_Shirt")])), [])
                scene = Scene(meshes=[mesh("Shirt"), cage])
                self.assertEqual(found(scene), [("RBX501", "error")])
                finding = check(scene, Settings())[0]
                self.assertEqual(finding.subject, cage.name)
                self.assertIn("Blue_Shirt", finding.message)

    def test_cage_pair_does_not_replace_a_primary_mesh(self):
        cages = [mesh("Coat_InnerCage"), mesh("Coat_OuterCage")]
        self.assertEqual(found(Scene(meshes=cages)), [("RBX501", "error")] * 2)
        self.assertEqual(found(Scene(meshes=[mesh("Coat"), *cages])), [])
        self.assertEqual(found(Scene(meshes=[mesh("Coat_OuterCage_backup"), mesh("BirdCage")])), [])

    def test_settings_can_silence_or_promote_a_rule(self):
        scene = Scene(meshes=[mesh(materials=2)])
        self.assertEqual(found(scene, severities={"RBX103": "off"}), [])
        self.assertEqual(found(scene, severities={"RBX103": "warning"}), [("RBX103", "warning")])

    def test_messages_name_the_object_and_the_measured_value(self):
        finding = check(Scene(meshes=[mesh("Tower")]), Settings(max_triangles=10))[0]
        self.assertEqual(finding.subject, "Tower")
        self.assertIn("12", finding.message)
        self.assertIn("10", finding.message)

    def test_every_rule_links_to_the_official_documentation(self):
        for rule in RULES.values():
            with self.subTest(rule.id):
                self.assertTrue(rule.url.startswith("https://create.roblox.com/docs/"))


if __name__ == "__main__":
    unittest.main()
