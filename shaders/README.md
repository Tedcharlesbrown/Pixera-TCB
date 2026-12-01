# Shaders

Custom GLSL effects for PIXERA. Copy a `.glsl` file into your project's effects folder.

| Shader | What it does |
| --- | --- |
| [`Radar.glsl`](Radar.glsl) | One-pixel horizontal or vertical scan line at a set position, with mix |
| [`HelloWorld.glsl`](HelloWorld.glsl) | Minimal pass-through effect to start from |

[`generate_effect_overview.py`](generate_effect_overview.py) builds an `_effect_overview.md` from a folder of shaders, with preview images of the same name and a `description.csv` in the folder above.
