"""Run only the real callback extraction prefixes; never import Agency settings."""
import ast
import copy
import __future__
import json
import html
import os
import pathlib
import re
import socket
import sys
from contextlib import nullcontext
from types import ModuleType, SimpleNamespace
from urllib.parse import urlsplit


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
    name = "process_pitchlane_render_callback" if payload.get("event") == "VIDEO_RENDERED" else "process_pitchlane_viewed_callback"
    results[trigger] = namespace[name](None, payload)

# Execute the whole real DFY render path, including routing validation, unique
# existing-lead lookup and preserving PATCH. Only its HTTP/write boundary is fake.
payload = payloads["VIDEO_RENDERED"]
row = payload["video"]["originalRow"]
campaign = row["instantly_campaign_id"]
tag = row["dfyTag"]
email = row["email"]
existing_variables = {"dfyTag": tag, "subject": "Keep current subject", "unknown": "keep", "videoUrl": "", "thumbnailEmbed": ""}
state = {"calls": [], "guards": [], "routing_reads": 0}
routing_url = "https://app.agentur-consulting.de/api/dfy/internal/routing"
routing = {"close_fields": {"kunde": "cf_fixture_kunde", "signale": "cf_fixture_signale"}, "customers": [{
    "close_lead_id": "lead_customer", "tag_value": tag,
    "instantly_campaign_ids": [campaign], "instantly_inboxes": ["sender@example.invalid"],
    "pitchlane_keys": [payload["video"]["campaignId"]],
    "pitchlane_binding": {"pitchlane_campaign_id": payload["video"]["campaignId"], "instantly_campaign_id": campaign},
}]}


class Response:
    status_code = 200
    text = ""

    def __init__(self, data):
        self.data = data
        self.content = json.dumps(data).encode()

    def json(self):
        return self.data

    def raise_for_status(self):
        pass


class Client:
    def __init__(self, **_kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def get(self, url, **kwargs):
        assert url == routing_url and kwargs == {"headers": {"x-dfy-n8n-os-secret": "fixture-routing-secret"}, "follow_redirects": False}
        state["routing_reads"] += 1
        return Response(routing)

    def post(self, url, **kwargs):
        assert url == "https://api.instantly.ai/api/v2/leads/list"
        assert kwargs["json"] == {"campaign": campaign, "search": email, "limit": 10}
        state["calls"].append({"method": "POST", "path": urlsplit(url).path, "body": kwargs["json"]})
        return Response({"items": [{"id": "lead_fixture", "campaign": campaign, "email": email, "payload": existing_variables}], "next_starting_after": None})

    def patch(self, url, **kwargs):
        assert url == "https://api.instantly.ai/api/v2/leads/lead_fixture"
        state["calls"].append({"method": "PATCH", "path": urlsplit(url).path, "body": kwargs["json"]})
        return Response({"ok": True})


def guard(emails, **kwargs):
    state["guards"].append({"emails": emails, **kwargs})
    return nullcontext()


fake_httpx = SimpleNamespace(Client=Client, HTTPError=RuntimeError)
os.environ["DFY_ROUTING_URL"] = routing_url
os.environ["DFY_N8N_OS_SECRET"] = "fixture-routing-secret"
os.environ["WARM_PITCHLANE_AUTO_IMPORT_INSTANTLY"] = "1"
dfy_tree = ast.parse((root / "clients/dfy_platform.py").read_text())
dfy_module = ModuleType("agency_anreicherung.clients.dfy_platform")
dfy_module.__dict__.update({"os": os, "httpx": fake_httpx, "urlsplit": urlsplit})
dfy_selected = [node for node in dfy_tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))]
exec(compile(ast.fix_missing_locations(ast.Module(body=dfy_selected, type_ignores=[])), "isolated-dfy-routing", "exec", flags=__future__.annotations.compiler_flag), dfy_module.__dict__)
sys.modules[dfy_module.__name__] = dfy_module
namespace.update({"__package__": "agency_anreicherung", "html": html, "os": os, "httpx": fake_httpx,
    "INSTANTLY_BASE_URL": "https://api.instantly.ai/api/v2", "guarded_instantly_lead_write": guard,
    "InstantlyWriterReservationError": type("InstantlyWriterReservationError", (RuntimeError,), {})})
normal_tree = ast.parse((root / "normalization.py").read_text())
normal_constants = [node for node in normal_tree.body if isinstance(node, ast.Assign)
    and any(isinstance(target, ast.Name) and target.id in {"_BRACKETED_AT", "_BRACKETED_DOT", "_SPACE_AT", "_AT_SPACES"} for target in node.targets)]
instant = functions(root / "clients/instantly.py")
dfy_functions = [callbacks[name] for name in ["process_pitchlane_render_callback", "_process_warm_pitchlane_render_callback",
    "_is_warm_pitchlane_row", "_warm_instantly_campaign_ids", "_warm_pitchlane_thumbnail_embed", "_warm_pitchlane_link_html",
    "_warm_pitchlane_custom_variables", "_warm_existing_instantly_leads", "_log_warm_pitchlane_render_callback"]]
dfy_functions += [instant[name] for name in ["auth_headers", "lead_variables", "patch_lead_variables", "_instant_custom_variables"]]
dfy_functions += normal_constants + [normalization["_normalize_host"], normalization["normalize_email"]]
exec(compile(ast.fix_missing_locations(ast.Module(body=dfy_functions, type_ignores=[])), "isolated-agency-dfy-render", "exec", flags=__future__.annotations.compiler_flag), namespace)
settings = SimpleNamespace(supabase_db_url=None, require=lambda name: "fixture-instantly-key" if name == "instantly_api_key" else offline())
state["result"] = namespace["process_pitchlane_render_callback"](settings, payload)
state["existing_variables"] = existing_variables
results["DFY_CALLBACK"] = state
json.dump(results, sys.stdout, ensure_ascii=False)
