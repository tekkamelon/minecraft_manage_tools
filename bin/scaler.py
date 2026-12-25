#!/usr/bin/env python3
"""Webhook scaler for mc-router: starts/stops the local vanilla Java server (v4).

v4 adds Discord notifications with the same behaviour as mutsumi's
mc_lazymc_wrapper.sh:
  - "Minecraftサーバーの起動しました!" after the first new "Done (" line
    appears in the server log (up to 120 s, silent on failure)
  - "Minecraftサーバーを停止しました!" / "...異常終了しました!" after the
    Java process exits, judged by exit code (0/130/143 = normal)
v5 adds player join/leave notifications by tailing logs/latest.log:
  - "<name> がログインしました" on "logged in with entity id"
  - "<name> が退出しました" on "lost connection"
Notifications go to DISCORD_WEBHOOK_URL from ~/.env, username
"minecraft_manager"; send failures are ignored (curl || true parity).

down is handled asynchronously so mc-router's webhook never times out.
Process detection is zombie-safe (waitpid + /proc state).
"""
import json
import os
import re
import signal
import socket
import struct
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

LISTEN_ADDR = ("127.0.0.1", 8080)
MC_DIR = os.path.expanduser("~/Minecraft")
ENV_FILE = os.path.expanduser("~/.env")
LOG_PATH = os.path.join(MC_DIR, "java-server.log")
LATEST_LOG = os.path.join(MC_DIR, "logs", "latest.log")
PID_FILE = os.path.join(MC_DIR, "java.pid")
STOP_WAIT = 120
READY_TIMEOUT = 120
EVENT_POLL_INTERVAL = 1
PID_LOCK = threading.Lock()
JOIN_PATTERN = re.compile(
    r"\]: ([A-Za-z0-9_]{3,16})\[/[^\]]*\] logged in with entity id ")
LEAVE_PATTERN = re.compile(r"\]: ([A-Za-z0-9_]{3,16}) lost connection: ")


def load_env():
    """Parse KEY=VALUE lines (with optional 'export ') from ~/.env."""
    conf = {}
    try:
        with open(ENV_FILE) as f:
            for line in f:
                line = line.strip()
                if line.startswith("export "):
                    line = line[len("export "):]
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                conf[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return conf


ENV_CONF = load_env()
MIN_RAM = ENV_CONF.get("MINECRAFT_MIN_RAM", "1G")
MAX_RAM = ENV_CONF.get("MINECRAFT_MAX_RAM", "3G")
WEBHOOK_URL = ENV_CONF.get("DISCORD_WEBHOOK_URL", "")
JAVA_CMD = ["java", "-Xms%s" % MIN_RAM, "-Xmx%s" %
            MAX_RAM, "-jar", "server.jar", "--nogui"]


def send_discord(message):
    """POST a notification to the Discord webhook; failures are ignored.

    Uses curl (not urllib): Discord blocks the Python-urllib User-Agent
    with 403, and this matches mc_lazymc_wrapper.sh exactly.
    """
    if not WEBHOOK_URL:
        print("discord: no webhook url, skip (%s)" % message, flush=True)
        return
    payload = json.dumps({"username": "minecraft_manager", "content": message})
    try:
        subprocess.run(
            [
                "curl", "-fsS", "--connect-timeout", "5", "--max-time", "10",
                "-H", "Content-Type: application/json",
                "-d", payload,
                WEBHOOK_URL,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        print("discord notified: %s" % message, flush=True)
    except Exception as e:  # noqa: BLE001 - never break on notify failure
        print("discord notify failed (%s): %s" % (message, e), flush=True)


def load_rcon_config():
    """Read rcon.port and rcon.password from server.properties."""
    conf = {"rcon.port": "25575", "rcon.password": ""}
    props = os.path.join(MC_DIR, "server.properties")
    try:
        with open(props) as f:
            for line in f:
                if "=" in line:
                    k, _, v = line.strip().partition("=")
                    if k in conf:
                        conf[k] = v
    except FileNotFoundError:
        pass
    return int(conf["rcon.port"]), conf["rcon.password"]


def rcon_stop(port, password):
    """Send RCON 'stop'. The server saves the world and exits (reply may never come)."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)

    def send(rid, rtype, payload=b""):
        body = struct.pack("<ii", rid, rtype) + payload + b"\x00\x00"
        sock.sendall(struct.pack("<i", len(body)) + body)

    def recv_packet():
        length = struct.unpack("<i", sock.recv(4))[0]
        data = b""
        while len(data) < length:
            chunk = sock.recv(length - len(data))
            if not chunk:
                break
            data += chunk
        return data

    send(1, 3, password.encode())
    if not recv_packet():
        sock.close()
        return False
    send(2, 2, b"stop")
    try:
        recv_packet()
    except (ConnectionResetError, socket.timeout, struct.error):
        pass  # server exits without replying to stop
    sock.close()
    return True


def process_exited(pid):
    """True once the process has fully exited (reaps zombies if we are its parent)."""
    try:
        wpid, _ = os.waitpid(pid, os.WNOHANG)
        if wpid == pid:
            return True
    except (ChildProcessError, OSError):
        pass  # not our child or already reaped
    try:
        with open("/proc/%d/stat" % pid) as f:
            state = f.read().split()[2]
        return state == "Z"
    except (FileNotFoundError, ProcessLookupError, IndexError):
        return True


def reap_status(pid):
    """waitpid the child; return its exit code, 'unknown' if already reaped, None if alive."""
    try:
        wpid, wstatus = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return "unknown"  # not our child / already reaped
    if wpid != pid:
        return None  # still running
    if os.WIFEXITED(wstatus):
        return os.WEXITSTATUS(wstatus)
    if os.WIFSIGNALED(wstatus):
        return 128 + os.WTERMSIG(wstatus)
    return 1


def last_done_line(path):
    """Return the last line containing 'Done (' from the server log, or ''."""
    try:
        found = ""
        with open(path, errors="replace") as f:
            for line in f:
                if "Done (" in line:
                    found = line.rstrip("\n")
        return found
    except FileNotFoundError:
        return ""


def notify_started():
    """Watch the log for a new 'Done (' line, then notify (wrapper parity)."""
    log_file = os.path.join(MC_DIR, "logs", "latest.log")
    ready_before = last_done_line(log_file)
    deadline = time.time() + READY_TIMEOUT
    while time.time() < deadline:
        with PID_LOCK:
            pid = current_pid
        if pid is not None and process_exited(pid):
            return  # java died before becoming ready: no notification
        ready = last_done_line(log_file)
        if ready and ready != ready_before:
            send_discord("Minecraftサーバーの起動しました! (min: %s, max: %s)" %
                         (MIN_RAM, MAX_RAM))
            return
        time.sleep(1)


def start_java():
    """Start the Java server if not already running. Returns True on success."""
    global current_pid
    with PID_LOCK:
        if os.path.exists(PID_FILE):
            try:
                with open(PID_FILE) as f:
                    pid = int(f.read().strip())
                if not process_exited(pid):
                    print("java already running, pid=%d" % pid, flush=True)
                    return True
                print("stale pid file (pid=%d), restarting java" %
                      pid, flush=True)
                try:
                    os.remove(PID_FILE)
                except FileNotFoundError:
                    pass
            except (ValueError, ProcessLookupError):
                try:
                    os.remove(PID_FILE)
                except FileNotFoundError:
                    pass
        logf = open(LOG_PATH, "ab")
        proc = subprocess.Popen(
            JAVA_CMD,
            cwd=MC_DIR,
            stdout=logf,
            stderr=logf,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        with open(PID_FILE, "w") as f:
            f.write(str(proc.pid))
        current_pid = proc.pid
        print("java started, pid=%d (min: %s, max: %s)" %
              (proc.pid, MIN_RAM, MAX_RAM), flush=True)
    threading.Thread(target=notify_started, daemon=True).start()
    return True


def stop_java():
    """Stop Java in background: RCON 'stop', wait, notify by exit code."""
    with PID_LOCK:
        try:
            with open(PID_FILE) as f:
                pid = int(f.read().strip())
        except (FileNotFoundError, ValueError):
            print("no pid file, nothing to stop", flush=True)
            return
        current_pid = None

    port, password = load_rcon_config()
    if password:
        try:
            rcon_ok = rcon_stop(port, password)
            print("rcon stop sent (port=%d): %s" %
                  (port, "ok" if rcon_ok else "failed"), flush=True)
        except (ConnectionRefusedError, OSError) as e:
            print("rcon unavailable (%s), will use SIGTERM" % e, flush=True)

    deadline = time.time() + STOP_WAIT
    code = None
    while time.time() < deadline:
        code = reap_status(pid)
        if code is not None:
            break
        time.sleep(1)

    if code is None:  # timed out: force kill
        print("java still running after %ds, sending SIGTERM then SIGKILL" %
              STOP_WAIT, flush=True)
        try:
            os.kill(pid, signal.SIGTERM)
            time.sleep(5)
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        code = reap_status(pid) or "unknown"
        print("java terminated by force, pid=%d" % pid, flush=True)
    else:
        print("java exited, pid=%d, code=%s" % (pid, code), flush=True)

    try:
        os.remove(PID_FILE)
    except FileNotFoundError:
        pass

    if code in (0, 130, 143, "unknown"):
        send_discord("Minecraftサーバーを停止しました!")
    else:
        send_discord("Minecraftサーバーが異常終了しました! (終了コード: %s)" % code)


current_pid = None


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self.respond(400)
            return
        action = payload.get("action")
        print("webhook: action=%s" % action, flush=True)
        if action == "up":
            self.respond(200 if start_java() else 500)
        elif action == "down":
            # asynchronous: respond now, stop Java in background
            threading.Thread(target=stop_java, daemon=True).start()
            self.respond(200)
        else:
            self.respond(400)

    def respond(self, status):
        self.send_response(status)
        self.end_headers()

    def log_message(self, *args):
        pass


def notify_player_events(line):
    """Send a join/leave notice for a server log line, if it is one."""
    match = JOIN_PATTERN.search(line)
    if match:
        send_discord("%s がログインしました" % match.group(1))
        return
    match = LEAVE_PATTERN.search(line)
    if match:
        send_discord("%s が退出しました" % match.group(1))


def watch_player_events():
    """Tail latest.log and notify Discord when a player joins or leaves.

    The first attach skips existing content so a restart does not replay
    the current session. A new inode (log rotation on server start) or a
    shrunken file is read from the beginning.
    """
    file_id = None
    offset = 0
    first_attach = True
    while True:
        try:
            st = os.stat(LATEST_LOG)
        except FileNotFoundError:
            file_id = None
            offset = 0
            first_attach = False
            time.sleep(EVENT_POLL_INTERVAL)
            continue
        current_id = (st.st_dev, st.st_ino)
        if current_id != file_id:
            offset = st.st_size if first_attach else 0
            first_attach = False
            file_id = current_id
        if st.st_size < offset:
            offset = 0
        if st.st_size > offset:
            try:
                with open(LATEST_LOG, "rb") as f:
                    f.seek(offset)
                    chunk = f.read()
            except OSError as e:
                print("player watch read failed: %s" % e, flush=True)
                time.sleep(EVENT_POLL_INTERVAL)
                continue
            end = chunk.rfind(b"\n")
            if end >= 0:
                text = chunk[:end + 1].decode("utf-8", errors="replace")
                offset += end + 1
                for line in text.splitlines():
                    notify_player_events(line)
        time.sleep(EVENT_POLL_INTERVAL)


def main():
    threading.Thread(target=watch_player_events, daemon=True).start()
    server = HTTPServer(LISTEN_ADDR, Handler)
    print("scaler listening on %s:%d (v5, ram: %s/%s, discord: %s)"
          % (LISTEN_ADDR[0], LISTEN_ADDR[1], MIN_RAM, MAX_RAM, "yes" if WEBHOOK_URL else "no"),
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
