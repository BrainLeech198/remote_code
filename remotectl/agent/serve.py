"""被控端角色入口：python -m remotectl serve [--tunnel]。"""

import time

from .runtime import AgentRuntime
from ..core import session


def run_serve(args):
    runtime = AgentRuntime(
        port=args.port, token=args.token, use_tunnel=args.tunnel,
        on_log=lambda text: print(text, flush=True),
    )
    runtime.start()
    print("agent: token stored at %s" % session.TOKEN_FILE, flush=True)

    if args.tunnel:
        url = runtime.wait_for_url(timeout=60)
        if url:
            print("=" * 64, flush=True)
            print("AGENT_URL=" + url, flush=True)
            print("AGENT_TOKEN=" + runtime.token, flush=True)
            print("=" * 64, flush=True)
            print("把上面两行安全传给控制端。Ctrl+C 停止。", flush=True)
        else:
            print("[warn] tunnel URL not ready; check network or cloudflared", flush=True)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nstopping ...", flush=True)
    finally:
        runtime.stop()
    return 0
