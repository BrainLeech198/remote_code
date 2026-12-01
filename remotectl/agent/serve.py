"""被控端角色入口：python -m remotectl serve [--tunnel]。"""

import time

from . import tunnel
from .server import create_server
from ..core import session


def run_serve(args):
    token = args.token or session.load_agent_token()
    server = create_server(port=args.port, token=token)
    import threading
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    print("agent: listening on http://127.0.0.1:%d" % args.port, flush=True)
    print("agent: token stored at %s" % session.TOKEN_FILE, flush=True)

    process = None
    holder = None
    if args.tunnel:
        try:
            process, holder = tunnel.start_tunnel(args.port)
            deadline = time.time() + 60
            while holder["url"] is None and time.time() < deadline:
                if process.poll() is not None:
                    break
                time.sleep(0.25)
            if holder["url"]:
                print("=" * 64, flush=True)
                print("AGENT_URL=" + holder["url"], flush=True)
                print("AGENT_TOKEN=" + token, flush=True)
                print("=" * 64, flush=True)
                print("把上面两行安全传给控制端。Ctrl+C 停止。", flush=True)
            else:
                print("[warn] tunnel URL not ready; check network or cloudflared", flush=True)
        except Exception as exc:
            print("[error] tunnel failed: %s" % exc, flush=True)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nstopping ...", flush=True)
    finally:
        server.shutdown()
        server.server_close()
        if process is not None:
            tunnel.stop_tunnel(process)
        print("stopped", flush=True)
    return 0
