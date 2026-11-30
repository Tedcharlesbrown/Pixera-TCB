"""A small fake Pixera for tests: JSON/TCP (pxr1) API plus the Control ws_avio socket.

It is strict about signatures (unknown or missing parameters are errors, using the
bundled revision 513 API description), keeps a tiny show in memory, and records
every call. It is NOT a model of real Pixera behaviour beyond that.
"""

import itertools
import json
import socket
import struct
import threading

from PixeraPy.mcp_server import Catalog


class MockPixera:
    def __init__(self, api_revision=513):
        self.catalog = Catalog()
        self.api_revision = api_revision
        self.calls = []
        self._ids = itertools.count(1000)
        self.objects = {}
        self._build_show()
        self._server = None

    # ------------------------------------------------------------------ show
    def _new(self, kind, **fields):
        handle = next(self._ids)
        self.objects[handle] = {"kind": kind, **fields}
        return handle

    def _build_show(self):
        media = self._new("folder", name="Media", resources=[], folders=[])
        show = self._new("folder", name="Show", resources=[], folders=[])
        self.objects[media]["folders"].append(show)
        intro = self._new("resource", name="Intro.mov", type="Movie", duration=12.0, resolution=[3840.0, 2160.0])
        loop = self._new("resource", name="Loop.mov", type="Movie", duration=30.0, resolution=[1920.0, 1080.0])
        self.objects[show]["resources"] += [intro, loop]
        self.root_folders = [media]

        clip_a = self._new("clip", label="Intro", time=0.0, duration=360.0, resource=intro)
        wall_a = self._new("layer", name="Wall A", opacity=1.0, volume=1.0, muted=False, clips=[clip_a], resource=intro)
        wall_b = self._new("layer", name="Wall B", opacity=0.5, volume=0.0, muted=True, clips=[], resource=None)
        cues = [self._new("cue", name=n, number=num, time=t, operation=op)
                for n, num, t, op in [("Preshow", [1, 0, 0], 0.0, 2), ("Opening", [2, 0, 0], 300.0, 1), ("Bow", [3, 1, 0], 900.0, 2)]]
        self.show_tl = self._new("timeline", name="Show", fps=30.0, transport=3, frame=0, layers=[wall_a, wall_b], cues=cues)
        self.loop_tl = self._new("timeline", name="Loop", fps=25.0, transport=1, frame=50, layers=[], cues=[])
        self.timelines = [self.show_tl, self.loop_tl]
        self.screens = [self._new("screen", name="Main Wall", position={"x": 0.0, "y": 2.5, "z": -4.0},
                                  resolution=[3840, 2160], visible=True, blackout=False)]

    def _obj(self, params, kind):
        handle = params.get("handle")
        obj = self.objects.get(handle)
        if obj is None or obj["kind"] != kind:
            raise ValueError(f"invalid {kind} handle {handle}")
        return obj

    def _find(self, handles, name):
        return next((h for h in handles if self.objects[h]["name"] == name), 0)

    # --------------------------------------------------------------- dispatch
    def handle(self, method, params):
        self.calls.append((method, params))
        entry = self.catalog.entries.get(method)
        if entry is None:
            if method == "ShowControl.ping":
                return "pong"
            raise KeyError(f"Method not found: {method}")
        allowed = {p["name"]: p["type"] for p in entry["params"]}
        unknown = set(params) - set(allowed)
        missing = [n for n, t in allowed.items() if not t.startswith("optional<") and n not in params]
        if unknown or missing:
            raise ValueError(f"bad params for {method}: unknown={sorted(unknown)} missing={missing}")

        T = "Pixera.Timelines."
        p = params
        tl = lambda: self._obj(p, "timeline")
        ly = lambda: self._obj(p, "layer")
        cue = lambda: self._obj(p, "cue")
        clip = lambda: self._obj(p, "clip")
        scr = lambda: self._obj(p, "screen")
        res = lambda: self._obj(p, "resource")
        fol = lambda: self._obj(p, "folder")

        def apply_cue(obj, handle):
            obj["frame"] = int(self.objects[handle]["time"])
            obj["transport"] = {1: 1, 2: 2, 3: 3}.get(self.objects[handle]["operation"], obj["transport"])

        table = {
            "Pixera.Utility.getApiRevision": lambda: self.api_revision,
            T + "getTimelines": lambda: list(self.timelines),
            T + "getTimelineNames": lambda: [self.objects[h]["name"] for h in self.timelines],
            T + "getTimelineFromName": lambda: self._find(self.timelines, p["name"]),
            T + "getTimelineAtIndex": lambda: self.timelines[p["index"]] if 0 <= p["index"] < len(self.timelines) else 0,
            T + "Timeline.getName": lambda: tl()["name"],
            T + "Timeline.getTransportMode": lambda: tl()["transport"],
            T + "Timeline.getFps": lambda: tl()["fps"],
            T + "Timeline.getCurrentTime": lambda: tl()["frame"],
            T + "Timeline.getCurrentHMSF": lambda: self._hmsf(tl()),
            T + "Timeline.getLayers": lambda: list(tl()["layers"]),
            T + "Timeline.getLayerNames": lambda: [self.objects[h]["name"] for h in tl()["layers"]],
            T + "Timeline.getLayerFromName": lambda: self._find(tl()["layers"], p["name"]),
            T + "Timeline.getCues": lambda: list(tl()["cues"]),
            T + "Timeline.getCueNames": lambda: [self.objects[h]["name"] for h in tl()["cues"]],
            T + "Timeline.getCueFromName": lambda: self._find(tl()["cues"], p["name"]),
            T + "Timeline.play": lambda: tl().update(transport=1),
            T + "Timeline.pause": lambda: tl().update(transport=2),
            T + "Timeline.stop": lambda: tl().update(transport=3, frame=0),
            T + "Timeline.toggleTransport": lambda: tl().update(transport=2 if tl()["transport"] == 1 else 1),
            T + "Timeline.setCurrentTime": lambda: tl().update(frame=p["time"]),
            T + "Timeline.applyCueWithName": lambda: apply_cue(tl(), self._find(tl()["cues"], p["name"])),
            T + "Timeline.applyCueWithNumberString": lambda: apply_cue(tl(), next(
                h for h in tl()["cues"] if self.objects[h]["number"] == ([int(x) for x in p["numberStr"].split(".")] + [0, 0])[:3])),
            T + "Layer.getName": lambda: ly()["name"],
            T + "Layer.getOpacity": lambda: ly()["opacity"],
            T + "Layer.getVolume": lambda: ly()["volume"],
            T + "Layer.getIsLayerMuted": lambda: ly()["muted"],
            T + "Layer.setOpacity": lambda: ly().update(opacity=p["value"]),
            T + "Layer.setVolume": lambda: ly().update(volume=p["value"]),
            T + "Layer.muteLayer": lambda: ly().update(muted=True),
            T + "Layer.unMuteLayer": lambda: ly().update(muted=False),
            T + "Layer.getAssignedResource": lambda: ly()["resource"] or 0,
            T + "Layer.getClips": lambda: list(ly()["clips"]),
            T + "Clip.getLabel": lambda: clip()["label"],
            T + "Clip.getTime": lambda: clip()["time"],
            T + "Clip.getDuration": lambda: clip()["duration"],
            T + "Clip.getAssignedResourceName": lambda: self.objects[clip()["resource"]]["name"],
            T + "Cue.getName": lambda: cue()["name"],
            T + "Cue.getNumberComponents": lambda: cue()["number"],
            T + "Cue.getTime": lambda: cue()["time"],
            T + "Cue.getOperation": lambda: cue()["operation"],
            "Pixera.Screens.getScreens": lambda: list(self.screens),
            "Pixera.Screens.Screen.getName": lambda: scr()["name"],
            "Pixera.Screens.Screen.getPosition": lambda: scr()["position"],
            "Pixera.Screens.Screen.getRotation": lambda: {"x": 0.0, "y": 0.0, "z": 0.0},
            "Pixera.Screens.Screen.getScale": lambda: {"x": 1.0, "y": 1.0, "z": 1.0},
            "Pixera.Screens.Screen.getSize": lambda: {"x": 24.0, "y": 3.4, "z": 0.0},
            "Pixera.Screens.Screen.getContentResolution": lambda: scr()["resolution"],
            "Pixera.Screens.Screen.getIsVisible": lambda: scr()["visible"],
            "Pixera.Screens.Screen.getBlackout": lambda: scr()["blackout"],
            "Pixera.Resources.getResourceFolders": lambda: list(self.root_folders),
            "Pixera.Resources.getResourceFolderWithNamePath": lambda: self._folder_path(p["namePath"]),
            "Pixera.Resources.ResourceFolder.getName": lambda: fol()["name"],
            "Pixera.Resources.ResourceFolder.getResources": lambda: list(fol()["resources"]),
            "Pixera.Resources.ResourceFolder.getResourceFolders": lambda: list(fol()["folders"]),
            "Pixera.Resources.Resource.getName": lambda: res()["name"],
            "Pixera.Resources.Resource.getType": lambda: res()["type"],
            "Pixera.Resources.Resource.getDuration": lambda: res()["duration"],
            "Pixera.Resources.Resource.getResolution": lambda: res()["resolution"],
        }
        if method in table:
            return table[method]()
        # Anything else: a type-shaped default, so the generic call path can be exercised.
        returns = entry["returns"]
        if not returns or returns[0] == "null":
            return None
        return {"int": 0, "double": 0.0, "bool": False, "string": "", "handle": 0}.get(returns[0], [] if returns[0].endswith("[]") else None)

    def _hmsf(self, tl):
        frames = tl["frame"]
        fps = int(tl["fps"])
        s, f = divmod(frames, fps)
        return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{f:02d}"

    def _folder_path(self, name_path):
        handles, handle = self.root_folders, 0
        for part in name_path.strip("/").split("/"):
            handle = self._find(handles, part)
            if not handle:
                return 0
            handles = self.objects[handle]["folders"]
        return handle

    # ----------------------------------------------------------------- server
    def start(self):
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def stop(self):
        if self._server:
            self._server.close()

    def _accept(self):
        while True:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        def recv_exact(n):
            data = b""
            while len(data) < n:
                chunk = conn.recv(n - len(data))
                if not chunk:
                    raise ConnectionError
                data += chunk
            return data

        with conn:
            while True:
                try:
                    assert recv_exact(4) == b"pxr1"
                    size = struct.unpack("<I", recv_exact(4))[0]
                    request = json.loads(recv_exact(size))
                except (ConnectionError, OSError, AssertionError):
                    return
                reply = {"jsonrpc": "2.0", "id": request.get("id")}
                try:
                    reply["result"] = self.handle(request["method"], request.get("params") or {})
                except KeyError as e:
                    reply["error"] = {"code": -32601, "message": str(e).strip("'\"")}
                except Exception as e:
                    reply["error"] = {"code": -32602, "message": str(e)}
                body = json.dumps(reply).encode()
                conn.sendall(b"pxr1" + struct.pack("<I", len(body)) + body)


class MockControl:
    """Pixera Control's ws_avio socket, enough for the read-only module export."""

    MODULES = {
        "ShowControl": {"api": [
            {"kind": "fn", "name": "init"},
            {"kind": "fn", "name": "setProperty"},  # ignored helper
            {"kind": "ns", "name": "Cues", "elems": [{"kind": "fn", "name": "go"}, {"kind": "fn", "name": "back"}]},
            {"kind": "ns", "name": "Deep"},
        ]},
        "ShowControl.Deep": {"api": [{"kind": "fn", "name": "nested"}]},
        "Evil": {"api": [{"kind": "fn", "name": "../../escape"}]},
        "Utils.Timer": {"api": [{"kind": "fn", "name": "tick"}]},
    }

    def __init__(self):
        self.requests = []

    def start(self):
        from websockets.sync.server import serve
        self._server = serve(self._handler, "127.0.0.1", 0, subprotocols=["ws_avio"])
        self.port = self._server.socket.getsockname()[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self._server.shutdown()

    def _handler(self, ws):
        for message in ws:
            request = json.loads(message)
            self.requests.append(request)
            if request.get("type") != "Request":
                continue
            address, params = request["address"], request.get("params", [])
            # A stray notification first, like Pixera sends while editing.
            ws.send(json.dumps({"type": "webNotification", "data": {"action": "refreshApis"}}))
            if address == "pixcGetRootAddressDescriptions":
                result = {"addresses": [{"address": a} for a in ("ShowControl", "Evil", "Pixera", "Utils.Timer")]}
            elif address.endswith(".pixcGetDescription"):
                result = self.MODULES[address[: -len(".pixcGetDescription")]]
            elif address == "Pixera.WebViews.getFuncBodyState":
                result = {"isDirty": False, "body": f"-- body of {params[0]}\nreturn true\n"}
            else:
                ws.send(json.dumps({"sequence": request["sequence"], "error": "unexpected"}))
                continue
            ws.send(json.dumps({"sequence": request["sequence"], "result": [json.dumps(result)]}))
