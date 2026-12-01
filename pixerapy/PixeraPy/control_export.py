# Read-only bulk export of Pixera Control module Lua.
#
# Same protocol as Pixera-Sync (WebSocket "ws_avio" on the Control port,
# default 1338), download-only: it never calls setFuncBodyState, never sends
# notifications back to Pixera, and never deletes anything on disk. Each
# export goes into its own new timestamped folder.

import json
import os
import re
import time
from datetime import datetime

DEFAULT_CONTROL_PORT = 1338

# System modules and helper functions skipped by default (same lists as Pixera-Sync).
IGNORED_MODULES = [
    'Pixera', 'DirectCallbackBank', 'InternalScripting', 'Playground',
    'Utils.Access', 'Utils.Ads', 'Utils.Driver', 'Utils.Filesystem',
    'Utils.IoCore', 'Utils.Knx', 'Utils.Logger', 'Utils.Loupedeck',
    'Utils.Midi', 'Utils.Mqtt', 'Utils.Network', 'Utils.NetworkExtension',
    'Utils.Protocols.BlackTrax', 'Utils.Protocols.DirectNetwork',
    'Utils.Protocols.FreeD', 'Utils.Protocols.Keyboard', 'Utils.Protocols.MoSys',
    'Utils.Protocols.Mouse', 'Utils.Protocols.NatNet', 'Utils.Protocols.PHIDGETS',
    'Utils.Protocols.PSN', 'Utils.Protocols.StagePrecision', 'Utils.Protocols.Stype',
    'Utils.Protocols.Tcd', 'Utils.Protocols.Trackmen', 'Utils.Protocols.Vicon',
    'Utils.Protocols.WDGADirect', 'Utils.Scheduler', 'Utils.Serial',
    'Utils.Settings', 'Utils.System', 'Utils.Timer', 'pixc'
]

IGNORED_FUNCTIONS = [
    'Utility', 'setProperty', 'getProperty', 'getPropertyLegacy',
    'getPropertyNames', 'testDapi', 'postToDapi', 'setUserData',
    'getUserData', 'dynamicRebuild', 'dynamicRebuildFromDescriptions'
]

# Only addresses used by the export. Anything else is refused.
_ALLOWED_ADDRESSES = re.compile(r"^(pixcGetRootAddressDescriptions|Pixera\.WebViews\.getFuncBodyState|[\w.]+\.pixcGetDescription)$")


class ControlExportError(Exception):
    pass


class ControlConnection:
    """Minimal synchronous request/response client for Pixera Control's ws_avio socket."""

    def __init__(self, ip_address="127.0.0.1", port=DEFAULT_CONTROL_PORT, timeout=10):
        self.uri = f"ws://{ip_address}:{port}/ws_avio"
        self.timeout = timeout
        self.ws = None
        self.sequence = 100

    def __enter__(self):
        try:
            import websocket  # websocket-client
        except ImportError as e:
            raise ControlExportError("Control export needs websocket-client: pip install PixeraPy[mcp]") from e
        try:
            self.ws = websocket.create_connection(
                self.uri,
                timeout=self.timeout,
                subprotocols=["ws_avio"],
                header=["User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"],
            )
        except Exception as e:
            raise ControlExportError(f"Could not connect to Pixera Control at {self.uri}: {e}") from e
        return self

    def __exit__(self, *exc):
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:
                pass

    def request(self, address, params=None):
        if not _ALLOWED_ADDRESSES.match(address):
            raise ControlExportError(f"Refusing non-export address {address}")
        self.sequence += 1
        sequence = self.sequence
        self.ws.send(json.dumps({"type": "Request", "sequence": sequence, "address": address, "params": params or []}))
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            data = json.loads(self.ws.recv())
            if data.get('type') == 'webNotification':
                continue  # change notifications from Pixera; not a reply
            if 'sequence' in data and data['sequence'] != sequence:
                continue  # a reply to an earlier request
            if 'result' not in data:
                raise ControlExportError(f"{address} failed: {data.get('error', data)}")
            return data['result']
        raise ControlExportError(f"Timed out waiting for {address}")

    def request_json(self, address, params=None):
        result = self.request(address, params)
        return json.loads(result[0])


def _module_functions(conn, address, ignored_functions):
    """Full paths of every function under a Control address (e.g. "Module.Folder.func").

    Walks the same pixcGetDescription tree as Pixera-Sync. Folders that list their
    elements inline are walked in place; folders without "elems" are asked for
    their own description. Paths always start with the module name.
    """
    description = conn.request_json(f"{address}.pixcGetDescription", [False])
    functions = []

    def walk(items, path):
        for item in items:
            if item['name'] in ignored_functions:
                continue
            item_path = f"{path}.{item['name']}"
            if item['kind'] == "fn":
                functions.append(item_path)
            elif item['kind'] == "ns":
                if 'elems' in item:
                    walk(item['elems'], item_path)
                else:
                    functions.extend(_module_functions(conn, item_path, ignored_functions))

    walk(description.get('api', []), address)
    return functions


def _safe_part(part):
    part = re.sub(r"[^\w\- ]", "_", part).strip()
    return part if part and part not in (".", "..") else "_"


def _file_for(function_path, modules_dir):
    parts = [_safe_part(p) for p in function_path.split('.')]
    target = os.path.join(modules_dir, *parts[:-1], parts[-1] + ".lua")
    real_root = os.path.realpath(modules_dir)
    if os.path.commonpath([real_root, os.path.realpath(target)]) != real_root:
        raise ControlExportError(f"Unsafe path for {function_path}")
    return target


def export_control_modules(ip_address="127.0.0.1", port=DEFAULT_CONTROL_PORT, output_dir="pixera_control_export",
                           modules=None, include_system_modules=False, timeout=10):
    """Download every Control module function body as .lua into a new folder.

    Returns a summary dict: folder, module and function counts, failures.
    Read-only towards Pixera; writes only inside a new subfolder of output_dir.
    """
    ignored_modules = [] if include_system_modules else IGNORED_MODULES
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    export_dir = os.path.abspath(os.path.join(output_dir, f"control-{stamp}"))
    suffix = 1
    while os.path.exists(export_dir):
        suffix += 1
        export_dir = os.path.abspath(os.path.join(output_dir, f"control-{stamp}-{suffix}"))
    modules_dir = os.path.join(export_dir, "Modules")

    summary = {"folder": export_dir, "pixera": f"{ip_address}:{port}", "modules": [], "functionCount": 0, "failures": []}
    with ControlConnection(ip_address, port, timeout) as conn:
        roots = conn.request_json("pixcGetRootAddressDescriptions")
        names = [a['address'] for a in roots.get('addresses', []) if a['address'] not in ignored_modules]
        if modules:
            wanted = set(modules)
            names = [n for n in names if n in wanted]
        os.makedirs(modules_dir)
        for name in names:
            try:
                functions = _module_functions(conn, name, IGNORED_FUNCTIONS)
            except Exception as e:
                summary["failures"].append({"module": name, "error": str(e)})
                continue
            saved = 0
            for function_path in functions:
                try:
                    body = json.loads(conn.request("Pixera.WebViews.getFuncBodyState", [function_path])[0])['body']
                    target = _file_for(function_path, modules_dir)
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with open(target, "w", newline='', encoding="utf-8") as f:
                        f.write(body)
                    saved += 1
                except Exception as e:
                    summary["failures"].append({"function": function_path, "error": str(e)})
            summary["modules"].append({"name": name, "functions": saved})
            summary["functionCount"] += saved

    with open(os.path.join(export_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    return summary
