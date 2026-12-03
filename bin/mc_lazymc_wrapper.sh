#!/bin/sh
set -eu

# ====== 変数の宣言 ======
# 環境変数ファイル
env_file="${HOME}/.env"

# ====== 関数の宣言 ======
# Discord Webhook へ通知
send_discord() {

	curl -fsS --connect-timeout 5 --max-time 10 \
		-H "Content-Type: application/json" \
		-d "{\"username\":\"minecraft_manager\",\"content\":\"$1\"}" \
		"${webhook_url}" >/dev/null 2>&1 || true

}

# ====== 初期化 ======
# 環境変数ファイルの読み込み
if [ ! -f "${env_file}" ]; then

	printf '環境変数ファイルがありません: %s\n' "${env_file}" >&2
	exit 1

fi

# shellcheck disable=SC1090
. "${env_file}"

# 必須環境変数の取得
webhook_url="${DISCORD_WEBHOOK_URL:?DISCORD_WEBHOOK_URL is required}"
min_ram="${MINECRAFT_MIN_RAM:?MINECRAFT_MIN_RAM is required}"
max_ram="${MINECRAFT_MAX_RAM:?MINECRAFT_MAX_RAM is required}"

# ====== サーバーの起動 ======
# 起動開始を通知
send_discord "Minecraftサーバーの起動しました! (min: ${min_ram}, max: ${max_ram})"

# Java サーバーを子プロセスとして起動
java -Xms"${min_ram}" -Xmx"${max_ram}" -jar server.jar --nogui &
java_pid="$!"

# lazymc からの停止要求を Java へ中継
trap 'kill -TERM "${java_pid}" 2>/dev/null || true' TERM INT

# ====== サーバーの終了待ち ======
# Java プロセスの終了を待つ
set +e
wait "${java_pid}"
status="$?"
set -e

# ====== サーバーの終了 ======
# 停止状態に応じて通知
if [ "${status}" -eq 0 ] || [ "${status}" -eq 130 ] || [ "${status}" -eq 143 ]; then

	send_discord "Minecraftサーバーを停止しました!"

else

	send_discord "Minecraftサーバーが異常終了しました! (終了コード: ${status})"

fi
