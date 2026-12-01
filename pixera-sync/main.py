#WRITTEN BY: Ted Charles Brown
"""Two-way sync between Pixera Control modules and local .lua files.

    python main.py --host 10.0.0.5
    python main.py --host 10.0.0.5 --download-only
"""

import argparse

from PixeraSync import PixeraControlSync

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sync Pixera Control module Lua with a local folder")
    parser.add_argument("--host", default="127.0.0.1", help="Pixera machine (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=1338, help="Pixera Control web port (default 1338)")
    parser.add_argument("--folder", default="Modules",
                        help="local folder for the modules (default ./Modules). It is deleted and re-downloaded on start.")
    parser.add_argument("--download-only", action="store_true", help="download once and exit, never upload")
    parser.add_argument("--ignore-module", action="append", default=[], help="extra module to skip (repeatable)")
    parser.add_argument("--ignore-function", action="append", default=[], help="extra function to skip (repeatable)")
    args = parser.parse_args()

    pixera = PixeraControlSync(args.host, args.port, module_folder=args.folder)
    pixera.sync(download_only=args.download_only,
                ignored_modules=args.ignore_module,
                ignored_functions=args.ignore_function)
