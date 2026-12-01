#WRITTEN BY: Ted Charles Brown
"""Client for PIXERA's JSON-RPC API access points.

    from PixeraPy import Pixera, API
    pixera = Pixera("10.0.0.5")                 # JSON/TCP on 1400
    pixera.send(API.getApiRevision())           # -> 513

    with Pixera("10.0.0.5", keep_alive=True) as px:   # one connection for many calls
        px.call("Pixera.Timelines.getTimelineNames")

Protocols (set per call or as the default):
    TCP     JSON/TCP: every message is 'pxr1' + 4-byte little-endian size + JSON
    TCP_DL  JSON/TCP(dl): every message is JSON followed by the text '0xPX'
    HTTP    JSON over HTTP POST
    DIRECT  JSON/TCP, with the method moved into Pixera.Direct.*

No third-party dependencies.
"""

import collections
import itertools
import json
import socket
import struct
import urllib.request
from typing import Any, List, Optional

DEFAULT_PORT = 1400
PROTOCOLS = ("TCP", "TCP_DL", "HTTP", "DIRECT")
_DELIMITER = b"0xPX"


class PixeraError(Exception):
    """Pixera refused a call, or answered it with an exception.

    code   JSON-RPC error code, or the _pixc exception type (e.g. 125)
    data   the error object or result Pixera sent
    method the method that was called
    """

    def __init__(self, message, code=None, data=None, method=None):
        super().__init__(message)
        self.code, self.data, self.method = code, data, method
        self.request = None


def exception_in(reply: dict) -> Optional[PixeraError]:
    """The error a reply carries, if any.

    Pixera reports most failures (unknown method, call on a member that doesn't
    support it) not as a JSON-RPC error but as an ordinary result:
        {"result": {"_pixc": {"type": 125, "typeName": "Exception"}}}
    """
    method = reply.get("_method")
    err = reply.get("error")
    if err is not None:
        if isinstance(err, dict):
            return PixeraError(f"{method}: {err.get('message', err)}", err.get("code"), err, method)
        return PixeraError(f"{method}: {err}", None, err, method)
    result = reply.get("result")
    if isinstance(result, dict):
        pixc = result.get("_pixc")
        if isinstance(pixc, dict) and pixc.get("typeName") == "Exception":
            return PixeraError(f"{method}: Pixera returned an exception (type {pixc.get('type')}). "
                               "The method may not exist or not be implemented here; "
                               "check with has_function().", pixc.get("type"), result, method)
    return None


class _Connection:
    """One socket to an access point, with framing and a receive buffer."""

    def __init__(self, host, port, framing, timeout):
        self.framing = framing  # "pxr1" or "dl"
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.buf = b""

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def send(self, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        if self.framing == "pxr1":
            self.sock.sendall(b"pxr1" + struct.pack("<I", len(body)) + body)
        else:
            self.sock.sendall(body + _DELIMITER)

    def _more(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise ConnectionError("Pixera closed the connection")
        self.buf += chunk

    def _take(self) -> Optional[bytes]:
        """One complete message from the buffer, or None if it isn't all here yet."""
        if self.framing == "pxr1" and self.buf[:4] == b"pxr1":
            if len(self.buf) < 8:
                return None
            size = struct.unpack("<I", self.buf[4:8])[0]
            if len(self.buf) < 8 + size:
                return None
            msg, self.buf = self.buf[8:8 + size], self.buf[8 + size:]
            return msg
        if self.framing == "dl":
            end = self.buf.find(_DELIMITER)
            if end < 0:
                return None
            msg, self.buf = self.buf[:end], self.buf[end + len(_DELIMITER):]
            return msg
        # pxr1 access point that answered without a header: take one whole JSON value.
        text = self.buf.lstrip()
        if not text:
            return None
        try:
            _, end = json.JSONDecoder().raw_decode(text.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        raw = text.decode("utf-8")[:end].encode("utf-8")
        self.buf = text[len(raw):]
        return raw

    def read(self) -> dict:
        while True:
            msg = self._take()
            if msg is not None:
                return json.loads(msg.decode("utf-8"))
            self._more()

    def read_available(self, timeout: float) -> List[dict]:
        out = []
        old = self.sock.gettimeout()
        self.sock.settimeout(timeout)
        try:
            while True:
                msg = self._take()
                if msg is not None:
                    out.append(json.loads(msg.decode("utf-8")))
                    continue
                try:
                    self._more()
                except (socket.timeout, BlockingIOError):
                    break
        finally:
            self.sock.settimeout(old)
        return out


class Pixera:
    DEFAULT_PORT = DEFAULT_PORT

    def __init__(self, ip_address="127.0.0.1", port=None, protocol="TCP", timeout=10.0, keep_alive=False):
        """
        :param ip_address: Pixera machine.
        :param port: API access point port (default 1400).
        :param protocol: default protocol: "TCP", "TCP_DL", "HTTP" or "DIRECT".
        :param timeout: seconds to wait for a connection or a reply.
        :param keep_alive: keep one connection open between calls (use close() or a with block).
        """
        if protocol not in PROTOCOLS:
            raise ValueError(f"protocol must be one of {PROTOCOLS}")
        self.IP_ADDRESS = ip_address
        self.PORT = port if port is not None else self.DEFAULT_PORT
        self.protocol = protocol
        self.timeout = timeout
        self.keep_alive = keep_alive
        self._connections = {}
        self._ids = itertools.count(1)
        self._events = collections.deque()

    # ------------------------------- lifecycle ------------------------------ #
    def __enter__(self):
        self.keep_alive = True
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        for conn in self._connections.values():
            conn.close()
        self._connections.clear()

    # --------------------------------- calls -------------------------------- #
    def send(self, array=None, protocol=None, port=None, raw_output=False, verbose=False) -> Any:
        """
        Send one API call built by API.<function>(...), e.g. pixera.send(API.getApiRevision()).

        :param array: [method, param_names, values] as API functions return them, or just
                      [method] / [method, names, values] by hand. Empty sends a test
                      message to Pixera's log.
        :param protocol: "TCP", "TCP_DL", "HTTP" or "DIRECT" for this call (default: the client's).
        :param port: port for this call (default: the client's).
        :param raw_output: return the whole JSON-RPC reply instead of its result.
        :param verbose: print what is sent and received.
        :return: the call's result. Raises PixeraError if Pixera reports an error.
        """
        array = list(array or [])
        method = array[0] if array else None
        names = array[1] if len(array) > 1 else None
        values = array[2] if len(array) > 2 else None
        if method is None:
            method, names, values = "Pixera.Utility.outputDebug", ["message"], ["Hello from Python!"]
        return self.call(method, self.create_params_dict(names, values), protocol=protocol, port=port,
                         raw_output=raw_output, verbose=verbose)

    def call(self, method: str, params: Optional[dict] = None, protocol=None, port=None,
             raw_output=False, verbose=False) -> Any:
        """Call a method with a dict of parameters, e.g.
        pixera.call("Pixera.Timelines.Timeline.getName", {"handle": h}).
        Parameters set to None are left out of the request."""
        protocol = protocol or self.protocol
        if protocol not in PROTOCOLS:
            raise ValueError(f"protocol must be one of {PROTOCOLS}")
        port = port if port is not None else self.PORT
        if protocol == "DIRECT":
            method = self._direct_method(method)
        payload = {"jsonrpc": "2.0", "id": next(self._ids), "method": method}
        if params:
            payload["params"] = {k: v for k, v in params.items() if v is not None}
        if verbose:
            print("Sending:", payload)

        if protocol == "HTTP":
            reply = self._send_http(payload, port)
        else:
            reply = self._send_tcp(payload, "dl" if protocol == "TCP_DL" else "pxr1", port)
        if verbose:
            print("Received:", reply)

        reply["_method"] = method
        error = exception_in(reply)
        reply.pop("_method")
        if error is not None:
            error.request = payload
            raise error
        return reply if raw_output else reply.get("result")

    def has_function(self, name: str) -> bool:
        """Whether this Pixera implements a method, e.g. "Pixera.Screens.Screen.getName"."""
        return bool(self.call("Pixera.Utility.getHasFunction", {"functionName": name}))

    def poll_events(self, timeout: float = 0) -> List[dict]:
        """Messages Pixera sent on a kept-alive connection that were not replies to a call
        (for example monitoring notifications), oldest first. Waits up to timeout seconds
        for new ones. Needs keep_alive=True."""
        for conn in list(self._connections.values()):
            try:
                self._events.extend(conn.read_available(timeout))
            except (OSError, ConnectionError, ValueError):
                pass
        events = list(self._events)
        self._events.clear()
        return events

    # ------------------------------- transport ------------------------------ #
    def _connection(self, framing, port):
        key = (framing, port)
        conn = self._connections.get(key)
        fresh = conn is None
        if fresh:
            conn = _Connection(self.IP_ADDRESS, port, framing, self.timeout)
            self._connections[key] = conn
        return conn, fresh

    def _drop(self, framing, port):
        conn = self._connections.pop((framing, port), None)
        if conn is not None:
            conn.close()

    def _send_tcp(self, payload, framing, port) -> dict:
        conn, fresh = self._connection(framing, port)
        try:
            try:
                conn.send(payload)
            except OSError:
                if fresh:
                    raise
                # A kept-alive connection Pixera already closed: reconnect once. Nothing was
                # delivered, so the call is not repeated.
                self._drop(framing, port)
                conn, _ = self._connection(framing, port)
                conn.send(payload)
            while True:
                reply = conn.read()
                if reply.get("id") == payload["id"]:
                    break
                self._events.append(reply)
        except BaseException:
            self._drop(framing, port)
            raise
        if not self.keep_alive:
            self._drop(framing, port)
        return reply

    def _send_http(self, payload, port) -> dict:
        request = urllib.request.Request(f"http://{self.IP_ADDRESS}:{port}",
                                         data=json.dumps(payload).encode("utf-8"),
                                         headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    # -------------------------------- helpers ------------------------------- #
    @staticmethod
    def create_params_dict(names, values) -> Optional[dict]:
        """{name: value} from the parallel lists API functions return; None values are dropped."""
        if names is None:
            return None
        if isinstance(names, str):
            names = names.split(",")
        names = [n.strip() for n in names]
        values = list(values or [])
        if len(values) < len(names):
            raise ValueError(f"{len(names)} parameter names but {len(values)} values")
        return {n: v for n, v in zip(names, values) if v is not None}

    @staticmethod
    def _direct_method(method: str) -> str:
        parts = method.split(".")
        if parts[0] == "Pixera" and (len(parts) < 2 or parts[1] != "Direct"):
            parts.insert(1, "Direct")
        return ".".join(parts)

    @staticmethod
    def return_array(value):
        """Handles as a list. Results already arrive as lists; older code passed a string."""
        if isinstance(value, (list, tuple)):
            return list(value)
        text = str(value).strip()
        if text.startswith("[") and text.endswith("]"):
            text = text[1:-1]
        return [part.strip() for part in text.split(",") if part.strip()]
