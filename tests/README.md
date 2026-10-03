# tests — 開発用 e2e テスト (Lima VM)

scuttle 自体 (agent.sh / fire.sh / lib.sh / install.sh) を変更したときに、破壊的な経路を Mac 上の使い捨て Lima VM で通すためのテスト。本番ノードでの確認手順は [README §5 実機テスト](../README.md#5-実機テスト) を参照。

---

## 1. 検証する範囲

| 検証する | 検証しない (実機テストで確認する) |
|---|---|
| LUKS の close (通常経路と `dmsetup --force` の強制経路) | 実際のノードスクリプト `profiles/local-media-server.sh` / `profiles/vps-hashicorp-vault.sh`。VM では両者を合成した `tests/profile.sh` を使う |
| Vault dev コンテナの seal API | seal-only ポリシーのトークンで seal できるか。VM では dev Vault の root トークンを使う |
| 実際の電源断と、再起動後に古い KILL を無視すること | Vault の `docker stop` フォールバック (VM では seal API が常に成功する) |
| Cloudflare API / DoH の読取り経路と fail-open | 本番レコード・本番トークンの設定値 |

右の列は [README §5.2 / §5.3](../README.md#52-ノード固有の確認-破壊なし) で各ノードを確認する。

---

## 2. 準備

### 2.1 Lima

```bash
brew install lima
```

### 2.2 テスト専用の TXT レコード

本番と同じゾーンに、**本番とは別名**の TXT レコードを作る。作り方と Record ID の取得は [README §2.1 / §2.4](../README.md#2-cloudflare-の準備) と同じ (Content `OK`、TTL 1 min、DNS only)。本番レコードを使うと、テストの KILL で本番ノードが落ちる。

### 2.3 テスト用 Edit トークン (scuttle-test-edit)

`tests/flag.sh` が KILL / OK を書き込むのに使う。

| 項目 | 値 |
|---|---|
| 権限 | Zone / DNS / Edit |
| Zone Resources | Include / Specific zone / 対象ゾーン |
| Client IP Address Filtering | Mac の送信元 IP に限定 |
| TTL | 短く (テスト期間だけ) |

Cloudflare はレコード単位のスコープを持たないので、このトークンは本番レコードも書き換えられる。Client IP 制限と短い TTL を付け、Mac 側 (`tests/.env`) にだけ置く。VM には Read トークンしか渡らない。

### 2.4 tests/.env

```bash
cp tests/.env.example tests/.env
$EDITOR tests/.env   # テスト用レコードの名前/ID、Zone ID、Read トークン、テスト用 Edit トークン
```

`tests/.env` は gitignore 済み。

---

## 3. 実行

```bash
./tests/e2e.sh all
```

最後に `passed=N failed=0` が出れば成功 (失敗があると終了コードが非ゼロ)。`all` は以下を上から順に実行する。

| ステージ | 内容 |
|---|---|
| `vm` | Ubuntu 24.04 VM を作成・起動する (存在すれば起動のみ) |
| `setup` | VM 内に loop デバイス上の LUKS ボリューム (利用者プロセス付き) と Vault dev コンテナを用意する |
| `deploy` | リポジトリを VM にコピーし、テスト用 `.env` と `tests/profile.sh` (VM 用ノードスクリプト) で `install.sh`。`agent.sh --once` が API 経由で `OK` を読めることを確認 |
| `stage-a` | `fire.sh --no-poweroff` を 2 回実走。通常経路 (`cryptsetup close` 成功) と、ブロックデバイスを握らせた強制経路 (`dmsetup remove --force` が crypt テーブルを error target に差し替える) |
| `stage-c` | `/etc/hosts` で `api.cloudflare.com` を潰して DoH 経路、`cloudflare-dns.com` も潰して fail-open |
| `stage-b` | agent 稼働中に `flag.sh kill` → VM が数秒で電源断 → 再起動 → 前回ブートの journal で全工程を確認 → `decision=stale` で落ちない → `flag.sh ok` |

ステージは個別にも実行できる。

```bash
./tests/e2e.sh stage-a
./tests/e2e.sh deploy 1     # dry-run (SCUTTLE_DRY_RUN=1) で導入し直す
./tests/e2e.sh destroy      # VM を削除する
```

---

## 4. 手動操作

テスト用レコードの値を見る・切り替える (Mac 側):

```bash
./tests/flag.sh show        # 現在の値 (Read トークン)
./tests/flag.sh kill        # "KILL:<現在時刻>" を書く (iPhone の KILL と同じ)
./tests/flag.sh ok          # "OK" に戻す
```

VM 内の使い捨て環境の状態を見る・作り直す:

```bash
limactl shell scuttle-test -- sudo bash -s status < tests/vm-setup.sh   # mapper / mount / Vault の状態
limactl shell scuttle-test -- sudo bash -s reopen < tests/vm-setup.sh   # 発動後に LUKS と Vault dev を作り直す
```

---

## 5. 注意

- テストが途中で失敗したら、`./tests/flag.sh show` でテスト用レコードが `KILL` のまま残っていないか確認し、残っていれば `./tests/flag.sh ok` で戻す
- Lima (vz) はゲストが自分で電源を切っても `limactl list` を `Running` のまま保持する。`e2e.sh` はホストエージェントのログ (`~/.lima/<VM>/ha.stderr.log`) で停止を検知し、`limactl stop -f` してから起動し直す
- VM の名前は `tests/.env` の `SCUTTLE_TEST_VM` で変えられる (既定 `scuttle-test`)。VM の hostname は `lima-<名前>` になり、これがノードスクリプト名になる

---

## 6. ファイル

| ファイル | 役割 |
|---|---|
| `e2e.sh` | テスト本体 (Mac 側で実行) |
| `vm-setup.sh` | VM 内で root として実行し、使い捨ての LUKS ボリューム・Vault dev・利用者プロセスを用意する |
| `profile.sh` | VM 用ノードスクリプト。deploy 時に `profiles/lima-<VM 名>.sh` として配置される |
| `flag.sh` | テスト用レコードの読み書き (Mac 側で実行) |
| `.env.example` | `tests/.env` の雛形 |
