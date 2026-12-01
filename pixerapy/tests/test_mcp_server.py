"""Tests for PixeraPy's API layer and MCP server against tests/mock_pixera.py.

    cd pixerapy
    pip install -e ".[mcp]" pytest websockets
    pytest tests

Everything here runs against a mock. Nothing is verified against a live Pixera.
"""

import asyncio
import inspect
import json
import os
import sys

import pytest

from PixeraPy import API, Pixera
from PixeraPy.api_functions import API_REVISION
from PixeraPy.mcp_server import Catalog, PixeraClient, PixeraError, create_server
from PixeraPy.control_export import export_control_modules

sys.path.insert(0, os.path.dirname(__file__))
from mock_pixera import MockControl, MockPixera  # noqa: E402


@pytest.fixture
def mock():
    m = MockPixera().start()
    yield m
    m.stop()


@pytest.fixture
def control():
    c = MockControl().start()
    yield c
    c.stop()


def run(server, tool, **args):
    """Call a tool through the MCP server and return its JSON result."""
    async def go():
        try:
            result = await server.call_tool(tool, args)
        except Exception as e:  # mcp 2.x raises tool errors from a direct call_tool
            raise PixeraError(str(e)) from e
        # mcp 1.x returns (content, structured) or a content list; mcp 2.x a result object.
        if isinstance(result, tuple):
            result = result[0]
        content = getattr(result, "content", result)
        if getattr(result, "is_error", False) or getattr(result, "isError", False):
            raise PixeraError(content[0].text)
        def value(text):
            try:
                return json.loads(text)
            except ValueError:
                return text
        values = [value(c.text) for c in content]
        return values[0] if len(values) == 1 else values
    return asyncio.run(go())


def server_for(mock, **kw):
    return create_server(PixeraClient("127.0.0.1", mock.port, timeout=5), **kw)


# --------------------------------------------------------------------- API layer
def all_api_entries(cls=API, prefix=""):
    for name, value in vars(cls).items():
        if name.startswith("_"):
            continue
        if isinstance(value, staticmethod):
            yield prefix + name, value.__func__
        elif inspect.isclass(value):
            yield from all_api_entries(value, prefix + name + ".")


def test_api_covers_revision_513():
    catalog = Catalog()
    generated = {}
    for path, fn in all_api_entries():
        required = [p for p in inspect.signature(fn).parameters.values() if p.default is inspect.Parameter.empty]
        generated[fn(*range(len(required)))[0]] = fn
    assert API_REVISION == 513
    assert len(catalog.entries) == 981
    assert set(generated) == set(catalog.entries)


def test_name_clashes_are_namespaced():
    assert API.Screen.getName(1)[0] == "Pixera.Screens.Screen.getName"
    assert API.Direct.Screen.setPosition(1, 0.0, 1.0, 2.0)[0] == "Pixera.Direct.Screen.setPosition"
    assert API.getPreviewCameraAsJsonString()[0] == "Pixera.Ui.getPreviewCameraAsJsonString"
    assert API.PreviewCameras.getPreviewCameraAsJsonString()[0] == "Pixera.Ui.PreviewCameras.getPreviewCameraAsJsonString"


def test_new_optional_params_keep_old_calls_working(mock):
    # Layer.setOpacity gained an optional fadeTimeMs in 513; the 461-style call still works
    pixera = Pixera("127.0.0.1", mock.port)
    layer = mock.objects[mock.show_tl]["layers"][1]
    pixera.send(API.Layer.setOpacity(layer, 0.25))
    assert mock.objects[layer]["opacity"] == 0.25
    assert mock.calls[-1] == ("Pixera.Timelines.Layer.setOpacity", {"handle": layer, "value": 0.25})
    assert pixera.send(API.getApiRevision()) == 513


# -------------------------------------------------------------------- MCP tools
def test_status_and_revision_note(mock):
    status = run(server_for(mock), "pixera_status")
    assert status["liveApiRevision"] == 513 and "note" not in status
    assert status["timelines"] == ["Show", "Loop"]
    mock.api_revision = 511
    assert "note" in run(server_for(mock), "pixera_status")


def test_tool_list_is_small():
    async def names():
        tools = await create_server(PixeraClient("127.0.0.1", 1)).list_tools()
        return [t.name for t in tools]
    tools = asyncio.run(names())
    assert len(tools) <= 15
    for expected in ["pixera_call", "pixera_timeline", "pixera_transport", "pixera_apply_cue", "pixera_layer",
                     "pixera_screens", "pixera_resources", "pixera_export_control_modules"]:
        assert expected in tools


def test_api_search_and_describe(mock):
    server = server_for(mock)
    found = run(server, "pixera_api_search", query="cue apply", namespace="Timelines.Timeline")
    assert any("applyCueWithName" in s for s in found["results"])
    desc = run(server, "pixera_api_describe", method="Timelines.Timeline.applyCueWithName")
    assert desc["params"][0]["name"] == "handle"
    assert desc["documentation"] == ""  # the bundled index carries no Pixera documentation text


def test_bundled_index_has_no_documentation():
    assert Catalog().has_documentation is False


def test_catalog_reads_user_supplied_api_json(tmp_path):
    api = {"namespaces": [{"name": "Utility", "functions": [{
        "name": "getApiRevision", "params": [], "returnValues": [{"type": "int"}],
        "documentation": "Returns the revision.<br>Example text."}]}]}
    path = tmp_path / "pixera_api.json"
    path.write_text("\ufeff" + json.dumps(api), encoding="utf-8")
    catalog = Catalog(api_json=str(path))
    assert catalog.has_documentation is True
    assert catalog.entries["Pixera.Utility.getApiRevision"]["documentation"] == "Returns the revision.\nExample text."
    assert catalog.search("example")[1] == 1


def test_timelines_and_detail(mock):
    server = server_for(mock)
    timelines = run(server, "pixera_timelines")["timelines"]
    assert [t["name"] for t in timelines] == ["Show", "Loop"]
    assert timelines[1]["transport"] == "play" and timelines[1]["timecode"] == "00:00:02:00"
    detail = run(server, "pixera_timeline", timeline="Show", include_clips=True)
    assert [l["name"] for l in detail["layers"]] == ["Wall A", "Wall B"]
    assert detail["layers"][0]["assignedResource"] == "Intro.mov"
    assert detail["layers"][0]["clips"][0]["durationSeconds"] == 12.0
    assert [(c["name"], c["seconds"], c["operation"]) for c in detail["cues"]] == [
        ("Preshow", 0.0, "pause"), ("Opening", 10.0, "play"), ("Bow", 30.0, "pause")]
    # a number that is not a timeline name is taken as the library index
    assert run(server, "pixera_timeline", timeline="1")["name"] == "Loop"


def test_transport_cues_and_layers(mock):
    server = server_for(mock)
    assert run(server, "pixera_transport", timeline="Show", action="play")["transport"] == "play"
    assert run(server, "pixera_transport", timeline="Show", action="goto", seconds=2)["timecode"] == "00:00:02:00"
    assert run(server, "pixera_apply_cue", timeline="Show", cue="Opening")["timecode"] == "00:00:10:00"
    assert run(server, "pixera_apply_cue", timeline="Show", cue="3.1", blend_seconds=1.5)["transport"] == "pause"
    assert ("Pixera.Timelines.Timeline.applyCueWithNumberString",
            {"handle": mock.show_tl, "numberStr": "3.1", "blendDuration": 1.5}) in mock.calls
    layer = run(server, "pixera_layer", timeline="Show", layer="Wall B", opacity=0.8, muted=False, fade_ms=500)
    assert layer == {"name": "Wall B", "opacity": 0.8, "volume": 0.0, "muted": False}
    with pytest.raises(PixeraError, match="No cue named"):
        run(server, "pixera_apply_cue", timeline="Show", cue="Encore")
    with pytest.raises(PixeraError, match="No timeline"):
        run(server, "pixera_transport", timeline="Nope", action="play")


def test_screens_and_resources(mock):
    server = server_for(mock)
    screens = run(server, "pixera_screens")["screens"]
    assert screens[0]["name"] == "Main Wall" and screens[0]["contentResolution"] == [3840, 2160]
    tree = run(server, "pixera_resources")
    show = tree["folders"][0]["folders"][0]
    assert show["name"] == "Show" and [r["name"] for r in show["resources"]] == ["Intro.mov", "Loop.mov"]
    assert run(server, "pixera_resources", folder="Media/Show")["resources"][1]["durationSeconds"] == 30.0


def test_generic_call(mock):
    server = server_for(mock)
    tl = mock.show_tl
    assert run(server, "pixera_call", method="Pixera.Timelines.Timeline.getName", params={"handle": tl}) == "Show"
    # a revision 513 call outside the curated set goes through and is validated
    assert run(server, "pixera_call", method="Compound.getGlobalSMPTEOffset") == 0.0
    assert mock.calls[-1][0] == "Pixera.Compound.getGlobalSMPTEOffset"
    with pytest.raises(PixeraError, match="Unknown parameter"):
        run(server, "pixera_call", method="Pixera.Timelines.Timeline.getName", params={"handle": tl, "oops": 1})
    with pytest.raises(PixeraError, match="not in the revision 513 API"):
        run(server, "pixera_call", method="Pixera.Timelines.Timeline.fly")
    assert run(server, "pixera_call", method="ShowControl.ping") == "pong"  # Control module function


def test_pixera_errors_surface(mock):
    server = server_for(mock)
    with pytest.raises(PixeraError, match="invalid timeline handle"):
        run(server, "pixera_call", method="Pixera.Timelines.Timeline.getName", params={"handle": 1})


def test_read_only_mode(mock):
    server = server_for(mock, read_only=True)
    assert run(server, "pixera_timelines")["timelines"]
    run(server, "pixera_call", method="Pixera.Timelines.getTimelineNames")
    for tool, args in [("pixera_transport", {"timeline": "Show", "action": "play"}),
                       ("pixera_apply_cue", {"timeline": "Show", "cue": "Opening"}),
                       ("pixera_layer", {"timeline": "Show", "layer": "Wall A", "opacity": 0.0}),
                       ("pixera_call", {"method": "Pixera.Timelines.Timeline.play", "params": {"handle": mock.show_tl}}),
                       ("pixera_call", {"method": "ShowControl.ping"})]:
        with pytest.raises(PixeraError, match="Read-only"):
            run(server, tool, **args)
    assert mock.objects[mock.show_tl]["transport"] == 3
    assert run(server, "pixera_layer", timeline="Show", layer="Wall A")["opacity"] == 1.0


def test_unreachable_pixera_message():
    server = create_server(PixeraClient("127.0.0.1", 9, timeout=1))
    with pytest.raises(PixeraError, match="JSON/TCP API access point"):
        run(server, "pixera_status")


# --------------------------------------------------------------- Control export
def test_control_export_is_download_only(control, tmp_path):
    summary = export_control_modules("127.0.0.1", control.port, str(tmp_path))
    folder = summary["folder"]
    files = sorted(os.path.relpath(os.path.join(d, f), folder) for d, _, fs in os.walk(folder) for f in fs)
    assert "Modules/ShowControl/init.lua" in files
    assert "Modules/ShowControl/Cues/go.lua" in files
    assert "Modules/ShowControl/Deep/nested.lua" in files       # nested folders keep the module name
    assert not any("setProperty" in f or "Timer" in f for f in files)  # ignored helpers / system modules
    assert all(os.path.realpath(os.path.join(folder, f)).startswith(os.path.realpath(folder)) for f in files)
    assert "manifest.json" in files
    with open(os.path.join(folder, "Modules/ShowControl/Cues/go.lua")) as f:
        assert f.read().startswith("-- body of ShowControl.Cues.go")
    sent = {r["address"] for r in control.requests if r.get("type") == "Request"}
    assert "Pixera.WebViews.setFuncBodyState" not in sent
    assert not any(r.get("type") == "webNotification" for r in control.requests)
    # a second export goes to a new folder and leaves the first alone
    second = export_control_modules("127.0.0.1", control.port, str(tmp_path))
    assert second["folder"] != folder and os.path.exists(folder)


def test_control_export_tool(mock, control, tmp_path):
    server = create_server(PixeraClient("127.0.0.1", mock.port), control_port=control.port, export_dir=str(tmp_path))
    summary = run(server, "pixera_export_control_modules", modules=["ShowControl"])
    assert [m["name"] for m in summary["modules"]] == ["ShowControl"] and summary["functionCount"] == 4


# ------------------------------------------------------------ end to end (stdio)
def test_stdio_end_to_end(mock, control, tmp_path):
    """Start the real server process over stdio, the way Claude Desktop/Code would."""
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "PixeraPy.mcp_server", "--port", str(mock.port), "--control-port", str(control.port),
              "--export-dir", str(tmp_path)],
    )

    async def go():
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = {t.name: t for t in (await session.list_tools()).tools}
                status = await session.call_tool("pixera_status", {})
                cue = await session.call_tool("pixera_apply_cue", {"timeline": "Show", "cue": "Bow"})
                bad = await session.call_tool("pixera_apply_cue", {"timeline": "Show", "cue": "Encore"})
                export = await session.call_tool("pixera_export_control_modules", {"modules": ["ShowControl"]})
                return tools, status, cue, bad, export

    tools, status, cue, bad, export = asyncio.run(go())
    annotations = tools["pixera_timelines"].annotations
    assert getattr(annotations, "read_only_hint", None) or getattr(annotations, "readOnlyHint", None)
    assert json.loads(status.content[0].text)["liveApiRevision"] == 513
    assert json.loads(cue.content[0].text)["timecode"] == "00:00:30:00"
    assert (getattr(bad, "is_error", None) or getattr(bad, "isError", None)) and "No cue named" in bad.content[0].text
    assert json.loads(export.content[0].text)["functionCount"] == 4
