"""Run from the project root with python3 -IB tests/check_post_dispatch.py.

Exercise CockpitHandler and run_action over a Unix socket pair. Dependency methods
are autospecced from the backend and its sibling project-0062 source declarations.
All mutable fixtures live in a new standard temporary directory for each run.
"""
import ast
import copy
import datetime as dt
import http.client
import http.server
import json
import mimetypes
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import types
from contextlib import ExitStack, contextmanager
from unittest.mock import create_autospec, patch

PROJECT = Path(__file__).resolve().parents[1]
BACKEND = PROJECT / "backend"
INTEGRATIONS = PROJECT.parent / "project-0062-个人AI任务中心/integrations"
MODULES = ("agent_dispatch_gateway agent_task_guard alert_dispatcher benchmark_auto_updater billing_ledger book_fan capability_router cleanup_center magpie_control chatgpt_oauth_pool codex_continuity codex_self_evolve collectors dsh_cockpit_runtime feishu_hub_push "
           "gateway_proxy_engine hardware_history hermes_incident_bus interflow_bus live_request_events login_hub macos_settings magpie_optimizer mini_probe model_benchmarks model_evaluation model_failover "
           "need_radar_rsi network_control night_quiet_mode optional_dependencies otp_automator personal_benchmark_studio quick_note_agent sleepless_control super_agent_dispatcher sync_evolve_bus system_telemetry topology_registry upstream_repo_watcher v2_collectors v2_operations v2_runtime").split()
SOURCE = (BACKEND / "server.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
ACTION = next(n for n in TREE.body if getattr(n, "name", None) == "run_action")
ACTUAL_PATHS = {n.comparators[0].value for n in ast.walk(ACTION)
                if isinstance(n, ast.Compare) and isinstance(n.left, ast.Name) and n.left.id == "action_path"
                and isinstance(n.ops[0], ast.Eq) and isinstance(n.comparators[0], ast.Constant)}
FACADE = {name: types.ModuleType(name) for name in MODULES}
FACADE["optional_dependencies"].optional_module = lambda name, defaults=None: FACADE[name]
FACADE["optional_dependencies"].dependency_available = lambda _module: True
FACADE["optional_dependencies"].unavailable_receipt = lambda dependency: {
    "ok": False,
    "reason": "external_dependency_unavailable",
    "dependency": dependency,
}
REGISTRY = {}
SOURCES = {}
EVENT = "sync_evolve_bus.BUS.emit_change"
CACHE = "collectors.invalidate_cache"
INCIDENT = "hermes_incident_bus.BUS.report_incident"
DENIED = []
BAD = []
COVERAGE = {}
TOTAL = 0
ABSENT = object()
EXPECTED_ROUTES = 114
BASELINE_CASES = 292


def api_spec(name):
    """Autospec the actual function bytecode, without executing a dependency's module initializer or defaults."""
    if name in REGISTRY:
        return REGISTRY[name]
    module, *attr = name.split(".")
    if module not in SOURCES:
        paths = (folder / (module + ".py") for folder in (BACKEND, INTEGRATIONS / "personal-suite", INTEGRATIONS / "agent-evolve"))
        file = next((p for p in paths if p.is_file()), None)
        if file is None:
            raise FileNotFoundError(f"Missing source for {module} in backend or the sibling project-0062 integrations")
        source = file.read_text(encoding="utf-8")
        SOURCES[module] = ast.parse(source), compile(source, str(file), "exec", dont_inherit=True)
    tree, code = SOURCES[module]
    target = FACADE[module]
    nodes = tree.body
    if len(attr) == 2:
        singleton, method = attr
        bindings = {t.id: n.value.func.id for n in nodes if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                    and isinstance(n.value.func, ast.Name) for t in n.targets if isinstance(t, ast.Name)}
        cls = next(n for n in nodes if isinstance(n, ast.ClassDef) and n.name == bindings[singleton])
        nodes = cls.body
        code = next(c for c in code.co_consts if isinstance(c, types.CodeType) and c.co_name == cls.name)
        if not hasattr(target, singleton):
            setattr(target, singleton, types.SimpleNamespace())
        target = getattr(target, singleton)
    else:
        method, = attr
    node = next((n for n in nodes if isinstance(n, ast.FunctionDef) and n.name == method), None)
    if node is None:
        raise RuntimeError("missing declared method: " + name)
    code = next(c for c in code.co_consts if isinstance(c, types.CodeType) and c.co_name == method)
    originals = types.FunctionType(code, {}, method, (None,) * len(node.args.defaults))
    originals.__kwdefaults__ = {a.arg: None for a, d in zip(node.args.kwonlyargs, node.args.kw_defaults) if d is not None}
    spec = types.MethodType(originals, target) if len(attr) == 2 else originals
    mock = create_autospec(spec, spec_set=True)
    setattr(target, method, mock)
    REGISTRY[name] = mock
    return mock


@contextmanager
def guard(root):
    stdlib = Path(os.__file__).resolve().parent
    active = True

    def audit(event, args):
        if not active:
            return
        if event == "socket.__new__":
            if args[1] in (-1, socket.AF_UNIX):
                return
        elif event == "open":
            p = args[0]
            if isinstance(p, int):
                return
            p = Path(os.path.realpath(os.fsdecode(p)))
            if p.is_relative_to(root) or (p.is_relative_to(stdlib) and "site-packages" not in p.parts
                                          and p.suffix in (".py", ".pyc", ".so") and not args[2] & (os.O_WRONLY | os.O_RDWR)):
                return
        elif event in {"os.mkdir","os.remove","os.rmdir","os.rename","os.link","os.symlink","os.chmod","os.chown"}:
            affected = args[:2] if event in {"os.rename","os.link","os.symlink"} else args[:1]
            if all(isinstance(p, (str, bytes)) and Path(os.path.realpath(os.fsdecode(p))).is_relative_to(root) for p in affected):
                return
        elif event not in {"socket.bind", "socket.connect", "socket.sendto", "socket.getaddrinfo",
                           "subprocess.Popen", "sqlite3.connect", "os.system", "os.posix_spawn", "os.fork",
                           "os.exec", "os.kill", "ctypes.dlopen"}:
            return
        DENIED.append(event)
        raise PermissionError("isolated smoke boundary")
    sys.addaudithook(audit)
    try:
        yield
    finally:
        active = False  # TemporaryDirectory uses dirfd-relative paths during cleanup.


def http_post(path, body):
    raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
    with ExitStack() as stack:
        client, handler = socket.socketpair()
        stack.enter_context(client)
        stack.enter_context(handler)
        client.settimeout(2)
        handler.settimeout(2)
        headers = (f"POST {path}?audit=1 HTTP/1.1\r\nHost: audit.invalid\r\nConnection: close\r\n"
                   f"Content-Type: application/json\r\nContent-Length: {len(raw)}\r\n\r\n").encode("ascii")
        client.sendall(headers + raw)
        client.shutdown(socket.SHUT_WR)
        SERVER.CockpitHandler(handler, ("127.0.0.1", 0), types.SimpleNamespace())
        with http.client.HTTPResponse(client) as res:
            res.begin()
            data = res.read()
            assert int(res.getheader("Content-Length")) == len(data)
            assert res.getheader("Content-Type").split(";")[0] == "application/json"
            return res.status, json.loads(data)


def call(name, args=(), kwargs=None, result=None):
    return (name, tuple(args), kwargs or {}, result)


def case(path, label, body, calls, want, status=200, check=None, count=True, forbidden=()):
    global TOTAL
    path = "/api/" + path
    TOTAL += 1
    success = want.get("ok") is True
    if count:
        COVERAGE.setdefault(path, set()).add(success)
    seen = []
    events = []
    faults = []

    def side_effect(name):
        def translate(*args, **kwargs):
            if len(seen) < len(calls) and name == calls[len(seen)][0]:
                _, expected_args, expected_kwargs, value = calls[len(seen)]
                seen.append(name)
                if expected_args != args or expected_kwargs != kwargs:
                    faults.append("wrong arguments for " + name)
                if isinstance(value, BaseException):
                    raise value
                return copy.deepcopy(value)
            for forbidden_name, _, _, value in forbidden:
                if forbidden_name == name:
                    faults.append("unexpected dispatch " + name)
                    return copy.deepcopy(value)
            if name == EVENT:
                events.append(args[0])
                return {}
            if name == CACHE:
                return None
            if name == INCIDENT and not success and not path.startswith("/api/hermes-incidents"):
                if (args or kwargs.get("endpoint") != path or not kwargs.get("error") or
                        kwargs.get("source") not in ("cockpit-action", "cockpit-post") or
                        kwargs.get("host") not in ("book", "mini")):
                    faults.append("wrong incident metadata")
                return {"ok": True}
            faults.append("unexpected call " + name)
            raise RuntimeError("unexpected action")
        return translate

    for name, mock in REGISTRY.items():
        mock.side_effect = side_effect(name)
    try:
        code, data = http_post(path, body)
        if seen != [c[0] for c in calls]:
            faults.append("dispatch " + repr(seen) + " expected " + repr([c[0] for c in calls]))
        if code != status:
            faults.append(f"HTTP {code} expected {status}")
        # An absent marker is used for fields that must be removed by the HTTP boundary.
        if not isinstance(data, dict):
            faults.append("response is not an object")
        else:
            for key, expected in want.items():
                if expected is ABSENT:
                    matches = key not in data
                elif isinstance(expected, type):
                    matches = key in data and type(data[key]) is expected
                else:
                    matches = key in data and type(data[key]) is type(expected) and data[key] == expected
                if not matches:
                    faults.append(f"{key}={data.get(key)!r} expected {expected!r}" if key in ("ok","app","reason","mini_pushed")
                                  else "incorrect field " + key)
            allowed = {key for key, expected in want.items() if expected is not ABSENT}
            if set(data) - allowed:
                faults.append("unexpected response fields: " + ",".join(sorted(set(data) - allowed)))
            if not success and events:
                faults.append("success broadcast " + ",".join(events))
            if check:
                check(data)
    except Exception as err:
        faults.append("smoke assertion " + type(err).__name__ + " " + str(err)[:180])
    if faults:
        BAD.append((path, label, faults))


def direct(path, method, body, args, kwargs, fields, *, fail=None):
    success = {"ok": True, **fields}
    case(path, "success", body, [call(method, args, kwargs, success)], success)
    if isinstance(fail, dict):
        failure = {"ok": False, **fail}
        case(path, "refused", body, [call(method, args, kwargs, failure)], failure)
    elif fail == "exception":
        case(path, "dependency error", body, [call(method, args, kwargs, OSError("fixture"))],
             {"ok": False, "reason": "backend_action_failed"}, 500)
    else:
        failure = {"ok": False, "reason": "fixture_unavailable"}
        case(path, "refused", body, [call(method, args, kwargs, failure)], failure)



def direct_cases():
    # The request/expected-call pairs are maintained independently of the server's if-chain.
    scenario = "codex_continuity.set_default_scenario"
    case("actions/codex-failover-scenario", "valid", {"scenario":"quant"},
         [call(scenario, ("quant",), result={"ok":True,"scenario":"quant"}),
          call(CACHE, ("model_failover",)), call(CACHE, ("resp:model_benchmarks",))],
         {"ok":True,"scenario":"quant"})
    case("actions/codex-failover-scenario", "invalid", {"scenario":"missing"},
         [call(scenario, ("missing",), result=ValueError("invalid_scenario"))],
         {"ok":False,"reason":"invalid_action_parameters"}, 400)
    direct("actions/mini-fan-ui", "collectors.open_mini_fan_ui", {}, (), {},
           {"status": "opened", "transport": "thunderbolt"}, fail={"status": "unknown"})
    cc = "magpie_control."
    ap = {"app_type": "gemini", "provider_id": "fixture"}
    ag = ("gemini", "fixture")
    bk = {"backup": "fixture-backup"}
    ident = {"id": "fixture", "app_type": "gemini", **bk}
    def c(path, function, body, args, kw, result):
        direct("magpie/" + path, cc + function, body, args, kw, result)
    c("switch-provider","switch_provider",ap,ag,{},dict(**ap,provider_name="sample",**bk))
    changes = dict(in_failover_queue=False,cost_multiplier=2,limit_daily_usd=3,limit_monthly_usd=5)
    c("update-provider","update_provider_settings",{**ap,**changes},ag,changes,{"updated":["cost_multiplier"],**bk})
    c("proxy-config","update_proxy_config",{"app_type":"gemini","updates":{"enabled":False}},
      ("gemini",{"enabled":False}),{},{"app_type":"gemini",**bk})
    matrix = dict(table="mcp_servers",id="m",agent_col="enabled_gemini",enabled=False)
    c("toggle-matrix","toggle_matrix_cell",matrix,("mcp_servers","m","enabled_gemini",False),{},dict(**matrix,**bk))
    c("probe","probe_provider_endpoint",ap,ag,{},dict(provider="sample",host="example.invalid",status_code=200,latency_ms=2))
    c("create-provider","create_provider",dict(**ap,name="样本",base_url="https://example.invalid",default_model="model-a",notes="N"),
      (*ag,"样本","https://example.invalid","model-a","N"),{},ident)
    c("clone-provider","clone_provider",dict(app_type="gemini",source_id="a",new_id="b",new_name="B"),
      ("gemini","a","b","B"),{},dict(ident,id="b"))
    c("delete-provider","delete_provider",ap,ag,{},ident)
    c("update-pricing","update_model_pricing",
      dict(model_id="m",input_cost="1.1",output_cost="2.2",cache_read_cost="0",cache_creation_cost="",display_name="M"),
      ("m",1.1,2.2,0.0,None,"M"),{},dict(model_id="m",created=False,**bk))
    c("delete-pricing","delete_model_pricing",{"model_id":"m"},("m",),{},dict(model_id="m",**bk))
    c("set-mode","set_app_mode",dict(app_type="gemini",effective_mode="stack",proxy_route="p",stack_members=["p","q"]),
      ("gemini","stack"),dict(proxy_route="p",stack_members=["p","q"]),dict(app_type="gemini",effective_mode="stack",live_state={"apps":{}}))
    c("reset-health","reset_provider_health",ap,ag,{},dict(**ap,**bk))
    c("upsert-mcp","upsert_mcp_server",dict(id="m",name="M",description="D",server_type="stdio",command="fixture",
          args="one two",url="",enabled_agents={"gemini":False}),
      ("m","M","D","stdio","fixture",["one","two"],"",{"gemini":False}),{},dict(id="m",created=True,**bk))
    c("delete-mcp","delete_mcp_server",{"id":"m"},("m",),{},dict(id="m",**bk))
    c("toggle-skill-repo","toggle_skill_repo",dict(owner="fixture",name="sample",enabled=False),
      ("fixture","sample",False),{},dict(owner="fixture",name="sample",enabled=False,**bk))
    c("update-slot","update_claude_desktop_slot",dict(slot_model="a",target_model="b"),("a","b"),{},{"slots":{"a":"b"}})
    c("delete-prompt","delete_prompt",dict(prompt_id="n",app_type="gemini"),("n","gemini"),{},dict(ident,id="n"))
    c("add-harness","add_harness",dict(app_id="h",display_name="H",protocol="openai",default_base_url="https://example.invalid",
      default_model="m",config_path="synthetic"),("h","H","openai","https://example.invalid","m","synthetic"),{},dict(app_type="h",display_name="H",**bk))
    c("upsert-prompt","upsert_prompt",dict(prompt_id="n",app_type="gemini",name="N",content="fixture",enabled=False),
      ("n","gemini","N","fixture",False),{},dict(ident,id="n"))
    c("probe-all","probe_all_providers",{"app_type":"gemini"},("gemini",),{},dict(total=1,reachable=1,results=[{"ok":True}]))

    settings = {"privacy_masking":{"enabled":False}}
    group = {"id":"group/test","name":"测试组"}
    direct("magpie/settings","magpie_optimizer.update_settings",settings,(settings,),{},{"config":settings},fail="exception")
    direct("magpie/group/upsert","magpie_optimizer.upsert_routing_group",group,(group,),{},dict(group=group,routing_groups=[group]))
    direct("magpie/group/delete","magpie_optimizer.delete_routing_group",{"id":"group/test"},("group/test",),{},
           dict(removed=1,routing_groups=[]),fail="exception")
    direct("magpie/profile/save","magpie_optimizer.save_current_profile",dict(name="sample",desc="D"),("sample","D"),{},dict(profile={"id":"s"},profiles=[]))
    direct("magpie/profile/apply","magpie_optimizer.apply_profile",{"id":"s"},("s",),{},
           dict(profile_id="s",profile_name="sample",applied=["gemini"],failed=[]))
    direct("actions/launch-app","system_telemetry.launch_local_app",{"app_name":"fixture"},("fixture",),{},{"app_name":"fixture"})
    msg = dict(from_node="src",to_node="dst",cmd="message",message="合成消息",push_feishu=False,app_name="sample")
    direct("interflow/dispatch","interflow_bus.dispatch_interflow",msg,(),msg,dict(entry={"id":"n"},summary="ok",extra={}),
           fail=dict(entry={"status":"err"},summary="fixture failed",extra={}))
    ctrl = "sleepless_control.CONTROLLER."
    opts=dict(duration_minutes=7,keep_display=False,prevent_lid_sleep=False,source="fixture")
    direct("sleepless/enable",ctrl+"enable",dict(opts,duration_minutes="7"),(),opts,{"status":{"active":True}},fail=dict(error="fixture",status={"active":False}))
    direct("sleepless/disable",ctrl+"disable",{"reason":"sample"},(),{"reason":"sample"},{"status":{"active":False}},fail=dict(error="fixture",status={"active":True}))
    prefs={"keep_display":False}
    direct("sleepless/prefs",ctrl+"update_prefs",prefs,(prefs,),{},dict(prefs=prefs,active=False),fail="exception")
    direct("sleepless/clear-history",ctrl+"clear_history",{},(),{},{"status":{"history":[]}},fail="exception")
    policy={"threshold":1}
    direct("actions/evolution-policy","v2_collectors.save_evolution_policy",policy,(policy,),{},{"policy":policy},fail="exception")
    direct("sync-bus/config","sync_evolve_bus.BUS.update_tier",dict(tier_id="stock_realtime",mode="scheduled",interval_sec=30),
           ("stock_realtime",),dict(mode="scheduled",interval_sec=30),{"status":{"tiers":[]}})
    direct("sync-bus/trigger","sync_evolve_bus.BUS.trigger_now",{"tier_id":"hw_net"},("hw_net",),{},{"status":{"version":3}})
    direct("actions/quant-evolve","v2_collectors.trigger_quant_self_evolve",{"mode":"quick_audit"},("quick_audit",),{},
           {"run":{"ok":True,"mode":"quick_audit"}},fail={"run":{"ok":False}})
    direct("network/switch-wifi","network_control.switch_wifi",dict(host="mini",ssid="sample"),("mini","sample",""),{},
           dict(host="mini",ssid="sample",message="fixture"))
    direct("network/wifi-power","network_control.toggle_wifi_power",dict(host="book",on=False),("book",False),{},
           dict(host="book",power_on=False,message="fixture"))
    router="capability_router."
    direct("actions/route-test",router+"resolve_route",{"query":"fixture"},("fixture",),{},dict(domain="fixture",primary={},fallbacks=[]))
    direct("actions/route-reset-circuit",router+"record_outcome",dict(domain="d",channel_id="c"),("d","c"),{"ok":True},
           dict(domain="d",channel_id="c",recorded_ok=True,circuit_tripped=False,health={}))
    direct("actions/rsi-run",router+"run_daily_rsi",{"check_registry":False},(),{"check_registry":False},
           dict(new_proposals_count=0,pending_proposals_total=0,new_proposals=[]),fail="exception")
    direct("actions/rsi-promote",router+"promote_proposal",{"proposal_id":"pr"},("pr",),{},dict(proposal_id="pr",domain="d",new_primary="p",demoted_fallback="q",order=["p","q"]))
    direct("actions/rsi-reject",router+"reject_proposal",dict(proposal_id="pr",reason="fixture"),("pr",),{"reason":"fixture"},dict(proposal_id="pr",status="rejected"))
    need="need_radar_rsi."
    direct("actions/need-scan",need+"run_daily_need_radar",dict(hours="12",use_llm=False),(),dict(hours=12,use_llm=False),
           dict(new_needs_count=0,new_needs=[],pending_needs_total=0),fail="exception")
    direct("actions/need-approve",need+"approve_need",{"need_id":"n"},("n",),{},dict(need_id="n",decision="approved",build_brief={}))
    direct("actions/need-reject",need+"reject_need",dict(need_id="n",reason="fixture"),("n",),{"reason":"fixture"},dict(need_id="n",status="rejected"))
    evo="codex_self_evolve."
    for action,method,extra,kw,fields in [
        ("promote","promote_instinct",{"target_doc":"auto"},{"target_doc":"auto"},{"promoted_to":"fixture"}),
        ("reject","reject_instinct",{"reason":"fixture"},{"reason":"fixture"},{"status":"rejected"})]:
        direct("actions/instinct-action",evo+method,dict(action=action,id="i",**extra),("i",),kw,dict(id="i",**fields),fail=dict(error="fixture",id="i"))
    for action,method,details in [("approve","approve_skill_patch",{"backup_path":"fixture"}),
                                  ("rollback","rollback_skill_patch",{"restored_from":"fixture"})]:
        direct("actions/skill-patch-action",evo+method,dict(action=action,id="i"),("i",),{},dict(id="i",skill="S",**details),fail=dict(error="fixture",id="i"))
    direct("actions/quick-capture","quick_note_agent.capture_note",dict(text=" synthetic ",kind="note",sync_apple=False),
           ("synthetic",),dict(kind="note",source="cockpit",sync_apple=False),dict(routed="note",matched_keywords=[],file="fixture"),fail={"error":"fixture"})
    direct("actions/login-launch","login_hub.launch_login_target",dict(target_id="feishu",mode="web"),
           ("feishu","web"),{},dict(target="feishu",mode="web",summary="fixture"),fail=dict(reason="unknown_login_target"))
    direct("actions/cache-optimizer-config","gateway_proxy_engine.save_cache_optimizer_config",dict(enabled=True),
           ({"enabled":True},),{},dict(config={"enabled":True}),fail=dict(reason="fixture"))
    direct("actions/dsh-run","dsh_cockpit_runtime.run_dsh_command",dict(prompt="check",timeout=30),
           ("check",),dict(timeout=30),dict(profile="fleet-cockpit",reply="ok"),fail=dict(reason="dsh_timeout"))
    direct("actions/dsh-web-start","dsh_cockpit_runtime.ensure_dsh_web_workbench",dict(open_browser=True),
           (),dict(open_browser=True),dict(running=True,url="http://127.0.0.1:20003"),fail=dict(reason="dsh_not_installed"))
    direct("actions/super-agent-dispatch","super_agent_dispatcher.create_dispatch_plan",
           dict(task="check",harness="codex",model="gpt-6.1-sol",target_paths=["a.py"],isolate_worktree=True,execute=False,notify_feishu=False,source="ui"),
           ("check",),dict(source="ui",use_llm=False,notify_feishu=False,harness="codex",model="gpt-6.1-sol",device="",target_paths=["a.py"],isolate_worktree=True,execute=False),
           dict(entry={"task_id":"SA-1"}),fail=dict(reason="empty_task"))
    direct("actions/billing-open","billing_ledger.open_billing_url",dict(id="qinglan",mode="pay"),
           ("qinglan",),dict(mode="pay"),dict(id="qinglan",mode="pay",url="https://qinglanapi.top/purchase"),fail=dict(reason="unknown_billing_target"))
    direct("actions/billing-alert","billing_ledger.check_and_notify_alerts",dict(force=True),
           (),dict(force=True),dict(sent=True,alert_count=1),fail=dict(reason="no_billing_alerts"))
    direct("actions/ledger-open-obsidian","billing_ledger.open_obsidian_ledger",dict(month="2026-11"),
           ("2026-11",),{},dict(file="fixture.md"),fail=dict(reason="open_failed"))


class EndsWith:
    def __init__(self, tail):
        self.tail = tail
    def __eq__(self, value):
        return isinstance(value, str) and value.endswith(self.tail)


def composite_cases(root):
    internal = {"ok": False, "reason": "backend_action_failed"}
    mask = "magpie_optimizer.mask_text"
    args, kw = ("测试文本",), dict(record=False,app_type="sandbox",target="preview")
    masked = dict(ok=True,masked="示例",count=1,findings=[{"kind":"CUSTOM"}])
    case("magpie/mask-test","preview filters restoration map",{"text":"测试文本"},
         [call(mask,args,kw,{**masked,"restore_map":{"fixture":"synthetic"}})],{**masked,"restore_map":ABSENT})
    case("magpie/mask-test","mask error",{"text":"测试文本"},[call(mask,args,kw,OSError("fixture"))],internal,500)

    scan, push = "codex_self_evolve.run_evolution_scan", "codex_self_evolve.push_snapshot_to_mini"
    scan_args = {"hours":168}
    summary = {"ok":True,"rollouts_scanned":2,"new_instincts":0}
    path = "actions/codex-evolve-scan"
    case(path,"scan and sync",{"hours":999},[call(scan,(),scan_args,summary),call(push,result=True)],dict(summary,mini_pushed=True))
    case(path,"scan error",{"hours":999},[call(scan,(),scan_args,OSError("fixture"))],internal,500)
    case(path,"Mini push refused",{"hours":999},[call(scan,(),scan_args,summary),call(push,result=False)],
         dict(summary,ok=False,mini_pushed=False))

    key = "quick_note_agent.add_keyword"
    tax = "quick_note_agent.load_keyword_taxonomy"
    body = {"category":"cat","keyword":"fixture"}
    entry = {"ok":True,"category":"cat","added":True,"keyword":"fixture","total_in_category":1}
    case("actions/keyword-add","with taxonomy",body,[call(key,("cat","fixture"),result=entry),call(tax,result={"cat":["fixture"]})],
         dict(entry,taxonomy={"cat":["fixture"]}))
    no = {"ok":False,"error":"fixture"}
    case("actions/keyword-add","invalid category",body,[call(key,("cat","fixture"),result=no)],no)

    q="quick_note_agent."
    analysis={"hits":[],"datetime":None,"has_link":False}
    case("actions/quick-capture","preview",{"text":" text ","kind":"note","preview":True},
         [call(q+"analyze_keywords",("text",),result=analysis),call(q+"classify_note",("text",),{"explicit_kind":"note"},"note")],
         {"ok":True,"preview":True,"routed":"note","analysis":analysis})
    case("actions/quick-capture","empty",{"text":"  "},[],{"ok":False,"reason":"empty_text"})
    for path,reason in [("actions/instinct-action","unknown_instinct_action"),("actions/skill-patch-action","unknown_skill_patch_action")]:
        case(path,"invalid command",{"action":"n/a"},[],dict(ok=False,reason=reason,action="n/a"))

    card="feishu_hub_push."
    conf={"fixture":1}
    built={"elements":[]}
    send_args={"cfg":conf}
    for kind,target,builder,args in [
            ("welcome","dm","build_welcome_hub_card",(conf,)),("horizon","horizon","build_horizon_digest_card",()),
            ("approval","approval","build_approval_card",())]:
        steps=[call(card+"load_hub_config",result=conf),call(card+builder,args,result=built)]
        for ok in (True,False):
            output={"ok":ok,"target":target,"transport":"fixture",**({"message_id":"sample"} if ok else {"error":"fixture"})}
            case("actions/feishu-push",kind+"/"+str(ok),{"kind":kind},
                 [*steps,call(card+"send_card",(target,built),send_args,output)],output)
    for ok in (True,False):
        bundle=dict(ok=ok,approval_push={"ok":ok},horizon_push={"ok":True})
        case("actions/feishu-push","daily bundle",{"kind":"daily_all"},
             [call(card+"load_hub_config",result=conf),call(card+"push_daily_bundle",result=bundle)],bundle)
    case(
        "actions/feishu-push", "unknown explicit kind", {"kind": "fixture-unknown"}, [],
        {"ok": False, "reason": "unknown_push_kind"},
        forbidden=[
            call(card + "load_hub_config", result=conf),
            call(card + "build_approval_card", result=built),
            call(card + "send_card", result={"ok": True, "target": "approval"}),
        ],
    )
    case(
        "actions/oauth-pool-sync","sync and status",{},
        [call("chatgpt_oauth_pool.sync_from_local_files",(),{},dict(ok=True,imported=1,changed=True,total=1)),
         call("chatgpt_oauth_pool.get_pool_status",(),{},dict(ok=True,total=1,healthy=1,accounts=[]))],
        dict(ok=True,imported=1,changed=True,total=1,pool=dict(ok=True,total=1,healthy=1,accounts=[])),
    )
    case(
        "actions/oauth-pool-sync","sync error",{},
        [call("chatgpt_oauth_pool.sync_from_local_files",(),{},OSError("fixture"))],
        internal,500,
    )
    case(
        "actions/oauth-pool-sync","sync refused",{},
        [call("chatgpt_oauth_pool.sync_from_local_files",(),{},dict(ok=False,reason="fixture")),
         call("chatgpt_oauth_pool.get_pool_status",(),{},dict(ok=True,total=0,healthy=0,accounts=[]))],
        dict(ok=False,reason="fixture",pool=dict(ok=True,total=0,healthy=0,accounts=[])),
    )
    case(
        "actions/super-agent-dispatch","confirm dispatch",{"action":"confirm","task_id":"SA-1"},
        [call("super_agent_dispatcher.confirm_dispatch",("SA-1",),{},dict(ok=True,task_id="SA-1",status="confirmed_dispatched"))],
        dict(ok=True,task_id="SA-1",status="confirmed_dispatched"),
    )
    case(
        "actions/agent-lock","status",{"action":"status"},
        [call("agent_task_guard.get_locks_status",(),{},dict(ok=True,active_count=0,leases=[]))],
        dict(ok=True,active_count=0,leases=[]),
    )
    case(
        "actions/agent-lock","check conflict",{"action":"check","agent":"dsh","paths":["a.py"],"task_id":"T1"},
        [call("agent_task_guard.check_conflict",("dsh",["a.py"]),{"task_id":"T1"},dict(ok=True,conflict=False,conflicts=[]))],
        dict(ok=True,conflict=False,conflicts=[]),
    )
    case(
        "actions/agent-lock","acquire lease",{"action":"acquire","agent":"dsh","paths":["a.py"],"task_id":"T1","ttl_sec":300,"note":"n"},
        [call("agent_task_guard.acquire_lease",("dsh",["a.py"]),{"task_id":"T1","ttl_sec":300,"note":"n"},dict(ok=True,conflict=False,lease={"lease_id":"L1"}))],
        dict(ok=True,conflict=False,lease={"lease_id":"L1"}),
    )
    case(
        "actions/agent-lock","acquire conflict",{"action":"acquire","agent":"dsh","paths":["a.py"],"task_id":"T2","ttl_sec":300,"note":"n"},
        [call("agent_task_guard.acquire_lease",("dsh",["a.py"]),{"task_id":"T2","ttl_sec":300,"note":"n"},dict(ok=False,conflict=True,reason="agent_write_conflict"))],
        dict(ok=False,conflict=True,reason="agent_write_conflict"),
    )
    case(
        "actions/agent-lock","release lease",{"action":"release","agent":"dsh","lease_id":"L1","task_id":"T1","force":True},
        [call("agent_task_guard.release_lease",("L1",),{"task_id":"T1","agent":"","force":True},dict(ok=True,released_count=1))],
        dict(ok=True,released_count=1),
    )

    for op,local,url in [("self-heal-run","run_local_self_heal","/run-self-heal"),("network-ping","ping_targets","/network/ping")]:
        path="actions/"+op
        for host,book_ok,mini_ok in [("book",True,True),("mini",True,True),("both",True,True),
                                      ("both",False,True),("both",True,False),("mini",True,False)]:
            steps=[]
            want={"ok":(book_ok if host=="book" else mini_ok if host=="mini" else book_ok and mini_ok)}
            if host in ("book","both"):
                loc={"ok":book_ok,**({"status":{"ok":book_ok}} if op=="self-heal-run" else {"results":[{"ok":book_ok}]})}
                steps.append(call("mini_probe."+local,result=loc))
                want["book"]=loc
            if host in ("mini","both"):
                distant={"ok":mini_ok,**({"status":{"ok":mini_ok}} if op=="self-heal-run" else {"results":[{"ok":mini_ok}]})}
                if op=="self-heal-run":
                    steps.append(call("server._mini_post",(url,{}),result=distant))
                else:
                    steps.append(call("collectors.mini_read",(url,),{"timeout":14},(distant,"fixture")))
                    want["mini_probe_elapsed_ms"]=int
                want["mini"]=distant
            case(path,f"{host}/{book_ok}/{mini_ok}",{"host":host},steps,want)
        case(path,"invalid host",{"host":"elsewhere"},[],{"ok":False,"reason":"invalid_host"})
        remote_error=[call("server._mini_post",(url,{}),result=OSError("sample"))] if op=="self-heal-run" else [
            call("collectors.mini_read",(url,),{"timeout":14},OSError("sample"))]
        fault={"ok":False,"error":"sample",**({"results":[]} if op=="network-ping" else {})}
        case(path,"remote unavailable",{"host":"mini"},remote_error,{"ok":False,"mini":fault})

    for ok in (True,False):
        wifi={"ok":ok,"networks":[],**({"count":0} if ok else {"error":"fixture"})}
        case("actions/wifi-scan","Mini scan/"+str(ok),{"host":"mini"},[call("collectors.mini_read",("/network/scan-wifi",),{"timeout":14},(wifi,"fixture"))],wifi)
        case("actions/wifi-scan","Book scan/"+str(ok),{"host":"book"},[call("mini_probe.scan_nearby_wifi",result=wifi)],wifi)
        for h in ("mini","book"):
            label={"label":"local.fixture"}
            reply=dict(ok=ok,**label,stderr="")
            step=call("server._mini_post",("/restart-agent",label),result=reply) if h=="mini" else call("mini_probe.restart_launch_agent",("local.fixture",),result=reply)
            case("actions/restart-agent",h+"/"+str(ok),dict(host=h,**label),[step],reply)
            case("actions/automation-run","launch_agent/"+h+"/"+str(ok),dict(host=h,kind="launch_agent",raw_id="local.fixture"),[step],reply)
            rep=dict(ok=ok,action="on",**({} if ok else {"reason":"fixture"}))
            step=call("server._mini_post",("/network/wifi",{"action":"on"}),result=rep) if h=="mini" else call("mini_probe.manage_wifi",("on",),result=rep)
            case("actions/wifi-manage",h+"/"+str(ok),dict(host=h,action="on"),[step],rep)

    cron=dict(host="mini",kind="hermes_cron",raw_id="fixture")
    accepted = {"ok": True, "status": "submitted", "transport": "thunderbolt"}
    unknown = {"ok": False, "status": "unknown"}
    case("actions/automation-run","cron accepted",cron,[call("collectors.run_mini_hermes_cron",("fixture",),result=accepted)],accepted)
    case("actions/automation-run","cron unknown",cron,[call("collectors.run_mini_hermes_cron",("fixture",),result=unknown)],unknown)
    case("actions/automation-run","bad cron ID",dict(cron,raw_id="fixture invalid"),[],{"ok":False,"reason":"invalid_mini_cron"})
    case("actions/automation-run","non-Mini cron",dict(cron,host="book"),[],{"ok":False,"reason":"invalid_mini_cron"})

    lock=FACADE["collectors"].IPHONE_LOCK_FILE
    for locked in (True,False):
        body={"locked":locked,"owner":"test","reason":"fixture"}
        def check_file(data):
            assert json.loads(lock.read_text())=={k:v for k,v in data.items() if k!="ok"}
            dt.datetime.fromisoformat(data["updated_at"])
        case("actions/iphone-lock","temporary lock state",body,[],dict(ok=True,**body,updated_at=str),check=check_file)
    with patch.object(FACADE["collectors"],"IPHONE_LOCK_FILE",lock/"inside-existing-file"):
        case("actions/iphone-lock","unwritable parent",{"locked":True},[],internal,500)

    for route,cmd,timeout in [("mole-dry-run",[str(root/"mo"),"clean","--dry-run"],25),
                              ("evolve-sync",[sys.executable,str(root/"evolve.py"),"sync-dual"],30)]:
        for rc in (0,9):
            steps=[call("shutil.which",("mo",),result=str(root/"mo"))] if route=="mole-dry-run" else []
            result=subprocess.CompletedProcess(cmd,rc,"fixture","")
            steps.append(call("subprocess.run",(cmd,),dict(capture_output=True,text=True,timeout=timeout),result))
            fields={"readonly":True,"lines":["fixture"]} if route=="mole-dry-run" else {"output":"fixture"}
            case("actions/"+route,"exit "+str(rc),{},steps,dict(ok=(rc==0),**fields))
    case("actions/mole-dry-run","tool absent",{},[call("shutil.which",("mo",),result=None)],dict(ok=False,reason="mole_not_installed"))
    for label, result in [('complete', {'ok': True, 'complete': True, 'unregistered': 1}),
                          ('partial', {'ok': True, 'complete': False, 'unavailable_hosts': ['mini']}),
                          ('unavailable', {'ok': False, 'error': '端口体检暂不可用'})]:
        case('actions/port-guard-check', label, {},
             [call(CACHE, ('port_audit',)), call('collectors.collect_port_audit', (), result=result)], result)

    case("actions/billing-refresh","ok",{},
         [call("billing_ledger.get_billing_hub",(),{"force_refresh":True},{"ok":True,"alerts":[]}),
          call(CACHE,("billing_hub",))],
         {"ok":True,"alerts":[]})
    case("actions/billing-refresh","fail",{},
         [call("billing_ledger.get_billing_hub",(),{"force_refresh":True},{"ok":False,"reason":"probe_err"}),
          call(CACHE,("billing_hub",))],
         {"ok":False,"reason":"probe_err"})

    save_body={"id":"qinglan","low_threshold":10}
    case("actions/billing-save","ok",save_body,
         [call("billing_ledger.save_subscription",(save_body,),{},dict(ok=True,id="qinglan")),
          call(CACHE,("billing_hub",))],
         dict(ok=True,id="qinglan"))
    case("actions/billing-save","invalid",{"url":"http://bad"},
         [call("billing_ledger.save_subscription",({"url":"http://bad"},),{},dict(ok=False,reason="url_must_be_https")),
          call(CACHE,("billing_hub",))],
         dict(ok=False,reason="url_must_be_https"))

    case("actions/billing-delete","ok",{"id":"sub-1"},
         [call("billing_ledger.delete_subscription",("sub-1",),{},dict(ok=True,id="sub-1",deleted=True)),
          call(CACHE,("billing_hub",))],
         dict(ok=True,id="sub-1",deleted=True))
    case("actions/billing-delete","missing",{"id":"none"},
         [call("billing_ledger.delete_subscription",("none",),{},dict(ok=False,reason="subscription_not_found")),
          call(CACHE,("billing_hub",))],
         dict(ok=False,reason="subscription_not_found"))

    ld_body={"text":"午饭 35 微信"}
    case("actions/ledger-add","ok",ld_body,
         [call("billing_ledger.add_ledger_entry",(ld_body,),{},dict(ok=True,amount=35.0)),
          call(CACHE,("ledger",))],
         dict(ok=True,amount=35.0))
    case("actions/ledger-add","invalid",{"text":"没写金额"},
         [call("billing_ledger.add_ledger_entry",({"text":"没写金额"},),{},dict(ok=False,reason="invalid_amount")),
          call(CACHE,("ledger",))],
         dict(ok=False,reason="invalid_amount"))

    case("actions/ledger-delete","ok",{"id":1},
         [call("billing_ledger.delete_ledger_entry",(1,),{},dict(ok=True,deleted=True,id=1)),
          call(CACHE,("ledger",))],
         dict(ok=True,deleted=True,id=1))
    case("actions/ledger-delete","missing",{"id":999},
         [call("billing_ledger.delete_ledger_entry",(999,),{},dict(ok=False,reason="entry_not_found")),
          call(CACHE,("ledger",))],
         dict(ok=False,reason="entry_not_found"))

    csv_body={"csv_text":"a,b","filename":"wx.csv","file_path":""}
    case("actions/ledger-import-csv","ok",csv_body,
         [call("billing_ledger.import_ledger_csv",("a,b",),{"filename":"wx.csv","file_path":""},dict(ok=True,added=2,deduped=0)),
          call(CACHE,("ledger",))],
         dict(ok=True,added=2,deduped=0))
    case("actions/ledger-import-csv","empty",{},
         [call("billing_ledger.import_ledger_csv",("",),{"filename":"bill.csv","file_path":""},dict(ok=False,reason="missing_csv_content")),
          call(CACHE,("ledger",))],
         dict(ok=False,reason="missing_csv_content"))
    with patch.object(SERVER,"EVOLVE_SYNC_PY",root/"missing"):
        case("actions/evolve-sync","script absent",{},[],dict(ok=False,reason="evolve_sync_missing"))

    project = FACADE["collectors"].PROJECTS_DIR / "sample"
    project.mkdir(parents=True)

    def open_cmd(app, rc):
        argv = ["/usr/bin/open", "-a", app, str(project)]
        return call("subprocess.run", (argv,), {"timeout": 5}, subprocess.CompletedProcess(argv, rc))

    original_exists = Path.exists
    cursor_app = Path("/Applications/Cursor.app")
    for installed in (False, True):
        with patch.object(Path, "exists", autospec=True,
                          side_effect=lambda path: installed if path == cursor_app else original_exists(path)):
            for app in ("Finder", "Cursor"):
                expected_app = "Cursor" if app == "Cursor" and installed else "Finder"
                body = {"project": "sample", "app": app}
                case("actions/open-project", f"{app}, Cursor installed={installed}", body,
                     [open_cmd(expected_app, 0)], {"ok": True, "opened": str(project), "app": expected_app})
                case("actions/open-project", "open rejected", body,
                     [open_cmd(expected_app, 3)], {"ok": False, "reason": "open_failed"})
    case("actions/open-project", "project drawer body", {"name": "sample"},
         [open_cmd("Finder", 0)], {"ok": True, "opened": str(project), "app": "Finder"})
    case("actions/open-project","missing project",{"project":"absent"},[],dict(ok=False,reason="project_not_found"))
    trash_project = "project-0099-disposable"
    trash_success = {
        "ok": True,
        "project": trash_project,
        "trashed_to": str(root / ".Trash" / trash_project),
        "message": "fixture moved to Trash",
    }
    case(
        "actions/project-trash",
        "verified move to Trash",
        {"project": trash_project, "confirmation": trash_project},
        [
            call("collectors.collect_ports", result={"ports": []}),
            call(
                "cleanup_center.move_project_to_trash",
                (trash_project, trash_project),
                {
                    "linked_ports": [],
                    "projects_dir": FACADE["collectors"].PROJECTS_DIR,
                },
                trash_success,
            ),
            call(CACHE, ("projects",)),
            call(
                EVENT,
                ("api:project-trash", f"项目 {trash_project} 已移入废纸篓"),
                {"affected_tabs": ["projects", "overview"]},
            ),
        ],
        trash_success,
    )
    case(
        "actions/project-trash",
        "safety guard blocks move",
        {"project": trash_project, "confirmation": trash_project},
        [
            call("collectors.collect_ports", result={"ports": []}),
            call(
                "cleanup_center.move_project_to_trash",
                (trash_project, trash_project),
                {
                    "linked_ports": [],
                    "projects_dir": FACADE["collectors"].PROJECTS_DIR,
                },
                {"ok": False, "reason": "project_protected", "message": "fixture blocked"},
            ),
        ],
        {"ok": False, "reason": "project_protected", "message": "fixture blocked"},
    )

    case("actions/refresh","invalidate",{},[call(CACHE)],dict(ok=True,refreshed_at=str),
         check=lambda d: dt.datetime.fromisoformat(d["refreshed_at"]))
    case("actions/refresh","invalidate failed",{},[call(CACHE,result=OSError("fixture"))],internal,500)
    case("actions/macos-setting","apply dark mode",{"action":"dark_mode","value":True},
         [call("macos_settings.apply_system_setting",("dark_mode",True),result={"ok":True,"dark_mode":True})],
         {"ok":True,"dark_mode":True})
    case("actions/macos-setting","invalid setting action",{"action":"unknown"},
         [call("macos_settings.apply_system_setting",("unknown",None),result={"ok":False,"reason":"unsupported_setting"})],
         {"ok":False,"reason":"unsupported_setting"})
    case("actions/display-mode","switch mode with rollback",{"mode_id":"1512x982@120:hidpi","revert_seconds":12},
         [call("macos_settings.set_display_mode",("1512x982@120:hidpi",),{"revert_seconds":12},result={"ok":True,"pending_confirm":True})],
         {"ok":True,"pending_confirm":True})
    case("actions/display-mode","display mode failed",{"mode_id":"bad"},
         [call("macos_settings.set_display_mode",("bad",),{"revert_seconds":12},result={"ok":False,"reason":"invalid_mode"})],
         {"ok":False,"reason":"invalid_mode"})
    case("actions/display-confirm","confirm pending mode",{},
         [call("macos_settings.confirm_display_mode",result={"ok":True,"confirmed":True})],
         {"ok":True,"confirmed":True})
    case("actions/display-confirm","no pending mode",{},
         [call("macos_settings.confirm_display_mode",result={"ok":False,"reason":"no_pending"})],
         {"ok":False,"reason":"no_pending"})
    case("actions/benchmark-watch-run","scan mainstream labs",{"text":"DeepSeek V4.2"},
         [call("benchmark_auto_updater.scan_news_and_update",kwargs={"extra_text":"DeepSeek V4.2"},result={"ok":True,"scanned_files":3})],
         {"ok":True,"scanned_files":3})
    case("actions/benchmark-watch-run","scan failed",{},
         [call("benchmark_auto_updater.scan_news_and_update",kwargs={"extra_text":""},result={"ok":False,"reason":"scan_error"})],
         {"ok":False,"reason":"scan_error"})
    case("actions/benchmark-full-refresh","refresh ok",{},
         [call("benchmark_auto_updater.run_full_benchmark_refresh",result={"ok":True,"refreshed_at":"2026-11-27T16:00:00"}),
          call(CACHE)],
         {"ok":True,"refreshed_at":"2026-11-27T16:00:00"})
    case("actions/benchmark-full-refresh","refresh fail",{},
         [call("benchmark_auto_updater.run_full_benchmark_refresh",result={"ok":False,"error":"offline"}),
          call(CACHE)],
         {"ok":False,"error":"offline"})
    case("actions/upstream-watch-run","check ok",{},
         [call("upstream_repo_watcher.check_upstream_updates",kwargs={"write_obsidian":True},result={"ok":True,"new_updates_count":0})],
         {"ok":True,"new_updates_count":0})
    case("actions/upstream-watch-run","check fail",{},
         [call("upstream_repo_watcher.check_upstream_updates",kwargs={"write_obsidian":True},result={"ok":False,"error":"rate_limit"})],
         {"ok":False,"error":"rate_limit"})
    case("actions/alert-dispatch","dispatch to mini hermes",
         {"title":"后台任务异常","detail":"test","category":"后台任务","host":"mini","target_peer":"mini-hermes","target_tab":"automations"},
         [call("alert_dispatcher.dispatch_alert_to_agent",
               kwargs={"title":"后台任务异常","detail":"test","category":"后台任务","host":"mini","target_peer":"mini-hermes","target_tab":"automations"},
               result={"ok":True,"peer":"mini-hermes","session_id":"s1"})],
         {"ok":True,"peer":"mini-hermes","session_id":"s1"})
    case("actions/alert-dispatch","dispatch fail",{"title":"异常"},
         [call("alert_dispatcher.dispatch_alert_to_agent",
               kwargs={"title":"异常","detail":"","category":"","host":"book","target_peer":"","target_tab":""},
               result={"ok":False,"error":"socket_down"})],
         {"ok":False,"error":"socket_down"})
    case("actions/fan-control","book auto curve",{"host":"book","action":"auto_curve","preset":"balanced"},
         [call("book_fan.apply_action",({"host":"book","action":"auto_curve","preset":"balanced"},),result={"ok":True,"host":"book"})],
         {"ok":True,"host":"book"})
    case("actions/fan-control","book install cancelled",{"host":"book","action":"install"},
         [call("book_fan.apply_action",({"host":"book","action":"install"},),result={"ok":False,"cancelled":True})],
         {"ok":False,"cancelled":True})
    case("actions/fan-control","mini auto curve",{"host":"mini","action":"auto_curve","preset":"quiet"},
         [call("server._mini_fan_control",({"host":"mini","action":"auto_curve","preset":"quiet"},),result={"ok":True,"host":"mini"}),
          call("collectors.invalidate_cache",("fan_mini_state",))],
         {"ok":True,"host":"mini"})
    case("actions/fan-control","mini unconfirmed",{"host":"mini","action":"boost"},
         [call("server._mini_fan_control",({"host":"mini","action":"boost"},),result={"ok":False,"status":"unknown"}),
          call("collectors.invalidate_cache",("fan_mini_state",))],
         {"ok":False,"status":"unknown"})
    case("actions/fan-control","invalid host",{"host":"ipad","action":"system"},[],{"ok":False,"reason":"invalid_host"})
    case("magpie/update-pricing","invalid numeric input",{"input_cost":"not-a-number"},[],dict(ok=False,reason="invalid_action_parameters"),400)
    case("actions/launch-app","non-object JSON",b"[]",[],dict(ok=False,reason="invalid_json"),400)
    case("actions/refresh","invalid JSON",b"{",[],dict(ok=False,reason="invalid_json"),400)
    case("unregistered-smoke","unknown path",{},[],dict(ok=False,reason="unknown_action",path="/api/unregistered-smoke"),404,count=False)


def additional_cases():
    scan_failed = {"ok": False, "reason": "fixture_scan_failed"}
    case(
        "actions/codex-evolve-scan", "failed local scan skips Mini", {"hours": 12},
        [call("codex_self_evolve.run_evolution_scan", kwargs={"hours": 12}, result=scan_failed)],
        {**scan_failed, "mini_pushed": False},
        count=False,
        forbidden=[call("codex_self_evolve.push_snapshot_to_mini", result=False)],
    )

    config = {"fixture": True}
    card = {"elements": []}
    receipt = {"ok": True, "target": "approval", "message_id": "sample"}
    case(
        "actions/feishu-push", "omitted kind dispatches the approval card", {},
        [
            call("feishu_hub_push.load_hub_config", result=config),
            call("feishu_hub_push.build_approval_card", result=card),
            call("feishu_hub_push.send_card", ("approval", card), {"cfg": config}, receipt),
        ],
        receipt,
        count=False,
    )


def connection_cases():
    node = {"id": "fixture", "label": "Fixture"}
    direct("topology/registry/add", "topology_registry.add_item", node, (node,), {}, {"item": node})
    direct("topology/registry/delete", "topology_registry.delete_item", {"id": "fixture"}, ("fixture",), {}, {})
    direct("topology/registry/restore", "topology_registry.restore_hidden", {"id": "fixture"}, ("fixture",), {}, {})

    otp = "otp_automator.CONTROLLER."
    config = {"enabled": False}
    direct("otp/config", otp + "update_config", config, (config,), {}, {"config": config})
    direct("otp/test-extract", otp + "test_extract", {"text": "fixture", "copy": False}, ("fixture",),
           {"copy_if_matched": False}, {})
    direct("otp/copy", otp + "copy_or_paste", {"code": "000000", "paste": False}, ("000000",), {"paste": False}, {})
    for route, method in (("scan-now", "scan_recent_backfill"), ("takeover", "takeover_from_legacy"),
                          ("rollback", "rollback_to_legacy"), ("clear-history", "clear_history")):
        direct("otp/" + route, otp + method, {}, (), {}, {})
    direct("night-quiet/apply", "night_quiet_mode.update_and_apply", config, (config,), {}, config)

    bus = "hermes_incident_bus.BUS."
    direct("hermes-incidents/config", bus + "update_config", config, (config,), {}, {"config": config})
    direct("hermes-incidents/clear", bus + "clear_history", {}, (), {}, {})
    sample = {"source": "fixture", "error": "fixture timeout", "endpoint": "/api/example",
              "host": "mini", "kind": "", "summary": "", "dry_run": True, "sync": False}
    direct("hermes-incidents/report", INCIDENT, sample, (), sample, {"accepted": True})

    gateway = "agent_dispatch_gateway.GATEWAY."
    for route, method, body, args, kwargs in (
        ("toggle-provider", "toggle_provider", {"provider_id": "p", "enabled": False, "agent_id": "codex"},
         ("p",), {"enabled": False, "agent_id": "codex"}),
        ("toggle-tool", "toggle_tool_kill", {"tool_name": "t", "disabled": True}, ("t",), {"disabled": True}),
        ("policy", "set_high_risk_policy", {"high_risk_policy": "approve"}, ("approve",), {}),
        ("approval", "resolve_approval", {"approval_id": "fixture", "decision": "deny"}, ("fixture", "deny"), {}),
        ("import-paste", "add_provider_from_paste", {"raw_json": "{}"}, ("{}",), {}),
        ("remove-provider", "remove_provider", {"provider_id": "p"}, ("p",), {}),
        ("probe-provider", "probe_provider", {"provider_id": "p"}, ("p",), {}),
        ("sync-clients", "generate_client_sync_bundle", {"write_files": False}, (), {"write_files": False}),
        ("call-tool", "call_tool", {"agent_id": "codex", "tool_name": "t", "arguments": {"x": 1}},
         ("codex", "t", {"x": 1}), {}),
    ):
        direct("dispatch/" + route, gateway + method, body, args, kwargs, {})


def main():
    global SERVER
    # Only declarations in the named software source files are loaded. No dependency's startup code runs.
    names = {EVENT, CACHE}
    for node in ast.walk(ACTION):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        name = ast.unparse(node.func)
        if name.split(".")[0] in MODULES and not name.startswith(("collectors.PROJECTS_DIR.", "collectors.IPHONE_LOCK_FILE.")):
            names.add(name)
    for name in sorted(names):
        api_spec(name)
    # The HTTP boundary uses the source defaults to identify boolean settings.
    # Evaluating this literal leaves the optimizer and its persisted state unopened.
    optimizer_tree, _ = SOURCES["magpie_optimizer"]
    defaults = next(node.value for node in optimizer_tree.body
                    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                    and node.target.id == "DEFAULT_CONFIG")
    FACADE["magpie_optimizer"].DEFAULT_CONFIG = ast.literal_eval(defaults)
    with tempfile.TemporaryDirectory(prefix="cockpit-post-dispatch-") as tmp, ExitStack() as stack:
        root = Path(tmp).resolve()
        FACADE["collectors"].PROJECTS_DIR = root / "projects"
        FACADE["collectors"].IPHONE_LOCK_FILE = root / "state" / "lock.json"
        stack.enter_context(patch.dict(sys.modules, FACADE))
        stack.enter_context(patch.object(sys, "path", list(sys.path)))
        stack.enter_context(patch.object(Path, "home", return_value=root))
        stack.enter_context(patch.object(mimetypes, "add_type", autospec=True))
        SERVER = types.ModuleType("smoke_server")
        SERVER.__file__ = str(BACKEND / "server.py")
        stack.enter_context(guard(root))
        with patch.object(shutil, "which", autospec=True, return_value=None):
            exec(compile(SOURCE, SERVER.__file__, "exec", dont_inherit=True), SERVER.__dict__)
        REGISTRY["server._mini_post"] = create_autospec(SERVER._mini_post, spec_set=True)
        SERVER._mini_post = REGISTRY["server._mini_post"]
        REGISTRY["server._mini_fan_control"] = create_autospec(SERVER._mini_fan_control, spec_set=True)
        SERVER._mini_fan_control = REGISTRY["server._mini_fan_control"]
        for key, method in (("subprocess.run", subprocess.run),
                            ("subprocess.check_output", subprocess.check_output), ("shutil.which", shutil.which)):
            REGISTRY[key] = create_autospec(method, spec_set=True)
        SERVER.subprocess = types.SimpleNamespace(
            run=REGISTRY["subprocess.run"], check_output=REGISTRY["subprocess.check_output"], STDOUT=subprocess.STDOUT
        )
        SERVER.shutil = types.SimpleNamespace(which=REGISTRY["shutil.which"])
        SERVER.PORT_GUARD_BIN = str(root / "port-guard")
        SERVER.EVOLVE_SYNC_PY = root / "evolve.py"
        for file in (Path(SERVER.PORT_GUARD_BIN), SERVER.EVOLVE_SYNC_PY):
            file.touch()
        direct_cases()
        connection_cases()
        composite_cases(root)
        baseline_total, baseline_failures = TOTAL, len(BAD)
        differences = sorted(ACTUAL_PATHS.symmetric_difference(COVERAGE))
        incomplete = sorted(path for path, outcomes in COVERAGE.items() if outcomes != {False, True})
        additional_cases()

    extra_total = TOTAL - baseline_total
    extra_failures = len(BAD) - baseline_failures
    print(f"POST routes {len(COVERAGE)}/{len(ACTUAL_PATHS)} | baseline HTTP cases "
          f"{baseline_total - baseline_failures}/{baseline_total} | additional HTTP cases "
          f"{extra_total - extra_failures}/{extra_total}")
    wrong_counts = len(ACTUAL_PATHS) != EXPECTED_ROUTES or baseline_total != BASELINE_CASES or extra_total != 2
    if wrong_counts:
        print(f"Expected {EXPECTED_ROUTES} routes, {BASELINE_CASES} baseline cases and 2 additional cases")
    if differences or incomplete:
        print("manifest mismatch", differences, "missing success or failure coverage", incomplete)
    for path, label, details in BAD:
        print("DIFF", path, label, " | ".join(details))
    print(f"Deviating cases {len(BAD)} | prohibited operations attempted {len(DENIED)}")
    if DENIED:
        print("blocked event types", sorted(set(DENIED)))
    return int(bool(BAD or DENIED or differences or incomplete or wrong_counts))


if __name__ == "__main__":
    raise SystemExit(main())
