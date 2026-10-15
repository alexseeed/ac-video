"""Run only the real callback extraction prefixes; never import Agency settings."""
import ast
import copy
import __future__
import json
import pathlib
import re
import socket
import sys


def offline(*args, **kwargs):
    raise RuntimeError("compat_network_disabled")


socket.socket = offline
socket.create_connection = offline


def functions(path):
    tree = ast.parse(pathlib.Path(path).read_text())
    # Last definition wins, matching ordinary Python module execution.
    return {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}


root = pathlib.Path(sys.argv[1]) / "src/agency_anreicherung"
callbacks = functions(root / "clay_callback.py")
normalization = functions(root / "normalization.py")
clay_tree = ast.parse((root / "clients/clay.py").read_text())
clay_class = next(n for n in clay_tree.body if isinstance(n, ast.ClassDef) and n.name == "ClayWebhookClient")
extract_email = next(n for n in clay_class.body if isinstance(n, ast.FunctionDef) and n.name == "extract_email")
clay_class.body = [extract_email]


def prefix(name, stop_name, result_expression):
    function = copy.deepcopy(callbacks[name])
    for index, statement in enumerate(function.body):
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target] if isinstance(statement, ast.AnnAssign) else []
        if any(isinstance(t, ast.Name) and t.id == stop_name for t in targets):
            function.body = function.body[:index] + [ast.Return(value=ast.parse(result_expression, mode="eval").body)]
            return function
    raise RuntimeError("Agency extraction boundary changed: " + name)


render = prefix("process_pitchlane_render_callback", "warm_result", "{'email': email, 'video_url': video_url, 'thumbnail_embed': thumbnail, 'merged': merged}")
viewer = prefix("process_pitchlane_viewed_callback", "history_subject", "{'event': event, 'email': email, 'video_url': video_url, 'company_id': explicit_company_id, 'person_id': explicit_person_id, 'merged': merged}")
selected = [normalization["stable_text"], clay_class]
selected += [callbacks[name] for name in ["_warm_text", "_pick_text", "_uuid_or_none", "_instantly_payload_parts", "_is_callback_healthcheck", "_pitchlane_render_row"]]
selected += [render, viewer]
module = ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[]))
namespace = {"re": re}
exec(compile(module, "isolated-agency-extraction", "exec", flags=__future__.annotations.compiler_flag), namespace)
payloads = json.loads(pathlib.Path(sys.argv[2]).read_text())
results = {}
for trigger, payload in payloads.items():
    name = "process_pitchlane_render_callback" if trigger == "VIDEO_RENDERED" else "process_pitchlane_viewed_callback"
    results[trigger] = namespace[name](None, payload)
json.dump(results, sys.stdout, ensure_ascii=False)
