# scuttle — 設計ドキュメント

> **scuttle** (自沈): 拿捕されそうな船を乗員自らが沈め、敵の手に渡さないこと。

scuttle は、ホームラボの複数ノードを **1 回の操作で自律的に停止させる分散キルスイッチ**である。
物理的な押収・盗難に備え、各ノードは暗号化ボリュームの鍵をメモリから消去し（LUKS close / Vault seal）、電源を落とす。
トリガーは Cloudflare DNS の TXT レコードであり、自前のコーディネーターサーバーを持たない。

---

## 1. 背景と脅威モデル

### 保護対象

| ノード | 保持するもの | 停止時に必要な処理 |
|---|---|---|
| メディアサーバー | LUKS2 で暗号化されたメディア HDD、S3 互換ストレージ (SSE-KMS)、写真管理アプリ | LUKS close、電源断 |
| Vault VPS | HashiCorp Vault（S3 ストレージの暗号鍵の KMS） | Vault seal、電源断 |
| その他のノード | 機密データは持たないが同じ網に居る | 電源断 |

### 想定する脅威

- **物理的な押収・盗難**: 稼働中のノードが第三者の手に渡る。稼働中はディスク暗号鍵が RAM に存在し、そのままではデータを読まれる。
- 対策の目標は「**数秒〜数十秒以内に、全ノードのデータを読めない状態にする**」こと。

### 想定しない脅威

- 電源断後の RAM に対するコールドブート攻撃
- LUKS パスフレーズや Vault unseal key の強要
- Cloudflare アカウントの侵害（侵害されると偽の発動＝全台停止の DoS が可能だが、データ漏洩には至らない）

### 運用上の制約

- 操作者は iPhone を持っているが、**常に VPN (NetBird) に接続しているとは限らない**。モバイル回線からそのまま発動できなければならない。
- 自前の VPS は可用性の面で信頼できない。**発動経路に自前サーバーを含めない**。
- Vault は設計上、再起動のたびに手動 unseal が必要（auto-unseal なし）。

---

## 2. 設計原則

1. **サーバーレス** — フラグの置き場は Cloudflare DNS。発動経路に自前サーバーが一切無い。押収される対象も、落ちて発動できなくなる対象も無い。
2. **Pull 型・自律動作** — 各ノードは外向き通信でフラグを監視し、自分で自分を落とす。ノード同士は互いに依存せず、通信もしない。ノードに受信ポートを開けない。ノード追加はエージェントを入れるだけ。
3. **Fail-open** — フラグが読めない（ネットワーク障害、API 障害）ときは何もしない。停電やネットワーク断で全台が落ちる事故を起こさない。
4. **電源断には必ず到達する** — 前段の処理（LUKS close、Vault seal）が失敗・タイムアウトしても、電源断は必ず実行する。電源断そのものが RAM 上の鍵を消すため、前段は「きれいに終わればなお良い」程度の位置付け。
5. **ノード固有の処理と共通処理を分離する** — 共通の枠組み（検出、タイムアウト制御、電源断、dry-run）は 1 か所に置き、ノード固有の処理はプロファイルとして小さく切り出す。
6. **秘密情報はコミットしない** — トークン等は `.env` に置き、`.env.example` で用途と取得方法を説明する。
7. **手作業はスクリプトに隠さず README に書く** — レコード作成、トークン発行、Shortcut 作成、復旧手順は文書化する。

---

## 3. システム構成

```mermaid
flowchart TB
    subgraph trigger["トリガー（操作者）"]
        phone["iPhone<br/>Shortcuts: KILL / OK"]
    end

    subgraph cf["Cloudflare（外部サービス・自前サーバー無し）"]
        txt[("DNS TXT レコード<br/>OK | KILL:&lt;発動時刻&gt;")]
        api["Cloudflare API<br/>api.cloudflare.com"]
        doh["DoH リゾルバ<br/>cloudflare-dns.com"]
        api --- txt
        doh -. "TTL 60s キャッシュ" .- txt
    end

    subgraph nodes["参加ノード（それぞれ自律的に動作）"]
        subgraph n1["メディアサーバー"]
            a1["scuttle-agent"] --> f1["scuttle-fire<br/>profile: media"]
        end
        subgraph n2["Vault VPS"]
            a2["scuttle-agent"] --> f2["scuttle-fire<br/>profile: vault"]
        end
        subgraph n3["その他ノード"]
            a3["scuttle-agent"] --> f3["scuttle-fire<br/>profile: generic"]
        end
    end

    phone -- "HTTPS PATCH<br/>(Edit トークン)" --> api
    a1 -- "GET (Read トークン)<br/>fallback: DoH" --> api
    a2 -- "GET (Read トークン)<br/>fallback: DoH" --> api
    a3 -- "GET (Read トークン)<br/>fallback: DoH" --> api
    a1 -. fallback .-> doh
    a2 -. fallback .-> doh
    a3 -. fallback .-> doh
```

### 通信の向き

- **iPhone → Cloudflare**: 発動・解除時のみ。モバイル回線から直接。
- **ノード → Cloudflare**: 各ノードが 5 秒ごとに外向きで読む。ノードには受信ポートを開けない。
- **ノード間**: 通信しない。Vault の seal は Vault VPS 自身のエージェントが行い、メディアサーバーはそれに関与しない。各ノードの発動が他ノードの状態や VPN の到達性に依存しないようにするため。

---

## 4. コンポーネント

### 4.1 フラグ: DNS TXT レコード

| 項目 | 値 |
|---|---|
| 名前 | `<ランダム文字列>.<ドメイン>`（例: `k7x2q9.example.com`） |
| 種別 | TXT |
| TTL | 60 秒（Free プランの下限。DoH フォールバック時の検知遅延の上限になる） |
| Proxied | off |
| 値（平常） | `OK` |
| 値（発動） | `KILL:<ISO 8601 発動時刻>`（例: `KILL:2026-09-20T12:34:56+09:00`） |

- `KILL:` で始まらない値は全て平常扱い。レコードが存在しない、値が解釈できない場合も平常扱い（fail-open）。
- 発動時刻は iPhone が書き込む現在時刻。ノード側の「古い KILL 無視」判定に使う（§6）。
- レコード名は推測されにくいランダム文字列にする。TXT は誰でも読めるため、名前の秘匿が実質的な読取りアクセス制御になる。値は `OK` か `KILL:時刻` しか含まないので、読まれても実害はない。

### 4.2 トリガー: iPhone Shortcuts

Shortcuts の「URL の内容を取得」で Cloudflare API を直接呼ぶ。自前 API は経由しない。

| Shortcut | 動作 |
|---|---|
| **KILL** | 「現在の日付」→「日付をフォーマット (ISO 8601)」→ `PATCH /zones/{zone_id}/dns_records/{record_id}` 本文 `{"content":"KILL:<時刻>"}` |
| **OK** | 同じエンドポイントに `{"content":"OK"}` |

- 認証: `Authorization: Bearer <Edit トークン>`。トークン権限は `Zone.DNS: Edit`、対象ゾーンは 1 つに限定。
- KILL Shortcut は Face ID 認証を必須にし、誤操作・盗難時の即時発動を防ぐ。
- iOS Shortcuts はクライアント証明書 (mTLS) を扱えないため、認証はベアラートークン方式とする。

### 4.3 検出器: `scuttle-agent`

各ノードで root の systemd サービスとして常駐し、フラグを監視する。

```
起動時:
  boot_ts ← /proc/stat の btime（ノードの起動時刻）

5 秒ごと:
  value ← Cloudflare API (timeout 3s)
          失敗なら DoH (timeout 3s)
          失敗なら「取得失敗」
  取得失敗        → ログのみ、次の tick へ（fail-open）
  value = OK      → 何もしない
  value = KILL:ts → ts >= boot_ts なら発動、そうでなければ「古い KILL」としてログのみ

発動:
  systemd-run で scuttle-fire を独立した unit として起動し、agent は正常終了する
```

- 依存は `curl` と `jq` のみ。
- `--dry-run`: 発動と判定した事実をログに出すだけで fire を呼ばず、監視を続ける。API/DoH への通信は実際に行う。

### 4.4 執行器: `scuttle-fire` とプロファイル

発動シーケンスの枠組み。ノード固有の処理（Phase 1）は `profiles/<name>.sh` に委譲し、共通処理（Phase 2: 電源断）は自身が実行する。

```
1. /etc/scuttle.env を読む
2. profiles/${SCUTTLE_PROFILE}.sh を source する（phase1 関数が定義される）
   プロファイルが無い場合も Phase 2 には必ず到達させる（phase1 を空関数にする）
3. Phase 1: phase1 を 10 秒のタイムアウト付きで実行
4. Phase 2: Phase 1 の成否にかかわらず電源断
```

各プロファイルは **`phase1` 関数を 1 つ定義するだけ**である。`run` ヘルパーを通してコマンドを実行することで、dry-run の制御をプロファイル側に漏らさない。

### 4.5 systemd との統合

| unit | 種類 | 役割 |
|---|---|---|
| `scuttle-agent.service` | 常駐 (`Restart=on-failure`) | 検出器。発動時は正常終了して再起動されない |
| `scuttle-fire` | `systemd-run` による transient unit | 執行器。`DefaultDependencies=no` で起動する |

`DefaultDependencies=no` にする理由: 既定では unit に `Conflicts=shutdown.target` が付き、電源断の処理が始まると unit ごと停止される。執行器は電源断を自分で開始したあと、それが完了しない場合のフォールバック（§7.2）を実行する必要があるため、shutdown トランザクションに巻き込まれてはならない。

---

## 5. 動作シーケンス

### 5.1 発動

```mermaid
sequenceDiagram
    autonumber
    participant P as iPhone
    participant CF as Cloudflare DNS
    participant AM as agent (media)
    participant FM as fire (media)
    participant AV as agent (vault)
    participant FV as fire (vault)
    participant V as Vault

    P->>CF: PATCH TXT = KILL:<now>
    CF-->>P: 200 OK

    loop 5 秒ごと（各ノード独立）
        AM->>CF: GET TXT（API, 失敗時 DoH）
        CF-->>AM: KILL:<ts>
        AV->>CF: GET TXT
        CF-->>AV: KILL:<ts>
    end

    Note over AM: ts >= boot_ts → 発動
    AM->>FM: systemd-run scuttle-fire
    AM-->>AM: exit 0
    Note over AV: ts >= boot_ts → 発動
    AV->>FV: systemd-run scuttle-fire
    AV-->>AV: exit 0

    par Phase 1 (media, 10s 上限)
        FM->>FM: docker kill → umount -l → cryptsetup close
    and Phase 1 (vault, 10s 上限)
        FV->>V: PUT /v1/sys/seal（失敗なら docker stop）
        Note over V: barrier key を RAM から消去
    end

    FM->>FM: Phase 2: SysRq s,u,o → poweroff -ff
    FV->>FV: Phase 2: SysRq s,u,o → poweroff -ff
```

### 5.2 agent の状態遷移

```mermaid
stateDiagram-v2
    [*] --> Idle: 起動 / boot_ts 記録
    Idle --> Reading: tick (5s)
    Reading --> Idle: 取得失敗（fail-open, ログのみ）
    Reading --> Idle: OK
    Reading --> Idle: KILL かつ ts < boot_ts（古い KILL, ログのみ）
    Reading --> Firing: KILL かつ ts >= boot_ts
    Firing --> [*]: systemd-run scuttle-fire → exit 0
    Reading --> Idle: KILL かつ dry-run（ログのみ、監視継続）
```

---

## 6. 読取り経路と古い KILL への対策

### 6.1 読取り経路

| 順序 | 経路 | 鮮度 | 真正性 | 備考 |
|---|---|---|---|---|
| 1 | Cloudflare API `GET /zones/{zone}/dns_records/{id}` | 即時 | TLS + Read トークン | 通常はここで完結 |
| 2 | DoH `https://cloudflare-dns.com/dns-query?name=...&type=TXT`（`accept: application/dns-json`） | TTL 分の遅延（最大 60 秒） | TLS、リゾルバが DNSSEC 検証（`AD` フラグ） | API 障害時のフォールバック |

- 最初に成功した経路の答えを採用する。API が生きている限り DoH は使われない。
- 権威 NS への直接問い合わせは採用しない。鮮度は最高だが平文で、経路上の攻撃者が偽の KILL を返せるため。
- ゾーンで DNSSEC を有効化し、DoH 応答の `AD: true` を採用条件に含める。

### 6.2 古い KILL の再検知対策

DoH のキャッシュにより、解除（`OK`）直後に再起動したノードが古い `KILL` を読む可能性がある。また、解除し忘れたまま起動したノードが再度落ちるのも避けたい。そのため次の判定規則を置く。

> **`KILL` の発動時刻がノードの起動時刻 (`btime`) 以上のときだけ発動する。**

| 状況 | 判定 |
|---|---|
| 稼働中に KILL が書かれた | `ts >= boot_ts` → 発動 |
| 解除後に再起動、DoH が古い KILL を返す | `ts < boot_ts` → 無視 |
| 解除し忘れて再起動 | `ts < boot_ts` → 無視（次に押せば新しい時刻なので発動する） |
| 発動中に落ちなかったノードが後から気付く | `ts >= boot_ts` → 発動 |

- 時計は NTP 同期を前提とする。
- 起動の数秒前に発動された、といった境界は考慮しない（起動操作をした本人が状況を把握している）。

---

## 7. 発動シーケンスの詳細

### 7.1 Phase 1: ノードプロファイル

Phase 1 全体を 10 秒で打ち切り、Phase 2 へ進む。

#### `media` — メディアサーバー

```mermaid
flowchart LR
    subgraph p1["Phase 1（10s 上限）"]
        direction LR
        k["docker kill<br/>&lt;KILL_CONTAINERS&gt;"] --> f["fuser -km<br/>&lt;MEDIA_MOUNT&gt;"] --> u["umount -lf<br/>&lt;MEDIA_MOUNT&gt;"] --> c["cryptsetup close<br/>&lt;LUKS_MAPPER&gt;"]
        c -- 失敗 --> d["dmsetup remove<br/>--force --deferred"]
    end
    p1 --> p2["Phase 2"]
```

| 段 | コマンド | 目的 |
|---|---|---|
| 1 | `docker kill <containers>` | LUKS ボリュームを使う既知のコンテナを SIGKILL する |
| 2 | `fuser -km <mount>` | 殺し損ねた利用者（シェル、バックアップジョブ等）を SIGKILL する |
| 3 | `umount -lf <mount>` | lazy + force で切り離す |
| 4 | `cryptsetup close <mapper>` | 正規の手順で mapping を外す |
| 5 | `dmsetup remove --force --deferred <mapper>`（4 が失敗した場合） | テーブルを error target に差し替えて crypt target を即座に破棄する。利用者が残っていても成立し、鍵はこの時点で解放される。デバイス自体は最後の利用者が閉じたときに消える |

- **利用者を先に殺す理由**: マウント中・使用中の dm-crypt デバイスは `cryptsetup close` が `Device is busy` で失敗する。段 1〜3 で成功率を上げ、それでも失敗したら段 5 で強制する。
- **`cryptsetup close --deferred` を使わない理由**: 最後の利用者が閉じるまで crypt テーブルが生きたままで、鍵は消えない。「エラーにならない」だけで目的（鍵の即時消去）を満たさない。
- **close 失敗は非致命**: 段 5 まで失敗しても電源断で RAM 上の鍵は消えるため、結果には影響しない。
- LUKS デバイスは mapper 名で参照する。`/dev/sdX` はブートごとに変わりうる。
- root ファイルシステムが載ったディスクは close できない（マウント中）。電源断で同等の保護が得られる。
- Vault の seal はこのプロファイルでは行わない。Vault VPS 自身のエージェントが同じフラグを見て seal する（§3「ノード間」）。

#### `vault` — Vault VPS

```
PUT http://127.0.0.1:8200/v1/sys/seal   (seal 専用トークン, timeout 5s)
  失敗なら docker stop -t 5 <vault container>
```

- seal を優先する理由: barrier key を即座に RAM から消す、Vault として正規の操作である。
- `docker stop` は API が応答しない場合の保険。プロセス終了によって同じ効果を得る。

#### `generic` — その他

Phase 1 は空。Phase 2 のみ実行する。

### 7.2 Phase 2: 電源断（全ノード共通）

```
sync
echo s > /proc/sysrq-trigger    # 全ファイルシステムを sync
echo u > /proc/sysrq-trigger    # 読み取り専用で再マウント
echo o > /proc/sysrq-trigger    # 電源断
3 秒待って生きていたら: systemctl poweroff -ff
```

- **graceful shutdown を行わない理由**: 押収シナリオでは秒単位の速さと確実さが最優先である。Postgres は WAL、S3 ストレージは fsync により電源断に対して crash-safe であり、データは壊れない。`systemctl poweroff` は停止に失敗した unit を最大 90 秒待つため採用しない。
- `kernel.sysrq` が SysRq `o` を許可している必要がある（Ubuntu 既定値 176 は許可）。
- `systemctl poweroff -ff` は systemd を経由せず直接 `reboot(2)` を呼ぶ。SysRq が無効な環境向けのフォールバック。

---

## 8. セキュリティ考察

| 観点 | 評価 |
|---|---|
| Edit トークンの漏洩（iPhone 盗難等） | 全台停止の DoS が可能。**データ漏洩には至らない**（むしろ保護される）。Face ID 必須の Shortcut と定期ローテーションで緩和 |
| Read トークンの漏洩（ノード押収等） | フラグの値が読めるだけ。実害なし |
| 偽の KILL の注入 | API・DoH ともに TLS で Cloudflare を認証しているため、Cloudflare アカウント侵害が必要。署名検証は不要と判断 |
| レコード名の露出 | 誰でも値を読めるようになるが、値に秘密は含まれない |
| ノードの攻撃面 | 受信ポートを一切開けない。外向き HTTPS のみ |
| フラグ置き場の可用性 | Cloudflare DNS / API に依存。自前 VPS より遥かに高い。API 障害時は DoH（エッジ）にフォールバック |
| 電源断後の RAM | コールドブート攻撃は対象外 |
| 未暗号化 swap | 鍵素材が swap に残りうる。swap を無効化するか暗号化する（scuttle の範囲外だがノード側の前提条件） |

---

## 9. 設定

ノード固有の値は `/etc/scuttle.env`（root, 0600）に置く。`.env.example` をリポジトリにコミットし、各ノードで `.env` を手書きして `install.sh` が配置する。

| 変数 | 使うプロファイル | 用途 |
|---|---|---|
| `SCUTTLE_PROFILE` | 全て | `media` / `vault` / `generic` |
| `SCUTTLE_CF_ZONE_ID` | 全て | API 読取り対象ゾーン |
| `SCUTTLE_CF_RECORD_ID` | 全て | API 読取り対象レコード |
| `SCUTTLE_CF_READ_TOKEN` | 全て | `Zone.DNS: Read` のみのトークン |
| `SCUTTLE_RECORD_NAME` | 全て | DoH 用のレコード FQDN |
| `SCUTTLE_KILL_CONTAINERS` | media | LUKS デバイスを使用中のコンテナ名（空白区切り） |
| `SCUTTLE_MEDIA_MOUNT` | media | LUKS ボリュームのマウント先 |
| `SCUTTLE_LUKS_MAPPER` | media | LUKS mapper 名 |
| `SCUTTLE_VAULT_ADDR` | vault | Vault のアドレス（通常 `http://127.0.0.1:8200`） |
| `SCUTTLE_VAULT_SEAL_TOKEN` | vault | `sys/seal` のみ許可されたトークン |
| `SCUTTLE_VAULT_CONTAINER` | vault | `docker stop` 対象のコンテナ名 |

---

## 10. リポジトリ構成

```
scuttle/
  agent.sh                  検出器（全ノード共通、--dry-run 対応）
  fire.sh                   執行器の枠組み（Phase 1 をプロファイルに委譲、Phase 2 は共通）
  lib.sh                    log / run（dry-run 時は表示のみ）/ with_timeout などの共通関数
  profiles/
    media.sh                phase1: docker kill → fuser -km → umount -lf → luksClose (失敗時 dmsetup --force)
    vault.sh                phase1: sys/seal → 失敗なら docker stop
    generic.sh              phase1: なし
  scuttle-agent.service     systemd unit
  install.sh                /usr/local/lib/scuttle/ へ配置、.env → /etc/scuttle.env、unit 有効化（冪等）
  .env.example              全変数の用途と取得方法
  README.md                 手作業手順（レコード作成、トークン発行、Shortcut、復旧、テスト）
  DESIGN.md                 本書
```

- 全ノードに同じディレクトリ一式を配布し、どのプロファイルを使うかは `.env` の `SCUTTLE_PROFILE` が決める。ノード別ブランチや別ファイル群は持たない。
- 新しい種類のノードを追加するときは `profiles/` にファイルを 1 つ足し、`.env.example` に変数を追記する。既存ノードには影響しない。

---

## 11. 運用

### 11.1 デプロイ

```
git pull
cp .env.example .env        # 初回のみ。SCUTTLE_PROFILE と各値を埋める
sudo ./install.sh           # 冪等。更新時も同じ
```

全ノードが同じコミットを動かすため、ノードごとのバージョン管理は不要。

### 11.2 復旧手順

1. **OK** Shortcut で TXT を `OK` に戻す
2. 各ノードの電源を入れる（VPS はプロバイダのコンソールから）
3. メディアサーバー: LUKS を解錠する（ブート時パスフレーズ）
4. Vault VPS: `vault operator unseal` を閾値回数実行する
5. メディアサーバー: KMS 依存のサービス (S3 ストレージ等) を起動する

手順 1 を飛ばしても、§6.2 の規則により起動直後のノードが再度落ちることはない。ただし次の発動を確実にするため、必ず `OK` に戻す。

### 11.3 テスト計画

破壊的操作は段階的に検証する。

| 段階 | 内容 | 破壊性 |
|---|---|---|
| 1 | `agent --dry-run` + `fire --dry-run`。本番レコードに KILL を書き、判定とログを確認 | なし |
| 2 | loop デバイス上のテスト用 LUKS ボリュームを `SCUTTLE_LUKS_MAPPER` に指定し、`fire --no-poweroff` で Phase 1 を実走 | テスト用ボリュームのみ |
| 3 | Vault dev モードのテストインスタンスに対して seal を確認 | テストインスタンスのみ |
| 4 | 各ノードで実際に電源断まで通し、復旧手順を検証 | 本番。計画停止として実施 |

---

## 12. 非目標と将来の拡張

### 非目標

- **デッドマンスイッチ**（一定時間フラグが読めなければ自動発動）— fail-open の原則と矛盾する。停電やネットワーク断で全台が落ちる事故を招くため、scuttle には含めない。必要なら別のスイッチとして明示的に設計する。
- ノードへの push 通知、コーディネーターサーバー、mTLS 入口 — サーバーレス・pull 型で不要になった。

### 将来の拡張候補

- **副経路の追加**: Cloudflare 以外のフラグ置き場（別 DNS プロバイダ、オブジェクトストレージ）を agent が併読し、いずれかが KILL なら発動する。Cloudflare 障害時の冗長化。
- **ack の記録**: fire が電源断直前に外部へ通知を送り、どのノードが落ちたかを後から確認できるようにする。復旧時の状況把握に使う。
- **権威 NS 直接問い合わせ**: 鮮度最優先で第 3 の読取り経路として追加する場合は、偽 KILL が DoS に留まることを許容した上で導入する。
