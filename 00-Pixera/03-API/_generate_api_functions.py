# Generates 01-Custom/03-API/PixeraPy/api_functions.py from pixera_api.json
# (the API description exported by Pixera) and copies the JSON into the
# PixeraPy package so the MCP server can browse the API offline.
#
# Run from this directory:  python _generate_api_functions.py
#
# Layout of the generated API class (unchanged from earlier revisions):
#   API.<function>(...)                -> namespace functions, flat
#   API.<Class>.<method>(handle, ...)  -> class methods
# Names that appear in more than one namespace (e.g. Screen in both
# Screens and Direct) keep their first definition at the flat level, and
# the later ones are reachable under their namespace:
#   API.Direct.Screen.setPosition(handle, ...)
#   API.PreviewCameras.getPreviewCameraAsJsonString(...)

import os
import re
import json
import shutil

PATH_TO_FUNCTIONS = '../../01-Custom/03-API/PixeraPy/api_functions.py'
PATH_TO_PACKAGE_JSON = '../../01-Custom/03-API/PixeraPy/pixera_api.json'

TYPING_NAMES = {"int", "float", "bool", "str", "None", "List", "Optional", "Tuple"}


def read_api_json(version_directory):
    file_path = os.path.join(version_directory, "pixera_api.json")
    try:
        with open(file_path, 'r', encoding='utf-8-sig') as f:
            return json.load(f)
    except (IOError, json.JSONDecodeError) as e:
        print(f"Error reading or parsing the file: {e}")
        return None


def read_api_revision(version_directory):
    """The JSON carries no revision number; the Pixera docs exported next to it do."""
    docs = os.path.join(version_directory, "docs")
    revisions = []
    if os.path.isdir(docs):
        for name in os.listdir(docs):
            match = re.match(r"pixera_api_plain_rev(\d+)\.txt$", name)
            if match:
                revisions.append(int(match.group(1)))
    return max(revisions) if revisions else None


def create_dictionary(json_data):
    """Flatten nested namespaces into {"Ns.Sub": {"functions": {...}, "classes": {...}}}."""
    if not json_data:
        return None

    organized_data = {}

    def process_namespace(namespace, namespace_name):
        if namespace_name not in organized_data:
            organized_data[namespace_name] = {'functions': {}, 'classes': {}}

        for function in namespace.get("functions", []):
            organized_data[namespace_name]['functions'][function["name"]] = function

        for class_ in namespace.get("classes", []):
            methods = {m["name"]: m for m in class_.get("methods", [])}
            organized_data[namespace_name]['classes'][class_["name"]] = {'methods': methods}

        for nested_namespace in namespace.get("namespaces", []):
            process_namespace(nested_namespace, f"{namespace_name}.{nested_namespace['name']}")

    for namespace in json_data["namespaces"]:
        process_namespace(namespace, namespace["name"])

    return organized_data


def replace_types(s):
    if s.endswith("[]"):
        return f"List[{replace_types(s[:-2])}]"
    if s.startswith("optional<") and s.endswith(">"):
        return f"Optional[{replace_types(s[9:-1])}]"
    return {"string": "str", "double": "float", "null": "None", "boolean": "bool"}.get(s, s)


def collect_custom_types(api_data):
    """Every non-builtin type name used in a signature gets a placeholder class."""
    found = []
    for namespace_info in api_data.values():
        entries = list(namespace_info['functions'].values())
        for class_info in namespace_info['classes'].values():
            entries.extend(class_info['methods'].values())
        for entry in entries:
            for item in entry.get('params', []) + entry.get('returnValues', []):
                for name in re.findall(r"[A-Za-z_]\w*", replace_types(item['type'])):
                    if name not in TYPING_NAMES and name not in found:
                        found.append(name)
    return found


def return_annotation(info):
    returns = [replace_types(r['type']) for r in info.get('returnValues', [])]
    if not returns:
        return ""
    if len(returns) == 1:
        return f" -> {returns[0]}"
    return f" -> Tuple[{', '.join(returns)}]"


def signature_parts(params):
    """Trailing optional<> parameters default to None, so calls written for an
    older revision keep working when Pixera adds a new optional argument.
    PixeraPy leaves None values out of the request."""
    parts = [f"{p['name']}: {replace_types(p['type'])}" for p in params]
    for i in range(len(params) - 1, -1, -1):
        if not params[i]['type'].startswith("optional<"):
            break
        parts[i] += " = None"
    return parts


def quoted(names):
    return ', '.join(f'"{n}"' for n in names)


def function_code(namespace_name, function_name, info, indent):
    pad = " " * indent
    params = info.get('params', [])
    signature = ', '.join(signature_parts(params))
    names = [p['name'] for p in params]
    return (
        f"{pad}@staticmethod\n"
        f"{pad}def {function_name}({signature}){return_annotation(info)}:\n"
        f"{pad}    method = \"Pixera.{namespace_name}.{function_name}\"\n"
        f"{pad}    params = [{quoted(names)}]\n"
        f"{pad}    return [method, params, [{', '.join(names)}]]\n\n"
    )


def class_code(namespace_name, class_name, class_info, indent):
    pad = " " * indent
    code = f"{pad}class {class_name}:\n"
    for method_name, info in class_info['methods'].items():
        params = info.get('params', [])
        signature = ', '.join(["handle: handle"] + signature_parts(params))
        names = ['handle'] + [p['name'] for p in params]
        code += (
            f"{pad}    @staticmethod\n"
            f"{pad}    def {method_name}({signature}){return_annotation(info)}:\n"
            f"{pad}        method = \"Pixera.{namespace_name}.{class_name}.{method_name}\"\n"
            f"{pad}        params = [{quoted(names)}]\n"
            f"{pad}        return [method, params, [{', '.join(names)}]]\n\n"
        )
    if not class_info['methods']:
        code += f"{pad}    pass\n\n"
    return code


def generate_python_code(api_data, revision=None):
    code_lines = [
        "# AUTO-GENERATED by 00-Pixera/03-API/_generate_api_functions.py - do not edit by hand.\n",
        f"# Pixera API revision {revision}\n\n",
        "from typing import Optional, List, Tuple\n\n",
        f"API_REVISION = {revision}\n\n",
    ]
    for type_name in collect_custom_types(api_data):
        code_lines.append(f"class {type_name}:\n    pass\n\n")
    code_lines.append("class API:\n")

    top_level_names = set()
    deferred = {}  # namespace leaf name -> [(kind, namespace_name, name, info)]

    for namespace_name, namespace_info in api_data.items():
        leaf = namespace_name.split('.')[-1]
        for function_name, info in namespace_info['functions'].items():
            if function_name in top_level_names:
                deferred.setdefault(leaf, []).append(('function', namespace_name, function_name, info))
                continue
            top_level_names.add(function_name)
            code_lines.append(function_code(namespace_name, function_name, info, 4))

        for class_name, class_info in namespace_info['classes'].items():
            if class_name in top_level_names:
                deferred.setdefault(leaf, []).append(('class', namespace_name, class_name, class_info))
                continue
            top_level_names.add(class_name)
            code_lines.append(class_code(namespace_name, class_name, class_info, 4))

    # Namespace holders for names that were already taken at the flat level.
    for leaf, entries in deferred.items():
        if leaf in top_level_names:
            raise ValueError(f"Namespace holder '{leaf}' clashes with an existing API name")
        top_level_names.add(leaf)
        code_lines.append(f"    class {leaf}:\n")
        for kind, namespace_name, name, info in entries:
            if kind == 'function':
                code_lines.append(function_code(namespace_name, name, info, 8))
            else:
                code_lines.append(class_code(namespace_name, name, info, 8))

    return ''.join(code_lines)


def main():
    print(f"Generating Python API file at {PATH_TO_FUNCTIONS}")
    version_directory = './'
    json_data = read_api_json(version_directory)
    print(f"Reading JSON file from {version_directory}")
    if not json_data:
        print("Failed to read JSON file.")
        return
    print("JSON file read successfully.")
    api_data = create_dictionary(json_data)
    if not api_data:
        print("Failed to organize JSON data.")
        return
    revision = read_api_revision(version_directory)
    print(f"JSON data organized successfully (revision {revision}).")
    python_code = generate_python_code(api_data, revision)
    with open(PATH_TO_FUNCTIONS, 'w', newline='\n') as file:
        file.write(python_code)
    shutil.copyfile(os.path.join(version_directory, "pixera_api.json"), PATH_TO_PACKAGE_JSON)
    print("Python API file generated successfully.")


if __name__ == "__main__":
    main()
