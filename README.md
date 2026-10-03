# scuttle

DNS TXT レコードをトリガーに、参加ノードが自律的に LUKS / Vault を閉じて電源を落とす分散キルスイッチ。

- 発動は iPhone の Shortcut 1 回。モバイル回線から直接、VPN 不要
- 自前のサーバーを持たない。フラグ置き場は Cloudflare DNS
- 各ノードは外向き通信でフラグを監視するだけ。受信ポートを開けない
- フラグが読めないときは何もしない (fail-open)

設計の全体像と理由は [DESIGN.md](DESIGN.md) を参照。本書は手作業の手順書。

---

## 1. 前提条件

### ノード

- Linux + systemd、bash 4 以上
- `curl` `jq` (全ノード)
- ノードスクリプトが要求するもの (各 `profiles/<名前>.sh` のヘッダに記載)。例: `local-media-server` は `cryptsetup` `dmsetup` `psmisc` (`fuser`) `docker`、`vps-hashicorp-vault` は `docker`
- 時計が NTP 同期されていること (`timedatectl` で `System clock synchronized: yes`)。発動時刻と起動時刻の比較に使う
- `kernel.sysrq` が sync / remount-ro / poweroff を許可していること (`cat /proc/sys/kernel/sysrq` が `1` か、`176` のようにビット 16+32+128 を含む値)。Ubuntu の既定値 176 はそのまま使える
- swap を無効化するか暗号化しておくこと。未暗号化 swap には鍵素材が残りうる (scuttle の範囲外だが前提)

### Cloudflare

- 対象ドメインの DNS が Cloudflare で管理されていること
- ゾーンで DNSSEC を有効化していること (DoH フォールバックの検証に使う。未設定なら `.env` の `SCUTTLE_DOH_REQUIRE_AD=0`)

---

## 2. Cloudflare の準備

### 2.1 TXT レコードを作る

ダッシュボード → 対象ゾーン → DNS → Records → Add record

| 項目 | 値 |
|---|---|
| Type | TXT |
| Name | 推測されにくいランダムなラベル (例: `openssl rand -hex 4` の出力) |
| Content | `OK` |
| TTL | 1 min |
| Proxy status | DNS only |

TXT は誰でも読めるので、名前の秘匿が実質的なアクセス制御になる。値は `OK` か `KILL:<時刻>` しか入らないので、読まれても実害はない。

### 2.2 DNSSEC を有効化する

ダッシュボード → DNS → Settings → DNSSEC → Enable。表示される DS レコードをレジストラに登録する。

### 2.3 API トークンを 2 つ作る

ダッシュボード → My Profile → API Tokens → Create Token → Custom token

| トークン | 権限 | Zone Resources | 置き場所 |
|---|---|---|---|
| **scuttle-edit** | Zone / DNS / **Edit** | Include / Specific zone / 対象ゾーン | iPhone の Shortcut のみ |
| **scuttle-read** | Zone / DNS / **Read** | Include / Specific zone / 対象ゾーン | 各ノードの `/etc/scuttle.env` |

Edit トークンは全台停止 (DoS) ができるので、ノードには置かない。Read トークンは漏れてもフラグの値が読めるだけ。

### 2.4 Zone ID と Record ID を控える

Zone ID: ダッシュボードのゾーン概要ページ右下「API」欄。

Record ID: Read トークンで取得する。

```bash
curl -s -H "Authorization: Bearer <scuttle-read>" \
  "https://api.cloudflare.com/client/v4/zones/<ZONE_ID>/dns_records?type=TXT&name=<RECORD_NAME>" \
  | jq -r '.result[0].id'
```

---

## 3. ノードへの導入

### 3.1 ノードスクリプトを用意する

`profiles/` には `generic.sh` と、**ノード 1 台につき 1 ファイル**のノードスクリプトを置く。そのノードの発動手順と値 (マウント先、mapper 名、コンテナ名、アドレス) は全てそのファイルに書く。`.env` には書かない。

| ファイル | ノード |
|---|---|
| `profiles/local-media-server.sh` | 自宅のメディアサーバー (LUKS ボリュームを閉じる) |
| `profiles/vps-hashicorp-vault.sh` | Vault VPS (Vault を seal する) |
| `profiles/generic.sh` | 電源断だけ行うその他のノード |

新しいノードを足すときは、既存のファイルを複製して `profiles/<名前>.sh` を作り、ヘッダ (役割・要求する秘密・依存コマンド)、値、`phase1()`、必要なら `profile_check()` を書き換える。秘密が必要なら `.env.example` に追記する。

値の調べ方 (`local-media-server` の例):

```bash
lsblk -o NAME,TYPE,MOUNTPOINT | grep -A1 crypt     # mapper 名とマウント先
docker ps --format '{{.Names}}'                    # LUKS ボリュームを使うコンテナ
```

### 3.2 インストール

各ノードで:

```bash
git clone <このリポジトリ> && cd scuttle
cp .env.example .env
$EDITOR .env          # SCUTTLE_PROFILE にノードスクリプト名、Cloudflare の値、秘密を埋める。初回は SCUTTLE_DRY_RUN="1"
sudo ./install.sh
```

`install.sh` は共通の依存コマンドと `.env` を検証し、ノードスクリプトの `profile_check` (依存コマンド、秘密、デバイスの存在) を呼んでから、`/usr/local/lib/scuttle/` と `/etc/scuttle.env` に配置して `scuttle-agent.service` を有効化する。冪等なので更新時も同じ。

動作確認:

```bash
sudo /usr/local/lib/scuttle/agent.sh --once
# → boot_ts=... source=api value=OK decision=ok
```

```bash
sudo journalctl -u scuttle-agent -f
```

導入後の確認とテストの手順は §5 を参照。

---

## 4. iPhone Shortcut

Shortcuts アプリで 2 つ作る。どちらも Cloudflare API を直接呼ぶ。

### 4.1 「Scuttle KILL」

| # | アクション | 設定 |
|---|---|---|
| 1 | アラートを表示 | 「全ノードを停止します」、キャンセルボタンを表示 — 誤タップ防止 |
| 2 | 日付 | 現在の日付 |
| 3 | 日付をフォーマット | 日付フォーマット: ISO 8601、「ISO 8601 時刻を含める」オン |
| 4 | テキスト | `KILL:` に続けて手順 3 の出力 |
| 5 | URL の内容を取得 | 下記 |
| 6 | 結果を表示 (または通知) | 手順 5 の出力の `success` を表示 |

手順 5 の設定:

| 項目 | 値 |
|---|---|
| URL | `https://api.cloudflare.com/client/v4/zones/<ZONE_ID>/dns_records/<RECORD_ID>` |
| 方法 | PATCH |
| ヘッダ | `Authorization`: `Bearer <scuttle-edit>` |
| 本文をリクエスト | JSON |
| JSON フィールド | `content` (テキスト) = 手順 4 の出力 |

### 4.2 「Scuttle OK」

上と同じで、手順 2〜4 を省き、JSON の `content` を固定文字列 `OK` にする。

### 4.3 配置

- KILL はホーム画面かロック画面のウィジェットに置く。緊急時に Shortcuts アプリを開いて探す時間は無い
- OK は誤って押しても害が無いので、どこに置いても良い
- iOS のアプリロック (Face ID) が使えるなら Shortcuts アプリに掛けておく。Edit トークンが漏れても被害は全台停止の DoS に留まるが、無い方が良い

---

## 5. 実機テスト

§3.2 の動作確認が済んだノードで、影響の小さい順に確認する。§5.1〜5.2 は何も止めない。§5.3 はノード単位の計画メンテ、§5.4 は全台の計画停止として行う。scuttle 自体を変更したときの開発用テスト (Lima VM での e2e) は [tests/README.md](tests/README.md) を参照。

共通の注意:

- **フラグの TXT レコードは全ノードで共有している。** KILL を押す前 (§5.1) に、同じレコードを見ている全ノードが `SCUTTLE_DRY_RUN="1"` であることを確認する。1 台でも `"0"` (§5.3 以降) なら、そのノードは本当に落ちる
- scuttle のログはシステムの journal に入るので、読むには `sudo` が要る (付けないと何も表示されない)。毎回付けたくなければ `sudo usermod -aG systemd-journal <ユーザー>` して再ログインする

### 5.1 dry-run で発動の流れを確認 (破壊なし)

Phase 1 / Phase 2 で何を実行するかを表示させる:

```bash
sudo /usr/local/lib/scuttle/fire.sh --dry-run
```

`vps-hashicorp-vault` の例:

```
scuttle: fire: profile=vps-hashicorp-vault dry_run=1 no_poweroff=0 phase1_timeout=10s
scuttle: [dry-run] curl -sS --fail --max-time 5 -X PUT -K - http://<NetBird IP>:8200/v1/sys/seal
scuttle: vault sealed via API
scuttle: phase1 completed
scuttle: [dry-run] phase2 skipped: would sync, sysrq s/u, then 'systemctl poweroff -ff' (fallbacks: poweroff -f, sysrq o, sysrq b)
```

dry-run の Phase 1 はコマンドを表示するだけで、Vault も docker も呼ばない。`vault sealed via API` と出ても seal はされていない。接続先や秘密が正しいかは §5.2 で確かめる。

次に、iPhone から発動の流れを通す。別ターミナルでログを流しておく:

```bash
sudo journalctl -u scuttle-agent -f
```

1. iPhone で **Scuttle KILL** を押す。ポーリング間隔 (既定 5 秒) 以内に次が出る
   ```
   scuttle: [dry-run] would fire now (src=api decision=fire value=KILL:2026-...); continuing to monitor
   ```
2. iPhone で **Scuttle OK** を押し、`src=api decision=ok value=OK` に戻ることを確認する。KILL のまま放置しない

### 5.2 ノード固有の確認 (破壊なし)

dry-run は接続先や秘密を検証しないので、ノードスクリプトの値 (`profiles/<名前>.sh` の先頭) が実環境と合っているかを読み取りだけで確かめる。

#### vps-hashicorp-vault

```bash
sudo docker ps --format '{{.Names}}' | grep -x <VAULT_CONTAINER>
# → コンテナ名が出る (docker stop フォールバックの対象)

curl -sS --max-time 5 <VAULT_ADDR>/v1/sys/seal-status | jq '{initialized, sealed}'
# → "sealed": false (VAULT_ADDR に届き、unseal 済み)
```

seal トークンの有効性は、**Vault の管理者側**で確認する。seal-only トークンは `-no-default-policy` で発行するので、自分自身の情報 (`lookup-self` 等) を読めず、ノード側からは確かめられない。

```bash
vault token lookup -accessor <seal トークンの accessor>
# → display_name token-scuttle / policies [seal-only] / expire_time が十分先
```

accessor が分からなければ、`vault list auth/token/accessors` の各 accessor を `vault token lookup -accessor` で調べ、`display_name` が `token-scuttle` のものを探す。一覧に無ければ、トークンは失効している。

TTL を指定せずに発行したトークンは、既定の 768h (32 日) で失効する。失効すると発動時に seal API が 403 で失敗し、`docker stop` にフォールバックする (鍵は消えるが、正規の seal ではない)。長期間使うなら、`token/` の最大 TTL を引き上げてから (`vault write sys/auth/token/tune max_lease_ttl=87600h`、またはサーバー設定の `max_lease_ttl`)、`-ttl=87600h` などを付けて発行し、`expire_time` を控えておく。

#### local-media-server

LUKS の mapper とマウント先は `install.sh` の `profile_check` が確認する (無ければ警告が出る)。コンテナ名だけはここで確かめる:

```bash
docker ps --format '{{.Names}}'
# → KILL_CONTAINERS のコンテナが全て含まれる
```

### 5.3 Phase 1 だけを実走する (ノード単位の計画メンテ)

`fire.sh --no-poweroff` は Phase 1 (ノードスクリプトの `phase1`) を実際に実行し、電源断 (Phase 2) は行わない。§5.2 で確かめきれない「本当に seal / close できるか」を、ノード 1 台ずつ確認できる。

`fire.sh` は `/etc/scuttle.env` の `SCUTTLE_DRY_RUN` に従うので、この時点で `.env` を `"0"` に切り替えて導入し直す。

**ここから先、このノードは KILL で本当に電源が落ちる。** 他のノードで §5.1 の KILL を押すと、このノードも落ちる。§5.1 は全ノードで先に済ませておく。

```bash
$EDITOR .env          # SCUTTLE_DRY_RUN="0"
sudo ./install.sh
# → installed: profile=<名前> dry_run=0
```

Phase 1 を実行する。**`--no-poweroff` を付け忘れると、その場で電源が落ちる。**

```bash
sudo /usr/local/lib/scuttle/fire.sh --no-poweroff
# → fire: profile=<名前> dry_run=0 no_poweroff=1 ...
#   [run] ...
#   phase1 completed
#   phase2 skipped (--no-poweroff)
```

| ノード | 成功の確認 | 停止するもの | 復旧 |
|---|---|---|---|
| vps-hashicorp-vault | ログに `vault sealed via API` (`seal API failed` ならトークンを §5.2 で確認) | Vault (KMS)。unseal までの間、KES と S3 の暗号化が止まる | `vault operator unseal` を閾値回数 |
| local-media-server | ログの `cryptsetup close` の後に `dmsetup remove --force` が続かない (続いた場合は利用者が残っていて、強制経路で閉じた) | `KILL_CONTAINERS` と LUKS ボリューム | 再起動して §6 の 3 と 5 (LUKS のパスフレーズ入力、KMS 依存サービスの起動) |

Vault の `docker stop` フォールバックも試すなら、`.env` の `SCUTTLE_VAULT_SEAL_TOKEN` を一時的に無効な値にして `sudo ./install.sh` してから実行する。seal API が失敗してコンテナが止まるので、`docker start <VAULT_CONTAINER>` してから unseal する。終わったら `.env` を正しいトークンに戻して `sudo ./install.sh` する。戻し忘れると、本番の発動で seal できない。

### 5.4 本番で電源断まで通す (全台の計画停止)

§5.1〜5.3 を全ノードで済ませてから、計画停止として実施し、復旧手順 (§6) もあわせて検証する。

1. iPhone で **Scuttle KILL** を押す
2. 全ノードの電源が落ちたことを確認する (VPS はプロバイダのコンソールで)
3. §6 の手順で復旧する
4. 各ノードで、前回ブートの発動ログを確認する
   ```bash
   sudo journalctl -u scuttle-fire -b -1 --no-pager
   # → fire: profile=... dry_run=0 → phase1 の各ステップ → phase1 completed → phase2: powering off
   ```
   前回ブートのログ (`-b -1`) は journal が永続化されている (`/var/log/journal` がある) 場合だけ残る。電源断の直前の数行は書き込まれずに失われることがある

---

## 6. 復旧手順

1. iPhone で **OK** を押し、TXT を `OK` に戻す
2. 各ノードの電源を入れる (VPS はプロバイダのコンソールから)
3. メディアサーバー: ブート時に LUKS のパスフレーズを入力する
4. Vault VPS: `vault operator unseal` を閾値回数実行する
5. メディアサーバー: KMS に依存するサービス (S3 ストレージ、写真管理アプリ) を起動する
6. 各ノードで `sudo journalctl -u scuttle-agent -b` に `decision=ok` が出ていることを確認する

手順 1 を忘れても、起動直後のノードが古い `KILL` で再度落ちることはない (発動時刻が起動時刻より前なら無視する)。ただし次の発動を確実にするため、必ず `OK` に戻す。

---

## 7. 運用

- **ログ**: `sudo journalctl -u scuttle-agent`。平常時は状態が変わったときだけ出る
- **更新**: `git pull && sudo ./install.sh`
- **dry-run への切替**: `.env` の `SCUTTLE_DRY_RUN` を変えて `sudo ./install.sh`
- **トークンのローテーション**: Cloudflare で Roll した新しい値を `.env` と Shortcut に反映
- **ノードの追加**: `profiles/<名前>.sh` を書き、そのノードの `.env` で `SCUTTLE_PROFILE` に指定する (§3.1)

### トラブルシューティング

| 症状 | 見るところ |
|---|---|
| `flag unavailable, fail-open` が続く | ノードから `api.cloudflare.com` / `cloudflare-dns.com` へ HTTPS が通るか。Read トークンの有効期限 |
| `src=doh` になっている | API 側だけ失敗している。トークンや Zone/Record ID を確認 |
| DoH も失敗し `AD=false` と出る | ゾーンの DNSSEC が有効になっていない。有効化するか `SCUTTLE_DOH_REQUIRE_AD=0` |
| KILL を押したのに `decision=stale` | ノードの時計がずれている (`timedatectl`)、または Shortcut の時刻フォーマットが ISO 8601 になっていない |
| 発動したが LUKS が閉じなかった | `sudo journalctl -u scuttle-fire -b -1`。電源断で鍵は消えているので保護としては成立している |
| Vault が seal されず `seal API failed — stopping container` と出た | seal トークンが失効している可能性が高い (§5.2)。鍵は `docker stop` と電源断で消えているので保護としては成立している |
| `install.sh` が `kernel.sysrq=0 does not allow ...` と警告した | `cat /proc/sys/kernel/sysrq` で実際の値を確認する (`sysctl` が見つからないときも `0` と判定されるため)。`0` なら `/etc/sysctl.d/` に `kernel.sysrq = 176` を置いて反映する。電源断自体は `systemctl poweroff -ff` で行うので致命ではないが、sync / remount-ro と SysRq のフォールバックが効かなくなる |
