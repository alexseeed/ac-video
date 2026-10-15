"""AST-isolate the real Agency CSV parsing code, without settings or HTTP imports."""
import ast
import __future__
from collections import Counter
import copy
import html
import json
import pathlib
import socket
import sys


def offline(*args, **kwargs):
    raise RuntimeError("compat_network_disabled")


socket.socket = offline
socket.create_connection = offline
tree = ast.parse(pathlib.Path(sys.argv[1]).read_text())
functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
selected = [functions[name] for name in ["stable_text", "rendered_values", "row_view", "thumbnail_embed", "pitchlane_link_html"]]
main = functions["main"]
start = next(index for index, node in enumerate(main.body) if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "by_email")
end = next(index for index, node in enumerate(main.body) if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name) and node.value.func.id == "write_csv")
assert end > start, "Agency export extraction boundary changed"
# Preserve the exact by-email matching and ready/pending loops from main().
parser = ast.parse("def export_preview(videos, source_rows):\n    pass\n").body[0]
parser.body = copy.deepcopy(main.body[start:end])
parser.body.append(ast.Return(value=ast.parse("{'ready': ready, 'pending': pending, 'status_counts': dict(status_counts)}", mode="eval").body))
selected.append(parser)
namespace = {"Counter": Counter, "html": html}
module = ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[]))
exec(compile(module, "isolated-agency-csv-export", "exec", flags=__future__.annotations.compiler_flag), namespace)
response = json.loads(pathlib.Path(sys.argv[2]).read_text())
source_rows = json.loads(pathlib.Path(sys.argv[3]).read_text())
result = namespace["export_preview"](response["videos"], source_rows)
result["meta"] = {key: response[key] for key in ["count", "renderedCount"]}
json.dump(result, sys.stdout, ensure_ascii=False)
