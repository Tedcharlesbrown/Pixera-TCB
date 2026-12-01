# Pixera Python API
## PixeraPy

Made by Ted Charles Brown<br>

`pip install PixeraPy`

### Usage

#### API Access point PIXERA setup
JSON/TCP is used by PixeraPy and must also be set as an API access point in PIXERA.

#### Via PyPi (Recommended)
```
from PixeraPy import Pixera, API, PixeraError
ip = "127.0.0.1"  # Replace with your Pixera system's IP address
port = 1400  # Replace with your Pixera system's port if different

pixera = Pixera(ip, port)
api = API()
```


#### Manual Download
- [Download PixeraPy](PixeraPy) directly and place it in your working directory

#### Examples
```
from time import sleep
# ----------------------------- DEFAULT DEBUGGING ---------------------------- #
output = pixera.send()
print(output)
sleep(1)
# ----------------------------- VERBOSE DEBUGGING ---------------------------- #
output = pixera.send(api.outputDebug("Hello from Python!"), verbose=True)
print(output)
sleep(1)
# ---------------------------- CHANGING API METHOD --------------------------- #
output = pixera.send(api.getApiRevision(), protocol="TCP_DL", port=1401, verbose=True)
print(output)
sleep(1)
# ------------------------- ACCESSING CONTROL MODULES ------------------------ #
output = pixera.send(["NewModule.Test"])
print(output)
sleep(1)
# ---------------------------- MULTIPLE PARAMETERS --------------------------- #
pixera.send(api.setTransportModeOnTimeline("Timeline 1", 1))
sleep(1)
pixera.send(api.setTransportModeOnTimeline("Timeline 1", 0))
sleep(1)
# ----------------------------- HANDLING HANDLES ----------------------------- #
screens = pixera.return_array(pixera.send(api.getScreens()))
for screen in screens:
    output = pixera.send(api.Screen().getName(int(screen)), verbose=True)
    print(output)
    sleep(1)


# ------------------------------- MANUAL INPUT ------------------------------- #
output = pixera.send(["Pixera.Utility.outputDebug", ["message"], ["Hello from Python!"]], verbose=True)
print(output)
```

#### Connections, errors and events
```
from PixeraPy import Pixera, PixeraError

# One connection for many calls (otherwise every call opens and closes its own)
with Pixera(ip, port) as px:
    names = px.call("Pixera.Timelines.getTimelineNames")          # dict-style params, or
    rev = px.send(api.getApiRevision())                           # the API helpers as before

    if px.has_function("Pixera.LiveSystems.MultiUserMember.getState"):
        ...

    for event in px.poll_events(timeout=0.5):   # messages Pixera sent that were not replies
        print(event)

try:
    pixera.call("Pixera.Utility.doesNotExist")
except PixeraError as e:
    print(e.code, e.data)   # 125, {"_pixc": {"type": 125, "typeName": "Exception"}}
```
Pixera reports most failures not as a JSON-RPC error but as a result of `{"_pixc": {"typeName": "Exception"}}`. PixeraPy raises `PixeraError` for both. Functions documented as returning nothing may still return `1`.

Replies are read by their `pxr1` size header (JSON/TCP) or the `0xPX` delimiter (JSON/TCP(dl)), so long replies arrive whole. No third-party packages are needed.

#### Name clashes (revision 513)
A few names exist in more than one Pixera namespace. The first keeps its usual place and the others sit under their namespace:
```
api.Screen.getName(handle)                     # Pixera.Screens.Screen
api.Direct.Screen.setPosition(handle, x, y, z) # Pixera.Direct.Screen (also Direct.Perspective, Direct.Projector, Direct.Param)
api.PreviewCameras.getPreviewCameraAsJsonString()
```
Optional parameters Pixera added in newer revisions default to `None` and are left out of the request, so older calls such as `api.Layer.setOpacity(handle, 0.5)` keep working.

### MCP server
PixeraPy includes an MCP server so Claude (or any MCP client) can drive Pixera.

```
pip install "PixeraPy[mcp]"
pixerapy-mcp --host 127.0.0.1 --port 1400
```

Pixera needs a **JSON/TCP** API access point on `--port` (default 1400). The Control module export also uses Pixera Control's web socket on `--control-port` (default 1338, same as Pixera-Sync).

Claude Desktop (`claude_desktop_config.json`) or Claude Code (`.mcp.json`):
```json
{
  "mcpServers": {
    "pixera": {
      "command": "pixerapy-mcp",
      "args": ["--host", "127.0.0.1", "--port", "1400"],
      "env": { "PIXERA_MCP_READ_ONLY": "1" }
    }
  }
}
```
The package bundles only method, parameter and return names and types. For Pixera's descriptions in search and describe, pass the `pixera_api.json` from your own Pixera install with `--api-json` (or `PIXERA_API_JSON`).

Remove `PIXERA_MCP_READ_ONLY` to allow playback and layer changes. Read-only mode refuses transport, cues, layer changes, Control module calls and any API call whose name does not start with `get`, `is` or `has`.

| Tool | What it does |
| --- | --- |
| `pixera_status` | Connection check, live vs bundled API revision, timeline names |
| `pixera_api_search` / `pixera_api_describe` | Search the revision 513 API offline (names and types; add `--api-json` for Pixera's own descriptions) |
| `pixera_call` | Call any of the 981 API methods, or a Control module function |
| `pixera_timelines` / `pixera_timeline` | Timelines, layers, clips and cues |
| `pixera_transport` | Play, pause, stop, toggle, next/previous cue, go to a time |
| `pixera_apply_cue` | Run a cue by name or number (`3`, `1.2.3`), with optional blend |
| `pixera_layer` | Read or set a layer's opacity, volume and mute, with fade |
| `pixera_screens` | Screens with position, rotation, size, resolution, blackout |
| `pixera_resources` | Resource folder tree |
| `pixera_export_control_modules` | Download every Control module's Lua into a new timestamped folder. Read-only towards Pixera: nothing is pushed back and nothing is deleted |

Tests (against a mock Pixera, not a live system): `pip install -e ".[mcp]" pytest websockets && pytest tests`

#### Regenerating for a new Pixera revision
```
python tools/generate_api.py "<Pixera install>/pixera_api.json" --revision <N>
```
This rewrites `PixeraPy/api_functions.py` and `PixeraPy/pixera_api_index.json`. The JSON itself is AV Stumpfl's and is not kept in this repo.

#### Update Log
```
v0.513.0 - Pixera API revision 513 (981 calls), MCP server (pixerapy-mcp), Control module export
           New client: replies read by pxr1 header / 0xPX delimiter (long replies were cut off before),
           PixeraError on JSON-RPC errors and on Pixera's _pixc Exception results, keep_alive and
           `with` connections, call() with a params dict, has_function(), poll_events(), per-call
           protocol/port no longer changes the default, raw_output returns the reply as a dict,
           no dependencies (requests dropped). Thanks to Paul (MrZapp-LM) for finding and writing
           up the reply framing and _pixc exception behaviour on a live PIXERA 26.1.
v0.381.3 - Fixes error where default IP was not changing
v0.381.2 - Revised the parsing of incoming data, offers option for raw output
v0.381.1 - Pixera API revision 381 (Pixera 2.0.40)
v0.367.2 - Pixera API revision 367
```
