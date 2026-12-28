#!/usr/bin/env python3
"""mc-router 用 Webhook スケーラー: ローカルのバニラ Java サーバーを起動/停止する (v5)。

v4 で mutsumi の mc_lazymc_wrapper.sh と同じ Discord 通知を追加した:
  - サーバーログに新しい "Done (" 行が現れたら "Minecraftサーバーの起動しました!" を通知
    (最大 120 秒待機し、失敗時は無通知)
  - Java プロセス終了後、終了コードで判定して
    "Minecraftサーバーを停止しました!" / "...異常終了しました!" を通知
    (0/130/143 は正常)
v5 で logs/latest.log を監視し、プレイヤーの参加/退出を通知する:
  - "logged in with entity id" で "<name> がログインしました"
  - "lost connection" で "<name> が退出しました"
通知先は ~/.env の DISCORD_WEBHOOK_URL、ユーザー名は "minecraft_manager"。
通知の送信失敗は無視する (curl || true と同等)。

down は非同期処理にして、mc-router の Webhook がタイムアウトしないようにする。
プロセス生存確認はゾンビに対応する (waitpid と /proc の状態を使用)。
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
from http.server import BaseHTTPRequestHandler, HTTPServer

# Webhook を受け付ける待ち受けアドレス
LISTEN_ADDR = ("127.0.0.1", 8080)
# Minecraft サーバーの配置場所と各種ファイルのパス
MC_DIR = os.path.expanduser("~/Minecraft")
ENV_FILE = os.path.expanduser("~/.env")
LOG_PATH = os.path.join(MC_DIR, "java-server.log")
LATEST_LOG = os.path.join(MC_DIR, "logs", "latest.log")
PID_FILE = os.path.join(MC_DIR, "java.pid")
# 停止/起動完了を待つ最大秒数と、プレイヤーログの監視間隔
STOP_WAIT = 120
READY_TIMEOUT = 120
EVENT_POLL_INTERVAL = 1
# current_pid を複数スレッドから保護するためのロック
PID_LOCK = threading.Lock()
# プレイヤーの参加/退出を検出する正規表現 (ログ行のプレイヤー名を取得)
JOIN_PATTERN = re.compile(
    r"\]: ([A-Za-z0-9_]{3,16})\[/[^\]]*\] logged in with entity id ")
LEAVE_PATTERN = re.compile(r"\]: ([A-Za-z0-9_]{3,16}) lost connection: ")


def load_env():
    """~/.env から KEY=VALUE 形式の行を読み込む ("export " は任意)。"""
    conf = {}
    try:
        with open(ENV_FILE) as f:
            for line in f:
                line = line.strip()
                # "export KEY=VALUE" 形式にも対応する
                if line.startswith("export "):
                    line = line[len("export "):]
                # 空行、コメント行、= のない行は読み飛ばす
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                conf[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return conf


# ~/.env の設定値を読み込み、Java 起動コマンドを組み立てる
ENV_CONF = load_env()
MIN_RAM = ENV_CONF.get("MINECRAFT_MIN_RAM", "1G")
MAX_RAM = ENV_CONF.get("MINECRAFT_MAX_RAM", "3G")
WEBHOOK_URL = ENV_CONF.get("DISCORD_WEBHOOK_URL", "")
JAVA_CMD = ["java", "-Xms%s" % MIN_RAM, "-Xmx%s" %
            MAX_RAM, "-jar", "server.jar", "--nogui"]


def send_discord(message):
    """Discord の Webhook に通知を POST する。失敗しても無視する。

    urllib ではなく curl を使う: Discord は Python の urllib の
    User-Agent を 403 で拒否するため。mc_lazymc_wrapper.sh の挙動と合わせる。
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
    except Exception as e:  # noqa: BLE001 - 通知失敗で本体を止めない
        print("discord notify failed (%s): %s" % (message, e), flush=True)


def load_rcon_config():
    """server.properties から rcon.port と rcon.password を読み込む。"""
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
    """RCON で 'stop' を送信する。サーバーはワールドを保存して終了する (応答は返らない場合がある)。"""
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)

    def send(rid, rtype, payload=b""):
        # RCON パケット: 長さ + ID + タイプ + ペイロード + 終端 2 バイト
        body = struct.pack("<ii", rid, rtype) + payload + b"\x00\x00"
        sock.sendall(struct.pack("<i", len(body)) + body)

    def recv_packet():
        # 先頭 4 バイトの長さを読み、その長さ分の本体を読み切る
        length = struct.unpack("<i", sock.recv(4))[0]
        chunks = []
        remaining = length
        while remaining > 0:
            chunk = sock.recv(remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    # ID 1 で認証し、応答がなければ失敗として切断する
    send(1, 3, password.encode())
    if not recv_packet():
        sock.close()
        return False
    send(2, 2, b"stop")
    try:
        recv_packet()
    except (ConnectionResetError, socket.timeout, struct.error):
        pass  # サーバーは stop に応答せず終了する
    sock.close()
    return True


def process_exited(pid):
    """プロセスが完全に終了していれば True (自身の子プロセスならゾンビを回収する)。"""
    try:
        # 自身の子プロセスの場合、waitpid でゾンビを回収する
        wpid, _ = os.waitpid(pid, os.WNOHANG)
        if wpid == pid:
            return True
        # 自身の子プロセスが生存中なら /proc を読む必要はない
        if pid > 0:
            return False
    except (ChildProcessError, OSError):
        pass  # 自身の子プロセスでない、または回収済み
    try:
        # 他プロセスの子の場合は /proc の状態が Z (ゾンビ) か確認する
        with open("/proc/%d/stat" % pid) as f:
            state = f.read().split()[2]
        return state == "Z"
    except (FileNotFoundError, ProcessLookupError, IndexError):
        return True


def reap_status(pid):
    """子プロセスを waitpid し、終了コードを返す。回収済みなら 'unknown'、生存中なら None。"""
    try:
        wpid, wstatus = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return "unknown"  # 自身の子プロセスでない、または回収済み
    if wpid != pid:
        return None  # まだ実行中
    if os.WIFEXITED(wstatus):
        return os.WEXITSTATUS(wstatus)
    if os.WIFSIGNALED(wstatus):
        return 128 + os.WTERMSIG(wstatus)
    return 1


def last_done_line(path):
    """サーバーログから 'Done (' を含む最後の行を返す。なければ ''。"""
    try:
        found = ""
        with open(path, errors="replace") as f:
            for line in f:
                if "Done (" in line:
                    found = line.rstrip("\n")
        return found
    except FileNotFoundError:
        return ""


def done_line_from_text(text):
    """テキストから 'Done (' を含む最後の行を返す。なければ ''。"""
    found = ""
    # テキストモードのユニバーサル改行と同様に改行コードを揃える
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for line in normalized.split("\n"):
        if "Done (" in line:
            found = line
    return found


def load_done_baseline(path):
    """既存ログの最後の 'Done (' 行と、追記監視用の状態を返す。"""
    try:
        with open(path, "rb") as f:
            st = os.fstat(f.fileno())
            data = f.read()
    except FileNotFoundError:
        return "", None, 0, b""
    ready = done_line_from_text(data.decode("utf-8", errors="replace"))
    # 末尾の改行より後ろは次の追記とつなげて判定するため保留する
    last_nl = max(data.rfind(b"\n"), data.rfind(b"\r"))
    pending = data[last_nl + 1:] if last_nl >= 0 else data
    return ready, (st.st_dev, st.st_ino), len(data), pending


def notify_started():
    """ログに新しい 'Done (' 行が現れるまで監視し、現れたら通知する (wrapper と同じ挙動)。"""
    log_file = os.path.join(MC_DIR, "logs", "latest.log")
    # 起動前の最新 'Done (' 行を覚えておき、新しい行だけを起動完了とみなす
    ready_before, file_id, offset, pending = load_done_baseline(log_file)
    deadline = time.time() + READY_TIMEOUT
    while time.time() < deadline:
        with PID_LOCK:
            pid = current_pid
        if pid is not None and process_exited(pid):
            return  # 起動完了前に java が終了したため通知しない
        # 前回から追記された部分だけを読み、新しい 'Done (' 行を探す
        ready = ""
        try:
            st = os.stat(log_file)
        except FileNotFoundError:
            file_id = None
            offset = 0
            pending = b""
        else:
            current_id = (st.st_dev, st.st_ino)
            if current_id != file_id or st.st_size < offset:
                # ファイルが入れ替わった、または切り詰められた場合は先頭から
                file_id = current_id
                offset = 0
                pending = b""
            if st.st_size > offset:
                try:
                    with open(log_file, "rb") as f:
                        f.seek(offset)
                        chunk = f.read()
                except FileNotFoundError:
                    file_id = None
                    offset = 0
                    pending = b""
                else:
                    offset += len(chunk)
                    data = pending + chunk
                    last_nl = max(
                        data.rfind(b"\n"), data.rfind(b"\r"))
                    if last_nl >= 0:
                        complete = data[:last_nl + 1]
                        pending = data[last_nl + 1:]
                    else:
                        complete = b""
                        pending = data
                    # 改行前の途中行も旧実装と同様に判定対象にする
                    text = (
                        complete.decode("utf-8", errors="replace")
                        + pending.decode("utf-8", errors="replace"))
                    ready = done_line_from_text(text)
        if ready and ready != ready_before:
            send_discord("Minecraftサーバーの起動しました! (min: %s, max: %s)" %
                         (MIN_RAM, MAX_RAM))
            return
        time.sleep(1)


def start_java():
    """Java サーバーが停止していれば起動する。成功時は True。"""
    global current_pid
    with PID_LOCK:
        # PID ファイルがあれば既存プロセスの生存を確認する
        if os.path.exists(PID_FILE):
            try:
                with open(PID_FILE) as f:
                    pid = int(f.read().strip())
                if not process_exited(pid):
                    print("java already running, pid=%d" % pid, flush=True)
                    return True
                # 古い PID ファイルが残っていた場合は削除して起動し直す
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
        # ログを追記モードで開き、別セッションで Java を起動する
        with open(LOG_PATH, "ab") as logf:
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
    # 起動完了通知はバックグラウンドで監視する
    threading.Thread(target=notify_started, daemon=True).start()
    return True


def stop_java():
    """Java をバックグラウンドで停止する: RCON 'stop'、待機、終了コードに応じた通知。"""
    global current_pid
    with PID_LOCK:
        try:
            with open(PID_FILE) as f:
                pid = int(f.read().strip())
        except (FileNotFoundError, ValueError):
            print("no pid file, nothing to stop", flush=True)
            return
        current_pid = None

    # RCON が使えれば穏当に停止を試みる
    port, password = load_rcon_config()
    if password:
        try:
            rcon_ok = rcon_stop(port, password)
            print("rcon stop sent (port=%d): %s" %
                  (port, "ok" if rcon_ok else "failed"), flush=True)
        except (ConnectionRefusedError, OSError) as e:
            print("rcon unavailable (%s), will use SIGTERM" % e, flush=True)

    # プロセスの終了を最大 STOP_WAIT 秒待つ
    deadline = time.time() + STOP_WAIT
    code = None
    while time.time() < deadline:
        code = reap_status(pid)
        if code is not None:
            break
        time.sleep(1)

    if code is None:  # タイムアウト時は強制終了する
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

    # 終了コード 0/130/143 は正常終了として扱う
    if code in (0, 130, 143, "unknown"):
        send_discord("Minecraftサーバーを停止しました!")
    else:
        send_discord("Minecraftサーバーが異常終了しました! (終了コード: %s)" % code)


# 現在起動中の Java プロセスの PID (未起動時は None)
current_pid = None


class Handler(BaseHTTPRequestHandler):
    """mc-router からの Webhook (action=up/down) を受け付ける HTTP ハンドラー。"""

    def do_POST(self):
        # リクエスト本文を JSON として解析する
        length = int(self.headers.get("Content-Length", 0))
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self.respond(400)
            return
        action = payload.get("action")
        print("webhook: action=%s" % action, flush=True)
        if action == "up":
            # 起動に成功すれば 200、失敗すれば 500 を返す
            self.respond(200 if start_java() else 500)
        elif action == "down":
            # 停止は非同期に行い、すぐに応答を返す
            threading.Thread(target=stop_java, daemon=True).start()
            self.respond(200)
        else:
            self.respond(400)

    def respond(self, status):
        self.send_response(status)
        self.end_headers()

    def log_message(self, *args):
        # アクセスログは出力しない
        pass


def notify_player_events(line):
    """ログ 1 行がプレイヤーの参加/退出なら Discord に通知する。"""
    match = JOIN_PATTERN.search(line)
    if match:
        send_discord("%s がログインしました" % match.group(1))
        return
    match = LEAVE_PATTERN.search(line)
    if match:
        send_discord("%s が退出しました" % match.group(1))


def watch_player_events():
    """latest.log を追跡し、プレイヤーの参加/退出を Discord に通知する。

    初回接続時は既存の内容を読み飛ばし、再起動で現在のセッションを
    再生しないようにする。新しい inode (サーバー起動時のログローテーション)
    やファイルが縮小した場合は先頭から読み直す。
    """
    file_id = None
    offset = 0
    first_attach = True
    while True:
        try:
            st = os.stat(LATEST_LOG)
        except FileNotFoundError:
            # ログファイルがまだない場合は状態をリセットして待つ
            file_id = None
            offset = 0
            first_attach = False
            time.sleep(EVENT_POLL_INTERVAL)
            continue
        current_id = (st.st_dev, st.st_ino)
        # ファイルが入れ替わった、または初回監視の場合は読み取り位置を決める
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
            # 改行までを完全な行として処理し、次回は続きから読む
            end = chunk.rfind(b"\n")
            if end >= 0:
                text = chunk[:end + 1].decode("utf-8", errors="replace")
                offset += end + 1
                for line in text.splitlines():
                    notify_player_events(line)
        time.sleep(EVENT_POLL_INTERVAL)


def main():
    # プレイヤーイベントの監視スレッドを開始し、Webhook サーバーを起動する
    threading.Thread(target=watch_player_events, daemon=True).start()
    server = HTTPServer(LISTEN_ADDR, Handler)
    print("scaler listening on %s:%d (v5, ram: %s/%s, discord: %s)"
          % (LISTEN_ADDR[0], LISTEN_ADDR[1], MIN_RAM, MAX_RAM,
             "yes" if WEBHOOK_URL else "no"),
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
