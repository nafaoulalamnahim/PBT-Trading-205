#!/usr/bin/env python3
# starts everything with one command: RabbitMQ, the exchange, the tracker and the website
# how to run: python3 start.py  (add --share or --online to let the group join)

import argparse
import importlib.util
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import webbrowser

INSTALL_HELP = "Run:  source .venv/bin/activate && pip install -r requirements.txt"

try:
    from common.mq import MiddlewareError, connect, parse_endpoint
except ImportError as error:
    sys.exit(f"Missing Python package: {error.name}\n{INSTALL_HELP}")

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(ROOT, "logs")
WEB_PORT = 8000
RABBIT_IMAGE = "rabbitmq:3-management"

COMPONENTS = {
    "exchange": {
        "label": "Trading exchange",
        "script": "task2_trading/exchange.py",
        "args": [],
        "port": None,
    },
    "feed": {
        "label": "Live price feed",
        "script": "task2_trading/price_feed.py",
        "args": [],
        "port": None,
    },
    "tracker": {
        "label": "Contact tracker",
        "script": "task3_contact_tracing/tracker.py",
        "args": [],
        "port": None,
    },
    "web": {
        "label": "Web console + REST API",
        "script": "web/app.py",
        "args": ["--port", str(WEB_PORT)],
        "port": WEB_PORT,
    },
}


# prints a message that starts with [start]
def say(message):
    print(f"[start] {message}", flush=True)


# checks if something is already using this port
def port_open(port, host="127.0.0.1"):
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


# ---------- starting RabbitMQ ----------

# checks if RabbitMQ is ready by trying to log in
def broker_ready(endpoint):
    try:
        connect(endpoint, heartbeat=0).close()
        return True
    except MiddlewareError:
        return False


# checks if docker is running
def docker_ok():
    result = subprocess.run(["docker", "info"], capture_output=True)
    return result.returncode == 0


# opens docker desktop and waits for it (up to 2 minutes)
def wait_for_docker():
    if sys.platform == "darwin":
        say("Opening Docker Desktop...")
        subprocess.run(["open", "-a", "Docker"], capture_output=True)

    say("Waiting for Docker to start (this can take a minute)...")
    for _ in range(120):
        if docker_ok():
            return
        time.sleep(1)

    sys.exit("[start] Docker didn't start. Open Docker Desktop, "
            "wait for 'Engine running', then try again.")


# starts RabbitMQ in docker if it is not running yet
# gives back True if we started it, so we stop it at the end
def ensure_rabbitmq(endpoint):
    if broker_ready(endpoint):
        say(f"RabbitMQ is already running at {endpoint}")
        return False

    if not shutil.which("docker"):
        sys.exit("[start] RabbitMQ isn't running and Docker isn't installed. "
                "Install Docker Desktop first.")
    if not docker_ok():
        wait_for_docker()

    subprocess.run(["docker", "rm", "-f", "rabbitmq"], capture_output=True)

    say("Starting RabbitMQ in Docker (the first time downloads it)...")
    _, port = parse_endpoint(endpoint)

    # 127.0.0.1 means only this computer can connect, because guest/guest is not safe
    command = [
        "docker", "run", "-d", "--rm", "--name", "rabbitmq",
        "-p", f"127.0.0.1:{port}:5672",
        "-p", "127.0.0.1:15672:15672",
        RABBIT_IMAGE,
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        sys.exit(f"[start] Couldn't start RabbitMQ:\n{result.stderr.strip()}")

    say("Waiting for RabbitMQ to be ready...")
    for _ in range(90):
        if broker_ready(endpoint):
            say("RabbitMQ is ready (management page: http://localhost:15672, guest/guest)")
            return True
        time.sleep(1)

    sys.exit("[start] RabbitMQ didn't start in 90 seconds. Check Docker Desktop.")


# ---------- starting the other programs ----------

# starts one program in the background, its output goes into logs/
def start_component(name, endpoint):
    component = COMPONENTS[name]
    port = component["port"]

    if port and port_open(port):
        say(f"{component['label']}: port {port} is already in use - it's probably already running")
        return None

    log_file = open(os.path.join(LOG_DIR, f"{name}.log"), "w", buffering=1)
    script = os.path.join(ROOT, component["script"])
    command = [sys.executable, "-u", script, endpoint] + component["args"]

    process = subprocess.Popen(command, cwd=ROOT, stdout=log_file,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    say(f"{component['label']} started (log: logs/{name}.log)")
    return process


# waits until the website is running (up to 15 seconds)
def wait_for_web_console(processes, shutdown):
    web = processes["web"]
    for _ in range(60):
        if port_open(WEB_PORT):
            return
        if web is not None and web.poll() is not None:
            say("The web console stopped straight away - see logs/web.log")
            shutdown()
        time.sleep(0.25)
    say("The web console is taking a long time to start - see logs/web.log")


# ---------- online mode (needs: brew install cloudflared) ----------

# finds the cloudflared program
def find_cloudflared():
    path = shutil.which("cloudflared")
    if path is None:
        sys.exit("[start] Online mode needs cloudflared. Install it once with:\n"
                "    brew install cloudflared")
    return path


# finds the public link in the tunnel log (api.trycloudflare.com is not the link)
def find_link(text):
    for word in text.split():
        if "api." in word:
            continue
        if word.startswith("https://") and word.endswith(".trycloudflare.com"):
            return word
    return None


# starts the tunnel and waits for the public link
def start_tunnel(cloudflared, port):
    log_path = os.path.join(LOG_DIR, "tunnel.log")
    log_file = open(log_path, "w", buffering=1)
    command = [cloudflared, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"]
    process = subprocess.Popen(command, cwd=ROOT, stdout=log_file,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)

    say("Opening the public link (about 10 seconds)...")
    for _ in range(120):
        with open(log_path, errors="replace") as log:
            link = find_link(log.read())
        if link:
            return process, link
        if process.poll() is not None:
            break
        time.sleep(0.5)
    return process, None


# prints the public link and the invite code
def print_online_banner(public_url, code):
    say("")
    say("=" * 72)
    say(f"ONLINE. Public link:  {public_url}")
    say(f"Invite code for new accounts:  {code}")
    say("Send your group this link (it fills in the invite code for them):")
    say(f"    {public_url}/register?invite={code}&next=/join/general")
    say("The link changes every time you start online mode. Your Mac must stay on")
    say("and this window open - closing it takes the site offline.")
    say("=" * 72)


# ---------- main ----------

# reads --share, --online etc. from the command
def read_arguments(argv):
    parser = argparse.ArgumentParser(description="Start everything and open the console")
    parser.add_argument("--endpoint", default="localhost:5672", help="RabbitMQ address")
    parser.add_argument("--no-browser", action="store_true", help="don't open the browser")
    parser.add_argument("--share", action="store_true", help="your group can join on the same wifi")
    parser.add_argument("--online", action="store_true", help="public https link + invite code")
    parser.add_argument("--no-feed", action="store_true", help="don't start the live price feed")
    args = parser.parse_args(argv)

    if args.online and args.share:
        parser.error("use either --online or --share, not both")
    return args


def main(argv=None):
    args = read_arguments(argv)

    for package in ("flask", "flask_sqlalchemy"):
        if importlib.util.find_spec(package) is None:
            sys.exit(f"Missing Python package: {package}\n{INSTALL_HELP}")

    if args.online:
        COMPONENTS["web"]["args"].append("--public")
    if args.share:
        COMPONENTS["web"]["args"].append("--share")
    if args.no_feed:
        del COMPONENTS["feed"]
    os.makedirs(LOG_DIR, exist_ok=True)

    # check cloudflared is installed before we start anything
    cloudflared = None
    if args.online:
        cloudflared = find_cloudflared()

    if args.online and port_open(WEB_PORT):
        sys.exit("[start] Port 8000 is already in use (probably the normal console). "
                "Close that window first, then try again.")

    started_rabbit = ensure_rabbitmq(args.endpoint)
    processes = {}
    for name in COMPONENTS:
        processes[name] = start_component(name, args.endpoint)

    # stops all the programs (when ctrl+c is pressed or something goes wrong)
    def shutdown(*_):
        say("Stopping everything...")

        for process in processes.values():
            if process is not None and process.poll() is None:
                process.terminate()

        for process in processes.values():
            if process is not None:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()

        # only stop RabbitMQ if we were the ones who started it
        if started_rabbit:
            say("Stopping RabbitMQ...")
            subprocess.run(["docker", "stop", "rabbitmq"], capture_output=True)

        say("Done. You can close this window.")
        os._exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    if hasattr(signal, "SIGHUP"):  # windows doesn't have SIGHUP
        signal.signal(signal.SIGHUP, shutdown)

    wait_for_web_console(processes, shutdown)

    local_url = f"http://localhost:{WEB_PORT}"
    if args.online:
        from web.app import invite_code

        tunnel, public_url = start_tunnel(cloudflared, WEB_PORT)
        processes["tunnel"] = tunnel
        COMPONENTS["tunnel"] = {"label": "Public link (Cloudflare tunnel)"}
        if not public_url:
            say("Couldn't open the public link - see logs/tunnel.log. Is the internet working?")
            shutdown()
        print_online_banner(public_url, invite_code())
        if not args.no_browser:
            webbrowser.open(public_url)
    else:
        say("")
        say(f"Everything is running. Console: {local_url}   REST API docs: {local_url}/api/docs")

    if args.share:
        from web.app import lan_addresses

        for ip in lan_addresses():
            link = f"http://{ip}:{WEB_PORT}/join/general"
            say(f"Shared with your network - send this invite link: {link}")

    say("Keep this window open. Press Ctrl+C here to stop everything.")
    if not args.online and not args.no_browser:
        webbrowser.open(local_url)

    already_warned = set()
    while True:
        for name, process in processes.items():
            stopped = process is not None and process.poll() is not None
            if stopped and name not in already_warned:
                already_warned.add(name)
                say(f"WARNING: {COMPONENTS[name]['label']} stopped - see logs/{name}.log")
                if name == "tunnel":
                    say("The public link no longer works. Close this window and start again.")
        time.sleep(1)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n[start] Cancelled.")
        sys.exit(130)
