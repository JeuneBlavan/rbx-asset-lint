# Changelog

This project follows [Semantic Versioning](https://semver.org/).

## Unreleased

- RBX501 reports an error if an `_InnerCage` or `_OuterCage` has no matching primary mesh in the file.
  For example, `Shirt_OuterCage` needs a mesh named `Shirt`. The rule does not require both cages.

## 0.4.0

- RBX403 (normal map with fewer than 3 channels) is a new warning: a normal map is an RGB image, so a single
  grayscale channel cannot hold one. With `--strict`, it makes the check fail; set `"RBX403": "off"` to ignore it.
  Contributed by Vivekbhamboo7 (#17).

## 0.3.0

- RBX401 (texture over 4096 x 4096) is a warning: Roblox imports images up to 8k, and renders them at 4096 x 4096 at
  most. If your CI relies on this limit, set `"RBX401": "error"` in the configuration.

## 0.2.0

Three rules now match what the Studio Importer does:

- RBX101 (too many triangles) is a warning: Studio imports the mesh and reduces it when rendering. If your CI relies on
  this limit, set `"RBX101": "error"` in the configuration.
- RBX301 (several animations) is a warning: the Importer lists every animation of the file.
- In a GLB, RBX101 counts triangles per primitive and RBX103 no longer applies, because Studio makes one MeshPart per
  primitive.

## 0.1.0

First version:

- readers for binary FBX, GLB, PNG, JPEG, TGA and BMP;
- 13 rules based on the Roblox model and texture specifications;
- text, JSON, GitHub annotation and SARIF reports;
- a GitHub Action and a pre-commit hook.
