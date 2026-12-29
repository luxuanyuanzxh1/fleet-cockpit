"""Local MacBook bridge for the native wind control sheet."""
import json
import pathlib
import sys
from urllib.error import HTTPError

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from mini_transport import MINI, UnconfirmedWrite


def main():
    action = sys.argv[1] if len(sys.argv) == 2 else ""
    try:
        if action == "status":
            data, route = MINI.read_probe("/fan/status", 16, ssh_only=True)
            data = {**data, "transport": route}
        elif action in ("auto", "boost"):
            data = MINI.write_probe(f"/fan/{action}", None, 17, MINI.ssh_probe_routes())
            if data.get("ok") is not True:
                error = data.get("message") or "操作未确认"
                current, route = MINI.read_probe("/fan/status", 8, ssh_only=True)
                if current.get("ok") is True:
                    data = {**current, "transport": route, "action_error": error}
        else:
            data = {"ok": False, "message": "无效的风扇操作"}
    except UnconfirmedWrite:
        data = {"ok": False, "message": "操作回执未知，请刷新确认 Mini 当前状态"}
    except HTTPError as error:
        data = {"ok": False, "http_status": error.code, "message": f"Mac mini 风扇接口返回 HTTP {error.code}"}
    except OSError:
        data = {"ok": False, "message": "Mac mini 风扇接口暂不可用"}
    print(json.dumps(data, ensure_ascii=False))


if __name__ == "__main__":
    main()
