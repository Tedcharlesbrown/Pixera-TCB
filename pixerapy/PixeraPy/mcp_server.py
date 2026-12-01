# PixeraPy MCP server (stdio).
#
#   pip install "PixeraPy[mcp]"
#   pixerapy-mcp --host 127.0.0.1 --port 1400
#
# Talks to Pixera over the JSON/TCP API access point (pxr1 framing) and, for the
# Control module export only, to Pixera Control's ws_avio socket.
#
# Environment variables (command line flags win):
#   PIXERA_HOST            default 127.0.0.1
#   PIXERA_PORT            JSON/TCP API access point, default 1400
#   PIXERA_CONTROL_PORT    Control web socket, default 1338
#   PIXERA_MCP_READ_ONLY   1 = refuse every call that could change the show
#   PIXERA_EXPORT_DIR      where Control exports go, default ./pixera_control_export
#   PIXERA_API_JSON        your Pixera install's pixera_api.json, for documentation text

import argparse
import itertools
import json
import os
import re
import socket
import struct
import threading
from importlib import resources
from typing import Any, Optional

from .control_export import DEFAULT_CONTROL_PORT, export_control_modules

DEFAULT_PORT = 1400

# Name prefixes treated as reads when PIXERA_MCP_READ_ONLY is on.
READ_PREFIXES = ("get", "is", "has")


try:  # an MCP ToolError reaches the model with its message; other exceptions are hidden as crashes
    from mcp.server.mcpserver.exceptions import ToolError as _ToolError  # mcp >= 2
except ImportError:
    try:
        from mcp.server.fastmcp.exceptions import ToolError as _ToolError  # mcp 1.x
    except ImportError:
        _ToolError = Exception


class PixeraError(_ToolError):
    pass


# ---------------------------------------------------------------------------- #
#                                  API catalog                                 #
# ---------------------------------------------------------------------------- #
class Catalog:
    """Offline index of the Pixera API.

    By default this reads the bundled pixera_api_index.json, which holds names and
    types only. Pass api_json (or set PIXERA_API_JSON) to the pixera_api.json from
    your own Pixera install to add Pixera's documentation text to search and describe.
    """

    def __init__(self, data=None, api_json=None):
        api_json = api_json or os.environ.get("PIXERA_API_JSON")
        if data is None and api_json:
            with open(api_json, encoding="utf-8-sig") as f:
                data = json.load(f)
        if data is None:
            text = resources.files("PixeraPy").joinpath("pixera_api_index.json").read_text(encoding="utf-8-sig")
            data = json.loads(text)
        self.has_documentation = False
        self.entries = {}

        def walk(namespace, path):
            for f in namespace.get("functions", []):
                self._add(f"{path}.{f['name']}", f, path, None)
            for c in namespace.get("classes", []):
                for m in c.get("methods", []):
                    self._add(f"{path}.{c['name']}.{m['name']}", m, path, c["name"])
            for sub in namespace.get("namespaces", []):
                walk(sub, f"{path}.{sub['name']}")

        for namespace in data["namespaces"]:
            walk(namespace, f"Pixera.{namespace['name']}")

    def _add(self, full_name, entry, namespace, class_name):
        if entry.get("documentation"):
            self.has_documentation = True
        params = [{"name": p["name"], "type": p["type"]} for p in entry.get("params", [])]
        if class_name:
            params.insert(0, {"name": "handle", "type": "handle"})
        self.entries[full_name] = {
            "method": full_name,
            "namespace": namespace,
            "class": class_name,
            "params": params,
            "returns": [r["type"] for r in entry.get("returnValues", [])],
            "returnsHandlesOf": entry.get("deliver"),
            "documentation": re.sub(r"\s*<br>\s*", "\n", (entry.get("documentation") or "")).replace("\r\n", "\n").strip(),
        }

    def signature(self, full_name):
        e = self.entries[full_name]
        args = ", ".join(f"{p['type']} {p['name']}" for p in e["params"])
        returns = ", ".join(e["returns"]) or "null"
        return f"{full_name}({args}) -> {returns}"

    def search(self, query="", namespace=None, limit=25):
        terms = [t.lower() for t in query.split()]
        hits = []
        for name, e in self.entries.items():
            if namespace:
                prefix = "pixera." + namespace.lower().removeprefix("pixera.").strip(".") + "."
                if not name.lower().startswith(prefix):
                    continue
            haystack = (name + " " + e["documentation"]).lower()
            if all(t in haystack for t in terms):
                hits.append(name)
        return hits[:limit], len(hits)

    def resolve(self, method):
        if method in self.entries:
            return method
        if "Pixera." + method in self.entries:
            return "Pixera." + method
        return None


# ---------------------------------------------------------------------------- #
#                               JSON/TCP client                                #
# ---------------------------------------------------------------------------- #
class PixeraClient:
    """JSON-RPC over Pixera's JSON/TCP access point ('pxr1' + 4-byte little-endian size)."""

    def __init__(self, host="127.0.0.1", port=DEFAULT_PORT, timeout=10):
        self.host, self.port, self.timeout = host, port, timeout
        self._sock = None
        self._lock = threading.Lock()
        self._ids = itertools.count(1)

    def close(self):
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def _connect(self):
        self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)

    def _recv_exact(self, n):
        data = b""
        while len(data) < n:
            chunk = self._sock.recv(n - len(data))
            if not chunk:
                raise ConnectionError("Pixera closed the connection")
            data += chunk
        return data

    def _read_reply(self):
        head = self._recv_exact(4)
        if head == b"pxr1":
            size = struct.unpack("<I", self._recv_exact(4))[0]
            return json.loads(self._recv_exact(size).decode("utf-8"))
        # No header: read until the buffer parses as one JSON object.
        data = head
        while True:
            try:
                return json.loads(data.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                data += self._sock.recv(4096)

    def call(self, method, params=None):
        payload = {"jsonrpc": "2.0", "id": next(self._ids), "method": method}
        if params:
            payload["params"] = {k: v for k, v in params.items() if v is not None}
        body = json.dumps(payload).encode("utf-8")
        frame = b"pxr1" + struct.pack("<I", len(body)) + body
        with self._lock:
            for attempt in (1, 2):
                try:
                    if self._sock is None:
                        self._connect()
                    self._sock.sendall(frame)
                    reply = self._read_reply()
                    break
                except (OSError, ConnectionError) as e:
                    self.close()
                    if attempt == 2:
                        raise PixeraError(f"Cannot reach Pixera JSON/TCP at {self.host}:{self.port} ({e}). "
                                          "Check that a JSON/TCP API access point is enabled on that port.") from e
        if "error" in reply and reply["error"] is not None:
            err = reply["error"]
            message = err.get("message", err) if isinstance(err, dict) else err
            raise PixeraError(f"{method}: {message}")
        return reply.get("result")


# ---------------------------------------------------------------------------- #
#                                  MCP server                                  #
# ---------------------------------------------------------------------------- #
def _server_class():
    try:  # mcp >= 2
        from mcp.server.mcpserver import MCPServer
        return MCPServer
    except ImportError:  # mcp 1.x
        from mcp.server.fastmcp import FastMCP
        return FastMCP


def _annotations(read_only, destructive=False, idempotent=False):
    from mcp.types import ToolAnnotations
    fields = ToolAnnotations.model_fields
    if "read_only_hint" in fields:
        return ToolAnnotations(read_only_hint=read_only, destructive_hint=destructive,
                               idempotent_hint=idempotent, open_world_hint=False)
    return ToolAnnotations(readOnlyHint=read_only, destructiveHint=destructive,
                           idempotentHint=idempotent, openWorldHint=False)


TRANSPORT_MODES = {1: "play", 2: "pause", 3: "stop"}
CUE_OPERATIONS = {1: "play", 2: "pause", 3: "stop", 4: "jump"}

INSTRUCTIONS = """Controls an AV Stumpfl Pixera media server through PixeraPy.
Start with pixera_status. Use the curated tools for timelines, layers, cues, transport, screens and resources;
use pixera_api_search / pixera_api_describe to find anything else and pixera_call to run it.
Handles are numbers returned by Pixera; class methods take them as the 'handle' parameter.
Timeline times in Pixera are frames; the curated tools convert to seconds where noted.
This may be a live show machine: confirm with the operator before changing playback or output."""


def create_server(client: PixeraClient, catalog: Catalog = None, read_only: bool = False,
                  control_host: str = None, control_port: int = DEFAULT_CONTROL_PORT,
                  export_dir: str = "pixera_control_export"):
    catalog = catalog or Catalog()
    control_host = control_host or client.host
    server = _server_class()(name="PixeraPy", instructions=INSTRUCTIONS)
    call = client.call

    def require_write(what):
        if read_only:
            raise PixeraError(f"Read-only mode (PIXERA_MCP_READ_ONLY) is on; {what} is not allowed.")

    def is_read(method):
        return method.rsplit(".", 1)[-1].startswith(READ_PREFIXES)

    def timeline_handle(timeline):
        """By name; a bare number that is not a name is taken as the zero-based library index."""
        timeline = str(timeline)
        handle = call("Pixera.Timelines.getTimelineFromName", {"name": timeline})
        if not handle and timeline.isdigit():
            handle = call("Pixera.Timelines.getTimelineAtIndex", {"index": int(timeline)})
        if not handle:
            raise PixeraError(f"No timeline '{timeline}'. Timelines: {call('Pixera.Timelines.getTimelineNames')}")
        return handle

    def layer_handle(t_handle, layer):
        handle = call("Pixera.Timelines.Timeline.getLayerFromName", {"handle": t_handle, "name": layer})
        if not handle:
            raise PixeraError(f"No layer '{layer}' on that timeline. Layers: {call('Pixera.Timelines.Timeline.getLayerNames', {'handle': t_handle})}")
        return handle

    def timeline_state(handle):
        mode = call("Pixera.Timelines.Timeline.getTransportMode", {"handle": handle})
        return {
            "handle": handle,
            "name": call("Pixera.Timelines.Timeline.getName", {"handle": handle}),
            "transport": TRANSPORT_MODES.get(mode, mode),
            "timecode": call("Pixera.Timelines.Timeline.getCurrentHMSF", {"handle": handle}),
            "fps": call("Pixera.Timelines.Timeline.getFps", {"handle": handle}),
        }

    # ------------------------------ status / API ------------------------------ #
    @server.tool(annotations=_annotations(True, idempotent=True))
    def pixera_status() -> dict:
        """Check the connection: Pixera's API revision vs the bundled one, timelines, read-only mode."""
        from .api_functions import API_REVISION
        live = call("Pixera.Utility.getApiRevision")
        result = {
            "connected": f"{client.host}:{client.port}",
            "liveApiRevision": live,
            "bundledApiRevision": API_REVISION,
            "readOnly": read_only,
            "timelines": call("Pixera.Timelines.getTimelineNames"),
        }
        if live != API_REVISION:
            result["note"] = ("Revisions differ: calls added after the live revision will fail; "
                              "use pixera_api_search and check with Pixera.Utility.getHasFunction.")
        return result

    @server.tool(annotations=_annotations(True, idempotent=True))
    def pixera_api_search(query: str = "", namespace: Optional[str] = None, limit: int = 25) -> dict:
        """Search the Pixera API (offline) by words in the method name (and documentation, if a pixera_api.json was given).
        namespace narrows it, e.g. "Timelines.Layer", "Screens", "LiveSystems". Returns signatures."""
        names, total = catalog.search(query, namespace, max(1, min(limit, 200)))
        return {"total": total, "shown": len(names), "results": [catalog.signature(n) for n in names]}

    @server.tool(annotations=_annotations(True, idempotent=True))
    def pixera_api_describe(method: str) -> dict:
        """Full description of one API method, e.g. "Pixera.Timelines.Timeline.applyCueWithName"."""
        name = catalog.resolve(method)
        if not name:
            raise PixeraError(f"Unknown method {method}; try pixera_api_search.")
        return {"signature": catalog.signature(name), **catalog.entries[name]}

    @server.tool(annotations=_annotations(False, destructive=True))
    def pixera_call(method: str, params: Optional[dict] = None) -> Any:
        """Call any Pixera API method (all 981 in revision 513) or a Control module function.
        params is a dict of parameter names to values; class methods need "handle".
        Example: method="Pixera.Timelines.Timeline.getName", params={"handle": 123}."""
        params = params or {}
        name = catalog.resolve(method)
        if name:
            known = {p["name"] for p in catalog.entries[name]["params"]}
            unknown = set(params) - known
            if unknown:
                raise PixeraError(f"Unknown parameter(s) {sorted(unknown)} for {catalog.signature(name)}")
            if not is_read(name):
                require_write(name)
            return call(name, params)
        if method.startswith("Pixera."):
            raise PixeraError(f"{method} is not in the revision {catalog_revision()} API; try pixera_api_search.")
        require_write(f"Control module call {method}")
        return call(method, params)

    def catalog_revision():
        from .api_functions import API_REVISION
        return API_REVISION

    # -------------------------------- timelines ------------------------------- #
    @server.tool(annotations=_annotations(True, idempotent=True))
    def pixera_timelines() -> dict:
        """All timelines with transport state, current timecode and fps."""
        return {"timelines": [timeline_state(h) for h in call("Pixera.Timelines.getTimelines") or []]}

    @server.tool(annotations=_annotations(True, idempotent=True))
    def pixera_timeline(timeline: str, include_clips: bool = False) -> dict:
        """One timeline in detail: layers (opacity, volume, mute, assigned resource) and cues
        (name, number, time in seconds, operation). include_clips adds each layer's clips."""
        handle = timeline_handle(timeline)
        state = timeline_state(handle)
        fps = state["fps"] or 1
        layers = []
        for lh in call("Pixera.Timelines.Timeline.getLayers", {"handle": handle}) or []:
            layer = {
                "handle": lh,
                "name": call("Pixera.Timelines.Layer.getName", {"handle": lh}),
                "opacity": call("Pixera.Timelines.Layer.getOpacity", {"handle": lh}),
                "volume": call("Pixera.Timelines.Layer.getVolume", {"handle": lh}),
                "muted": call("Pixera.Timelines.Layer.getIsLayerMuted", {"handle": lh}),
            }
            resource = call("Pixera.Timelines.Layer.getAssignedResource", {"handle": lh})
            layer["assignedResource"] = call("Pixera.Resources.Resource.getName", {"handle": resource}) if resource else None
            if include_clips:
                layer["clips"] = [{
                    "handle": ch,
                    "label": call("Pixera.Timelines.Clip.getLabel", {"handle": ch}),
                    "startSeconds": (call("Pixera.Timelines.Clip.getTime", {"handle": ch}) or 0) / fps,
                    "durationSeconds": (call("Pixera.Timelines.Clip.getDuration", {"handle": ch}) or 0) / fps,
                    "resource": call("Pixera.Timelines.Clip.getAssignedResourceName", {"handle": ch}),
                } for ch in call("Pixera.Timelines.Layer.getClips", {"handle": lh}) or []]
            layers.append(layer)
        cues = []
        for ch in call("Pixera.Timelines.Timeline.getCues", {"handle": handle}) or []:
            operation = call("Pixera.Timelines.Cue.getOperation", {"handle": ch})
            cues.append({
                "handle": ch,
                "name": call("Pixera.Timelines.Cue.getName", {"handle": ch}),
                "number": call("Pixera.Timelines.Cue.getNumberComponents", {"handle": ch}),
                "seconds": (call("Pixera.Timelines.Cue.getTime", {"handle": ch}) or 0) / fps,
                "operation": CUE_OPERATIONS.get(operation, operation),
            })
        return {**state, "layers": layers, "cues": cues}

    @server.tool(annotations=_annotations(False))
    def pixera_transport(timeline: str, action: str, seconds: Optional[float] = None) -> dict:
        """Transport on a timeline. action: play, pause, stop, toggle, next_cue, previous_cue,
        or goto (jump to `seconds`). Returns the new state."""
        require_write("transport")
        handle = timeline_handle(timeline)
        simple = {"play": "play", "pause": "pause", "stop": "stop", "toggle": "toggleTransport",
                  "next_cue": "moveToNextCue", "previous_cue": "moveToPreviousCue"}
        if action in simple:
            call(f"Pixera.Timelines.Timeline.{simple[action]}", {"handle": handle})
        elif action == "goto":
            if seconds is None:
                raise PixeraError("goto needs seconds")
            fps = call("Pixera.Timelines.Timeline.getFps", {"handle": handle})
            call("Pixera.Timelines.Timeline.setCurrentTime", {"handle": handle, "time": int(round(seconds * fps))})
        else:
            raise PixeraError(f"Unknown action {action}")
        return timeline_state(handle)

    @server.tool(annotations=_annotations(False))
    def pixera_apply_cue(timeline: str, cue: str, blend_seconds: Optional[float] = None) -> dict:
        """Jump to and run a cue by name, or by number string such as "3" or "1.2.3".
        blend_seconds optionally blends into it."""
        require_write("applying a cue")
        handle = timeline_handle(timeline)
        if re.fullmatch(r"\d+(\.\d+){0,2}", cue.strip()):
            call("Pixera.Timelines.Timeline.applyCueWithNumberString",
                 {"handle": handle, "numberStr": cue.strip(), "blendDuration": blend_seconds})
        else:
            if not call("Pixera.Timelines.Timeline.getCueFromName", {"handle": handle, "name": cue}):
                raise PixeraError(f"No cue named '{cue}'. Cues: {call('Pixera.Timelines.Timeline.getCueNames', {'handle': handle})}")
            call("Pixera.Timelines.Timeline.applyCueWithName", {"handle": handle, "name": cue, "blendDuration": blend_seconds})
        return timeline_state(handle)

    @server.tool(annotations=_annotations(False))
    def pixera_layer(timeline: str, layer: str, opacity: Optional[float] = None, volume: Optional[float] = None,
                     muted: Optional[bool] = None, fade_ms: Optional[int] = None) -> dict:
        """Set a layer's opacity (0-1), volume and/or mute, with an optional fade in ms.
        With nothing to set it just reads the layer."""
        handle = timeline_handle(timeline)
        lh = layer_handle(handle, layer)
        if opacity is not None or volume is not None or muted is not None:
            require_write("changing a layer")
        if opacity is not None:
            call("Pixera.Timelines.Layer.setOpacity", {"handle": lh, "value": opacity, "fadeTimeMs": fade_ms})
        if volume is not None:
            call("Pixera.Timelines.Layer.setVolume", {"handle": lh, "value": volume, "fadeTimeMs": fade_ms})
        if muted is not None:
            call("Pixera.Timelines.Layer.muteLayer" if muted else "Pixera.Timelines.Layer.unMuteLayer", {"handle": lh})
        return {
            "name": call("Pixera.Timelines.Layer.getName", {"handle": lh}),
            "opacity": call("Pixera.Timelines.Layer.getOpacity", {"handle": lh}),
            "volume": call("Pixera.Timelines.Layer.getVolume", {"handle": lh}),
            "muted": call("Pixera.Timelines.Layer.getIsLayerMuted", {"handle": lh}),
        }

    # ------------------------------ screens / resources ----------------------- #
    @server.tool(annotations=_annotations(True, idempotent=True))
    def pixera_screens() -> dict:
        """All screens: name, position (m), rotation (deg), scale, size (m), content resolution,
        visibility and blackout."""
        screens = []
        for h in call("Pixera.Screens.getScreens") or []:
            screens.append({
                "handle": h,
                "name": call("Pixera.Screens.Screen.getName", {"handle": h}),
                "position": call("Pixera.Screens.Screen.getPosition", {"handle": h}),
                "rotation": call("Pixera.Screens.Screen.getRotation", {"handle": h}),
                "scale": call("Pixera.Screens.Screen.getScale", {"handle": h}),
                "size": call("Pixera.Screens.Screen.getSize", {"handle": h}),
                "contentResolution": call("Pixera.Screens.Screen.getContentResolution", {"handle": h}),
                "visible": call("Pixera.Screens.Screen.getIsVisible", {"handle": h}),
                "blackout": call("Pixera.Screens.Screen.getBlackout", {"handle": h}),
            })
        return {"screens": screens}

    @server.tool(annotations=_annotations(True, idempotent=True))
    def pixera_resources(folder: Optional[str] = None, depth: int = 2) -> dict:
        """Resource tree. folder is a name path from the root as seen in Pixera, e.g. "Media/Show";
        omit it for the top level. depth limits how far into subfolders it goes (max 5)."""
        depth = max(0, min(depth, 5))

        def resource(h):
            return {
                "handle": h,
                "name": call("Pixera.Resources.Resource.getName", {"handle": h}),
                "type": call("Pixera.Resources.Resource.getType", {"handle": h}),
                "durationSeconds": call("Pixera.Resources.Resource.getDuration", {"handle": h}),
                "resolution": call("Pixera.Resources.Resource.getResolution", {"handle": h}),
            }

        def folder_node(h, level):
            node = {"handle": h, "name": call("Pixera.Resources.ResourceFolder.getName", {"handle": h})}
            if level < depth:
                node["resources"] = [resource(r) for r in call("Pixera.Resources.ResourceFolder.getResources", {"handle": h}) or []]
                node["folders"] = [folder_node(f, level + 1) for f in call("Pixera.Resources.ResourceFolder.getResourceFolders", {"handle": h}) or []]
            else:
                node["truncated"] = True
            return node

        if folder:
            h = call("Pixera.Resources.getResourceFolderWithNamePath", {"namePath": folder})
            if not h:
                raise PixeraError(f"No resource folder '{folder}'")
            return folder_node(h, 0)
        return {"folders": [folder_node(f, 0) for f in call("Pixera.Resources.getResourceFolders") or []]}

    # ---------------------------------- Control ------------------------------- #
    @server.tool(annotations=_annotations(False))  # writes local files; reads only from Pixera
    def pixera_export_control_modules(output_dir: Optional[str] = None, modules: Optional[list[str]] = None,
                                      include_system_modules: bool = False) -> dict:
        """Download every Control module function as .lua files into a new timestamped folder
        (read-only towards Pixera; nothing is pushed back). modules limits it to named modules."""
        return export_control_modules(control_host, control_port, output_dir or export_dir,
                                      modules=modules, include_system_modules=include_system_modules)

    return server


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pixerapy-mcp", description="PixeraPy MCP server (stdio)")
    parser.add_argument("--host", default=os.environ.get("PIXERA_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PIXERA_PORT", DEFAULT_PORT)))
    parser.add_argument("--control-port", type=int, default=int(os.environ.get("PIXERA_CONTROL_PORT", DEFAULT_CONTROL_PORT)))
    parser.add_argument("--read-only", action="store_true", default=os.environ.get("PIXERA_MCP_READ_ONLY", "") not in ("", "0", "false"))
    parser.add_argument("--export-dir", default=os.environ.get("PIXERA_EXPORT_DIR", "pixera_control_export"))
    parser.add_argument("--api-json", default=os.environ.get("PIXERA_API_JSON"),
                        help="pixera_api.json from your Pixera install, to include Pixera's documentation text")
    args = parser.parse_args(argv)

    client = PixeraClient(args.host, args.port)
    server = create_server(client, catalog=Catalog(api_json=args.api_json), read_only=args.read_only, control_port=args.control_port, export_dir=args.export_dir)
    server.run("stdio")


if __name__ == "__main__":
    main()
