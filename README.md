# Pixera-TCB

Tools, control scripts and shaders for [PIXERA](https://pixera.one) media servers.

**Not an official PIXERA repository.** Not affiliated with or endorsed by AV Stumpfl. PIXERA is a trademark of AV Stumpfl GmbH. This repo holds only original work: none of AV Stumpfl's shaders, modules or documentation are included.

| Folder | What it is |
| --- | --- |
| [`pixerapy/`](pixerapy) | **PixeraPy**: a Python client for the PIXERA JSON/TCP API (`pip install PixeraPy`), with an MCP server so Claude or any MCP client can drive PIXERA |
| [`pixera-sync/`](pixera-sync) | **Pixera-Sync**: edit Control module Lua in your own editor, with two-way live sync |
| [`control/`](control) | Control scripts: MIDI Show Control (SysEx) parser, clock-to-text, table logger |
| [`shaders/`](shaders) | Custom GLSL effects |
| [`pdtf-maker/`](pdtf-maker) | [PDTF file generator](https://tedcharlesbrown.github.io/Pixera-TCB/pdtf-maker/pdtf_maker.html), runs in the browser |

## Official references
- [PIXERA API commands](https://help.pixera.one/en_US/api-commands)
- [API quick start guide](https://help.pixera.one/api/api-quick-start-guide)

Your PIXERA install also ships `pixera_api.json` and the full API docs. PixeraPy's generator reads that file (see [`pixerapy/`](pixerapy)) instead of keeping a copy here.

## License
MIT, see [LICENSE](LICENSE).
