# Control scripts

Lua for PIXERA Control actions. Each script's header says how to wire it up.

| Script | What it does |
| --- | --- |
| [`MIDI_MSC_SysEx.lua`](scripts/MIDI_MSC_SysEx.lua) | Parses MIDI Show Control SysEx (GO, STOP, ...) and drives a timeline's cues |
| [`clock_to_text.lua`](scripts/clock_to_text.lua) | Sends the current time (12 or 24 hour) to a text layer |
| [`get_table.lua`](scripts/get_table.lua) | Logs a nested Lua table, handy for inspecting query results |
| [`msc_parser_notes.txt`](scripts/msc_parser_notes.txt) | Notes from the original MSC parser |
| [`HelloWorld.json`](HelloWorld.json) | Minimal Control module to import as a starting point |
