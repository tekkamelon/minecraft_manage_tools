# minecraft_manage_tools
マインクラフトサーバーの管理用ツール集

`bin`以下に各スクリプトを配置しています。

## スクリプト一覧

### `mc_auto_stop.sh`

- `cron`で一定時間おきに実行する事を想定
- プレイヤー不在が1時間(3600秒)継続した場合に自動停止を実行
- 動作概要
    - `pgrep -f "java.*server.jar"`でサーバー起動有無を確認,停止中であれば`/tmp/minecraft_empty_since`を削除して終了
    - `rcon-cli "list"`でログイン中のプレイヤー数を取得
    - プレイヤー数0で`/tmp/minecraft_empty_since`が無ければ現在時刻を記録して監視開始
    - プレイヤー数0が継続し,経過時間が3600秒を超えたら`mc_stop.sh`で停止
    - `${HOME}/.discord_webhook`から`DISCORD_WEBHOOK_URL`を読み込み,Discord Webhookへ通知(Bot名`minecraft_manager`)
    - プレイヤーがログインしたら`/tmp/minecraft_empty_since`を削除して監視停止

### `mc_backup.sh`

- マインクラフトサーバーのバックアップを実行
- `~/minecraft_backups`を`mkdir -p`で作成後、`~/Minecraft`を`~/minecraft_backups/minecraft_backup-YYYY_MM_DD_HH_MM_SS.tar.gz`として`tar -czf`で圧縮保存
- 保存後に最新2世代のみ残して古いバックアップを削除(ローテーション)
- ローテーションはglob列挙 + ファイル名降順(`sort -r`) + `tail`による選別で実施(`ls`不使用)
- スクリプト内部で上限管理するため、`ssh`経由の実行でも世代上限を保証する

### `mc_backup_del_remote.sh`

- リモートサーバー(mutsumi)の10日前より古いバックアップを削除
- `rei`の`cron`から実行する事を想定
- 対象ゼロでも誤動作しないよう`xargs -r`を使用

### `mc_backup_del_local.sh`

- ローカル(`rei`の共有ストレージ)の30日前より古いバックアップを削除
- `rei`の`cron`から実行する事を想定
- `find -type f -mtime +30 -exec rm -f -- {} +`で削除(`xargs`不使用、特殊文字名対応、対象ゼロでも正常終了)

### `mc_discord_bot.py`

- Discord Bot本体(`discord.py`,スラッシュコマンド方式)
- `uv run --script`で実行され,`discord.py`を含む依存関係はスクリプト内のPEP 723メタデータから自動解決
- `${HOME}/.env`から環境変数を読み込み(既存の環境変数は上書きしない)
    - `uv`がない場合は以下でインストール
        - `curl -LsSf https://astral.sh/uv/install.sh | sh`
- 必要な環境変数
    - `DISCORD_BOT_TOKEN`: Botのトークン(未設定時はエラー終了)
    - `MINECRAFT_ROLE`: 実行を許可するロール名(既定値`crafter`)
    - `DEV_GUILD_ID`: 設定時は開発用ギルドへ即時同期,未設定時はグローバル同期
- コマンドはいずれも`crafter`ロール(または`MINECRAFT_ROLE`指定ロール)必須
    - `/status`
        - `mc_status.sh`を呼び出して結果をそのままDiscordへ返信
        - 任意引数`item`で表示項目を指定可能(未指定は全項目)
            - `uptime`: 起動からの経過時間
            - `version`: バージョン
            - `player`: ログイン中のプレイヤー
            - `seed`: シード値
            - `time`: ワールドの昼夜
        - 指定値はそのまま`mc_status.sh`の引数として渡す
- 実行ログをコンソールへ出力(実行日時,実行ユーザー,標準出力)

### `mc_lazymc_wrapper.sh`

- `mc-router`構成への移行に伴い,現在は未使用
- 旧`lazymc`の`server.command`に指定していたラッパー
- `${HOME}/.env`から`DISCORD_WEBHOOK_URL`,`MINECRAFT_MIN_RAM`,`MINECRAFT_MAX_RAM`を読み込み
- `logs/latest.log`の`Done (`行で起動完了を確認した後と,Java終了時にDiscord Webhookへ通知
- 起動完了の待機は最大120秒(1秒間隔),確認できない場合は通知せず標準エラー出力へ警告
- Javaの終了を`wait`で待ち合わせ,lazymcからの`SIGTERM`をJavaへ中継

### `mc_start.sh`

- `tmux`セッション`minecraft`内でマインクラフトサーバーを起動
- 動作概要
    - セッション`minecraft`が無ければ作成し,作業ディレクトリを`${HOME}/Minecraft`に移動
    - `pgrep -f "java.*server.jar"`で二重起動を防止(起動済みならエラー終了)
    - `java -Xmx12G -Xms3G -jar server.jar nogui`を`tmux send-keys`で実行
    - 最大30秒間起動を待機,成功で`マインクラフトサーバーを起動しました`,タイムアウトでエラー終了

### `mc_status.sh`

- マインクラフトサーバーのステータスを確認
- 停止中であれば`マインクラフトサーバーは起動していません`を標準エラー出力してエラー終了
- 引数なしは全項目を表示,以下のいずれかを引数に指定すると該当項目のみ表示
    - `uptime`: 起動からの経過時間
    - `version`: バージョン
    - `player`: ログイン中のプレイヤー
    - `seed`: シード値
    - `time`: ワールドの昼夜
- 不明な引数や複数引数は使用方法を標準エラー出力してエラー終了
- 引数なしの場合,以下の内容を出力(引数ありは該当セクションのみ)
    - 起動からの経過時間(`ps -p <PID> -o etime=`,PIDは`pgrep -f "java.*server.jar"`で取得)
    - サーバーのバージョン(`${HOME}/Minecraft/logs/latest.log`から取得)
    - ログイン中プレイヤー(`rcon-cli "list"`の結果)
    - シード値(`rcon-cli "seed"`の結果)
    - ワールドの昼夜
        - `rcon-cli "time query time"`でワールドクロックの総経過tickを取得し24000で剰余を取ってdaytime tickを算出,数値が取れない場合は26.1未満用の`rcon-cli "time query daytime"`で再取得
        - 26.1以降は`time query daytime`が廃止されたため,ワールドクロックの総経過tickを返す`time query time`を使用
        - 26.1以降の応答は`Clock minecraft:overworld is at <tick> tick(s)`のように末尾が単位になるため,末尾トークンではなく応答中の最後の数値トークンをdaytime tickとして抽出
        - 0以上12000未満を`昼`,12000以上24000未満を`夜`として判定(0が夜明け06:00,12000が日没18:00)
        - 判定に加えてゲーム内時刻(`HH:MM`)とdaytime tickを併記
        - どちらの構文でも数値が取得できない場合は`取得できませんでした`を表示

### `mc_stop.sh`

- 起動中のマインクラフトサーバーを停止
- 動作概要
    - `pgrep -f "java.*server.jar"`で起動確認,停止済みならエラー終了
    - `rcon-cli "list"`でログイン中プレイヤーを確認,1人でもいれば一覧を表示して停止を拒否
    - プレイヤー不在時のみ`rcon-cli "stop"`を送信して停止

### `scaler.py`

- `mc-router`用のWebhook scaler(`127.0.0.1:8080`で待ち受け)
- `POST /scale`で受け取った`action`に応じてMinecraftサーバー(Java)を起動・停止
    - `up`: Javaサーバーを起動し,起動完了(`Done (`行)と終了をDiscord Webhookへ通知
    - `down`: RCONで`stop`を送信し,タイムアウト時は`SIGTERM`/`SIGKILL`で停止,終了コードに応じてDiscord Webhookへ通知
- プレイヤーの入退室をDiscord Webhookへ通知
    - `${HOME}/Minecraft/logs/latest.log`を1秒間隔でtailし,`logged in with entity id`行で`<プレイヤー名> がログインしました`,`lost connection`行で`<プレイヤー名> が退出しました`を送信
    - 起動直後の既存内容は通知しない
    - サーバー起動ごとのログローテーション(inode変化)とファイル縮小時は先頭から読む
- `down`はバックグラウンドで処理し,`mc-router`のWebhookがタイムアウトしないよう即時応答
- `${HOME}/.env`から`MINECRAFT_MIN_RAM`,`MINECRAFT_MAX_RAM`,`DISCORD_WEBHOOK_URL`を読み込み
- `${HOME}/Minecraft/server.properties`からRCONのポートとパスワードを取得
- ログとPIDファイルは`${HOME}/Minecraft/java-server.log`,`${HOME}/Minecraft/java.pid`を使用
- ゾンビプロセスを生存扱いしないよう`waitpid`と`/proc/<pid>/stat`で終了判定
- 実行には`PATH`上への配置と`scaler.py`コマンドとしての呼び出しを想定

### `start-tmux.sh`

- マシンの起動時に`systemd`から実行する事を想定
- 以下の`tmux`セッションを起動
    - minecraft
        - `${HOME}/Minecraft/logs/latest.log`を`tail -F`で監視するセッション
    - mc_scaler
        - `scaler.py`を実行するためのセッション
    - mc_router
        - `start_mc_router.sh`を実行するためのセッション(25565のプロキシ)
    - bot
        - `mc_discord_bot.py`を実行するためのセッション
    - edit
        - 作業用
- 補足
    - `PATH`,`TERM`,`HOME`を明示的に設定
    - `ensure_session`関数でセッションが無い場合のみ作成し,既存セッションには触れないため繰り返し実行しても安全
    - `scaler.py`,`start_mc_router.sh`,`mc_discord_bot.py`が`PATH`上に無い場合はエラーメッセージを表示して終了
    - `tmux start-server`後に各セッションを作成,失敗時の標準エラー出力は`/tmp/tmux-mysession-error.log`へ追記

### `start_mc_router.sh`

- `mc-router`を起動するランチャー(`lazymc`から移行)
- `mc-router`は`PATH`上のコマンドとして実行
- 待ち受けポート`25565`,Javaバックエンド`127.0.0.1:25566`
- `auto-scale-webhook-url`で`http://127.0.0.1:8080/scale`の`scaler.py`と連携
    - wake-timeout `180s`,webhook-timeout `90s`,down-after `2m`,wake-hold `120s`
- スリープ時・起動中のMOTDと,起動待ちのキックメッセージを設定

#### Debian起動時の自動実行(ユーザー権限)

`systemd`のユーザーサービスと`linger`を使用し,ログインしていなくても起動時にユーザー権限で実行する。

1. ユーザーサービスのユニットファイルを作成する

`~/.config/systemd/user/start-tmux.service`:

```ini
[Unit]
Description=Start tmux sessions for Minecraft management
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/bin/sh /home/YOUR_USER_NAME/Documents/github/minecraft_manage_tools/bin/start-tmux.sh
RemainAfterExit=yes

[Install]
WantedBy=default.target
```

2. ユーザーサービスを登録して起動する

```sh
systemctl --user daemon-reload
systemctl --user enable --now start-tmux.service
```

3. ログアウト状態でも起動時に実行されるよう`linger`を有効化する

```sh
sudo loginctl enable-linger YOUR_USER_NAME
loginctl show-user YOUR_USER_NAME -p Linger
```

`Linger=yes`と表示されれば有効である。

4. 動作確認

```sh
systemctl --user status start-tmux.service
journalctl --user -u start-tmux.service
```

補足:

- `Unit start-tmux.service has a bad unit file setting.`と表示される場合は,`ExecStart`のパスが存在するか確認する
- `ExecStart`は`/bin/sh`経由で実行するため,スクリプト本体に実行権限がなくても起動できる
- `linger`が無効な場合,ユーザーサービスはログイン後にのみ起動する
- セッション確認は同じユーザーで`tmux list-sessions`を実行する
- ユニットファイルのパスは実際に配置した`start-tmux.sh`の絶対パスに合わせる
