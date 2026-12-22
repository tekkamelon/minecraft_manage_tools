#!/bin/sh

set -eu
set -xv

# 環境変数を設定
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/home/tekkamelon/.local/bin
export TERM=xterm-256color
export HOME=/home/tekkamelon

# tmuxを起動
/usr/bin/tmux start-server

# セッションがなければ作成し,作成した場合のみ初期コマンドを送る
# 既存セッションには触れないため,繰り返し実行しても安全
ensure_session() {

	session_name="$1"
	shift

	if /usr/bin/tmux has-session -t "${session_name}" 2>/dev/null; then

		return 0

	fi

	/usr/bin/tmux new-session -d -s "${session_name}" 2>> /tmp/tmux-mysession-error.log || return 0

	for cmd in "$@"; do

		tmux send-keys -t "${session_name}" "${cmd}" C-m

	done

}

# minecraft: Javaの作業用シェル(lazymcは廃止,25565はmc-routerが担当)
ensure_session minecraft "cd ${HOME}/Minecraft"
# mc_scaler: Javaの起動/停止(webhook scaler,Discord通知とRCON stop)
ensure_session mc_scaler "cd ${HOME}/mc-router" "./scaler.py"
# mc_router: 25565のプロキシ(起動待ちhold)
ensure_session mc_router "cd ${HOME}/mc-router" "./start_mc_router.sh"
# bot: Discord管理bot
ensure_session bot "mc_discord_bot.py"
# edit: 作業用
ensure_session edit

exit 0
