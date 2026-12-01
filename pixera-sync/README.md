# Pixera-Sync

Edit Pixera Control module code in your own editor. Pixera-Sync downloads every user Control module's functions as `.lua` files, then watches the folder and pushes each file you save back into Pixera.

It talks to Pixera Control's web socket (`ws://<host>:1338/ws_avio`), the same one Pixera's own web editor uses. No API access point is needed.

```
pip install -r requirements.txt
python main.py --host 10.0.0.5
```

| Option | Default | |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Pixera machine |
| `--port` | `1338` | Pixera Control web port |
| `--folder` | `Modules` | Local folder. **It is deleted and re-downloaded every time sync starts.** Don't keep anything else in it. |
| `--download-only` | off | Download once and exit, never upload |
| `--ignore-module`, `--ignore-function` | | Extra names to skip (repeatable). System modules (`Pixera`, `Utils.*`, `pixc` ...) are always skipped. |

Layout on disk: `Modules/<Module>/<function>.lua`, with nested modules as subfolders.

Uploads go straight into the running project. On a show machine, use `--download-only` unless you mean to change it.

For a read-only snapshot without the watcher, PixeraPy's `export_control_modules` (and the MCP server's `pixera_export_control_modules`) writes each export to a new timestamped folder and never deletes anything.
