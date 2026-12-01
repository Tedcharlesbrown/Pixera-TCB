"""Tests for the PixeraPy client (PixeraPy/pixera.py) against a scripted fake access point.

Nothing here is verified against a live Pixera.
"""

import json
import socket
import struct
import threading
import time

import pytest

from PixeraPy import API, Pixera
from PixeraPy.pixera import PixeraError


class FakeAccessPoint:
    """Accepts connections and answers each request with handler(request) -> list of messages.

    Each message is a dict (sent as JSON), or bytes sent as they are. Writes go out in
    small pieces so the client has to reassemble them.
    """

    def __init__(self, handler, framing="pxr1", chunk=7):
        self.handler, self.framing, self.chunk = handler, framing, chunk
        self.connections = 0
        self.requests = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.sock.close()

    def frame(self, message):
        body = message if isinstance(message, bytes) else json.dumps(message).encode()
        if self.framing == "pxr1":
            return b"pxr1" + struct.pack("<I", len(body)) + body
        if self.framing == "dl":
            return body + b"0xPX"
        return body  # "bare": no header at all

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        buf = b""
        with conn:
            while True:
                try:
                    data = conn.recv(65536)
                except OSError:
                    return
                if not data:
                    return
                buf += data
                while True:
                    request, buf = self._take(buf)
                    if request is None:
                        break
                    self.requests.append(request)
                    out = b"".join(self.frame(m) for m in self.handler(request))
                    for i in range(0, len(out), self.chunk):
                        conn.sendall(out[i:i + self.chunk])
                        time.sleep(0.0005)

    def _take(self, buf):
        if buf[:4] == b"pxr1":
            if len(buf) < 8:
                return None, buf
            size = struct.unpack("<I", buf[4:8])[0]
            if len(buf) < 8 + size:
                return None, buf
            return json.loads(buf[8:8 + size]), buf[8 + size:]
        end = buf.find(b"0xPX")
        if end < 0:
            return None, buf
        return json.loads(buf[:end]), buf[end + 4:]


def ok(result):
    return lambda req: [{"jsonrpc": "2.0", "id": req["id"], "result": result}]


@pytest.fixture
def ap(request):
    made = []

    def make(handler, **kw):
        a = FakeAccessPoint(handler, **kw)
        made.append(a)
        return a

    yield make
    for a in made:
        a.close()


def test_reply_split_into_small_pieces(ap):
    a = ap(ok(513), chunk=3)
    assert Pixera("127.0.0.1", a.port).send(API.getApiRevision()) == 513


def test_long_reply_with_braces_inside(ap):
    # The old client stopped reading at the first chunk ending in '}' and cut replies like this.
    big = [{"name": "Layer %d }" % i, "data": "x" * 50} for i in range(2000)]
    a = ap(ok(big), chunk=4096)
    assert Pixera("127.0.0.1", a.port).call("Pixera.Test.big") == big


def test_request_shape_and_optional_params_left_out(ap):
    a = ap(ok(1))
    Pixera("127.0.0.1", a.port).send(API.Layer.setOpacity(42, 0.25))
    req = a.requests[-1]
    assert req["jsonrpc"] == "2.0" and req["method"] == "Pixera.Timelines.Layer.setOpacity"
    assert req["params"] == {"handle": 42, "value": 0.25}


def test_pixc_exception_result_raises(ap):
    a = ap(ok({"_pixc": {"type": 125, "typeName": "Exception"}}))
    with pytest.raises(PixeraError) as e:
        Pixera("127.0.0.1", a.port).call("Pixera.Utility.doesNotExist")
    assert e.value.code == 125 and e.value.method == "Pixera.Utility.doesNotExist"
    assert e.value.request["method"] == "Pixera.Utility.doesNotExist"


def test_jsonrpc_error_raises(ap):
    a = ap(lambda req: [{"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32601, "message": "nope"}}])
    with pytest.raises(PixeraError, match="nope") as e:
        Pixera("127.0.0.1", a.port).call("Pixera.X.y")
    assert e.value.code == -32601


def test_a_normal_dict_result_is_not_an_error(ap):
    a = ap(ok({"_pixc": {"typeName": "Handle"}, "value": 3}))
    assert Pixera("127.0.0.1", a.port).call("Pixera.X.y")["value"] == 3


def test_tcp_dl_framing(ap):
    a = ap(ok("hello"), framing="dl")
    assert Pixera("127.0.0.1", a.port, protocol="TCP_DL").call("Pixera.X.y") == "hello"


def test_per_call_protocol_and_port_do_not_change_the_default(ap):
    tcp, dl = ap(ok("tcp")), ap(ok("dl"), framing="dl")
    px = Pixera("127.0.0.1", tcp.port)
    assert px.send(API.getApiRevision(), protocol="TCP_DL", port=dl.port) == "dl"
    assert px.send(API.getApiRevision()) == "tcp" and px.PORT == tcp.port


def test_reply_without_header_still_parses(ap):
    a = ap(ok([1, 2, 3]), framing="bare")
    assert Pixera("127.0.0.1", a.port).call("Pixera.X.y") == [1, 2, 3]


def test_keep_alive_reuses_one_connection(ap):
    a = ap(ok(1))
    with Pixera("127.0.0.1", a.port) as px:
        for _ in range(5):
            px.call("Pixera.Utility.noop")
    assert a.connections == 1


def test_without_keep_alive_each_call_connects(ap):
    a = ap(ok(1))
    px = Pixera("127.0.0.1", a.port)
    px.call("Pixera.Utility.noop")
    px.call("Pixera.Utility.noop")
    assert a.connections == 2


def test_messages_that_are_not_replies_become_events(ap):
    event = {"jsonrpc": "2.0", "method": "Pixera.Monitoring.event", "params": {"x": 1}}
    a = ap(lambda req: [event, {"jsonrpc": "2.0", "id": req["id"], "result": 7}])
    with Pixera("127.0.0.1", a.port) as px:
        assert px.call("Pixera.X.y") == 7
        assert px.poll_events() == [event]
        assert px.poll_events() == []


def test_has_function(ap):
    a = ap(lambda req: [{"jsonrpc": "2.0", "id": req["id"],
                         "result": req["params"]["functionName"] == "Pixera.Utility.noop"}])
    px = Pixera("127.0.0.1", a.port)
    assert px.has_function("Pixera.Utility.noop") is True
    assert px.has_function("Pixera.Utility.nope") is False


def test_direct_moves_method_under_direct(ap):
    a = ap(ok(None))
    Pixera("127.0.0.1", a.port).call("Pixera.Screens.Screen.setPosition", {"handle": 1}, protocol="DIRECT")
    assert a.requests[-1]["method"] == "Pixera.Direct.Screens.Screen.setPosition"
    assert Pixera._direct_method("Pixera.Direct.Screen.setPosition") == "Pixera.Direct.Screen.setPosition"


def test_empty_send_is_a_log_message(ap):
    a = ap(ok(1))
    Pixera("127.0.0.1", a.port).send()
    assert a.requests[-1]["method"] == "Pixera.Utility.outputDebug"


def test_return_array_accepts_lists_and_strings():
    assert Pixera.return_array([1, 2, 3]) == [1, 2, 3]
    assert Pixera.return_array("[1, 2, 3]") == ["1", "2", "3"]


def test_unreachable_raises_oserror():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    with pytest.raises(OSError):
        Pixera("127.0.0.1", port, timeout=1).call("Pixera.X.y")
