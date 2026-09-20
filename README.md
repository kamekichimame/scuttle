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
- `kernel.sysrq` が sync / remount-ro / poweroff を許可していること (`sysctl kernel.sysrq` が `1` か、`176` のようにビット 16+32+128 を含む値)。Ubuntu の既定値 176 はそのまま使える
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
journalctl -u scuttle-agent -f
```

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

## 5. テスト

### 5.1 dry-run で判定と手順を確認 (破壊なし)

`.env` の `SCUTTLE_DRY_RUN="1"` のまま導入し、iPhone から KILL を押す。

```
journalctl -u scuttle-agent -f
# → scuttle: [dry-run] would fire now (src=api decision=fire value=KILL:2026-...); continuing to monitor
```

OK を押して `decision=ok` に戻ることも確認する。Phase 1 の内容は fire の dry-run で確認できる:

```bash
sudo /usr/local/lib/scuttle/fire.sh --dry-run
# → scuttle: [dry-run] timeout 3 docker kill silo immich-server
#   scuttle: [dry-run] timeout 1 fuser -km /mnt/media
#   ...
```

### 5.2 VM での e2e (`tests/`)

破壊的な経路 (LUKS の close、Vault の seal、実際の電源断、再起動後の古い KILL 無視) は、Mac 上の Lima VM に使い捨ての環境を作って通す。フラグは本番ゾーンに追加した**テスト専用の TXT レコード**を使い、本物の API / DoH 経路をそのまま検証する。

```bash
brew install lima
cp tests/.env.example tests/.env && $EDITOR tests/.env   # テスト用レコードの ID/名前、Read トークン、Edit トークン
./tests/e2e.sh all
```

| ステージ | 内容 |
|---|---|
| `vm` `setup` | Ubuntu 24.04 VM を作成し、loop デバイス上の LUKS ボリューム (利用者プロセス付き) と Vault dev コンテナを用意 |
| `deploy` | リポジトリを VM にコピーし、テスト用 `.env` と `tests/profile.sh` (VM 用ノードスクリプト) で `install.sh` |
| `stage-a` | `fire.sh --no-poweroff` を 2 回実走。通常経路 (`cryptsetup close` 成功) と、ブロックデバイスを握らせた強制経路 (`dmsetup remove --force` が crypt テーブルを error target に差し替える) |
| `stage-c` | `/etc/hosts` で `api.cloudflare.com` を潰して DoH 経路、`cloudflare-dns.com` も潰して fail-open |
| `stage-b` | agent 稼働中に `flag.sh kill` → VM が数秒で電源断 → 再起動 → 前回ブートの journal で全工程を確認 → `decision=stale` で落ちない → `flag.sh ok` |

- ステージは個別にも実行できる (`./tests/e2e.sh stage-a` 等)。`./tests/e2e.sh destroy` で VM を消す
- テスト用 Edit トークンは本番ゾーンにスコープされる (Cloudflare はレコード単位のスコープを持たない) ため、Client IP 制限と短い TTL を設定し、Mac 側 (`tests/.env`) にだけ置く。VM には Read トークンしか渡らない
- Lima (vz) はゲストが自分で電源を切っても `limactl list` を `Running` のまま保持する。`e2e.sh` はホストエージェントのログで停止を検知し、`limactl stop -f` してから起動し直す

### 5.3 本番で電源断まで通す

VM での e2e が通ったあと、計画停止として実施し、復旧手順 (§6) をそのまま検証する。全ノードの `.env` で `SCUTTLE_DRY_RUN="0"` にして `sudo ./install.sh` し直してから、iPhone で KILL を押す。

---

## 6. 復旧手順

1. iPhone で **OK** を押し、TXT を `OK` に戻す
2. 各ノードの電源を入れる (VPS はプロバイダのコンソールから)
3. メディアサーバー: ブート時に LUKS のパスフレーズを入力する
4. Vault VPS: `vault operator unseal` を閾値回数実行する
5. メディアサーバー: KMS に依存するサービス (S3 ストレージ、写真管理アプリ) を起動する
6. 各ノードで `journalctl -u scuttle-agent` に `decision=ok` が出ていることを確認する

手順 1 を忘れても、起動直後のノードが古い `KILL` で再度落ちることはない (発動時刻が起動時刻より前なら無視する)。ただし次の発動を確実にするため、必ず `OK` に戻す。

---

## 7. 運用

- **ログ**: `journalctl -u scuttle-agent`。平常時は状態が変わったときだけ出る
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
| 発動したが LUKS が閉じなかった | `journalctl -u scuttle-fire`。電源断で鍵は消えているので保護としては成立している |
