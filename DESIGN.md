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
5. **ノード固有の処理と共通処理を分離する** — 共通の枠組み（検出、タイムアウト制御、電源断、dry-run）は 1 か所に置き、ノード固有の手順と値は **1 ノード = 1 ファイル**のノードスクリプトに閉じ込める。`.env` にノード固有の値を持ち込まない。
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
            a1["scuttle-agent"] --> f1["scuttle-fire<br/>profiles/local-media-server.sh"]
        end
        subgraph n2["Vault VPS"]
            a2["scuttle-agent"] --> f2["scuttle-fire<br/>profiles/vps-hashicorp-vault.sh"]
        end
        subgraph n3["その他ノード"]
            a3["scuttle-agent"] --> f3["scuttle-fire<br/>profiles/generic.sh"]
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
- KILL Shortcut は先頭に確認ダイアログ（キャンセル付きアラート）を置いて誤タップを防ぐ。iOS のアプリロック (Face ID) が使えるなら Shortcuts アプリに掛ける。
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

### 4.4 執行器: `scuttle-fire` とノードスクリプト

発動シーケンスの枠組み。ノード固有の処理（Phase 1）は `profiles/<node>.sh` に委譲し、共通処理（Phase 2: 電源断）は自身が実行する。

```
1. /etc/scuttle.env を読む
   読めない場合も止まらず、既定値（実走、profile=generic）で続ける
2. profiles/${SCUTTLE_PROFILE}.sh を source する（phase1 関数が定義される）
   ファイルが無い場合も Phase 2 には必ず到達させる（phase1 を空関数にする）
3. Phase 1: phase1 を 10 秒のタイムアウト付きで実行
4. Phase 2: Phase 1 の成否にかかわらず電源断
```

#### ノードスクリプトの契約

`profiles/` には `generic.sh`（Phase 1 なし）と、**ノード 1 台につき 1 ファイル**のノードスクリプトだけを置く。役割の型（「メディアサーバー用」「Vault 用」）を作ってパラメータ化するのではなく、そのノードの手順と値をそのファイルに直書きする。

| 要素 | 必須 | 内容 |
|---|---|---|
| ヘッダコメント | 必須 | 役割、要求する秘密（`.env` の変数名）、依存コマンド。このファイルがそのノードの唯一の説明書になる |
| 値の定義 | 任意 | マウント先、mapper 名、コンテナ名、アドレス等をファイル先頭のシェル変数として定義する |
| `phase1()` | 必須 | 発動時に `scuttle-fire` がタイムアウト付きで呼ぶ |
| `profile_check()` | 任意 | インストール時に `install.sh` が呼ぶ。依存コマンド・秘密・デバイスの存在を検証し、失敗すればインストールを中止させる |

- 破壊的コマンドは `run` ヘルパーを通す。dry-run の制御をノードスクリプト側に漏らさないため。
- **秘密はノードスクリプトに書かない**。git で管理されるファイルだからである。秘密は `.env` に置き、ノードスクリプトは変数名で参照する。
- 同じ役割のノードが複数あっても、共通ライブラリに切り出さずファイルを複製してよい。1 ファイルを読めばそのノードの全てが分かることを、重複排除より優先する。

### 4.5 systemd との統合

| unit | 種類 | 役割 |
|---|---|---|
| `scuttle-agent.service` | 常駐 (`Restart=on-failure`) | 検出器。発動時は正常終了して再起動されない |
| `scuttle-fire` | `systemd-run` による transient unit | 執行器。`DefaultDependencies=no` で起動する |

`DefaultDependencies=no` にする理由: 既定では unit に `Conflicts=shutdown.target` が付き、systemd の shutdown トランザクションが始まると unit ごと停止される。Phase 2 の主経路（`systemctl poweroff -ff`）は systemd を経由しないのでこの問題は起きないが、フォールバックの SysRq `o` は graceful shutdown を開始する（§7.2）。その途中で執行器が殺されると、さらに後段のフォールバックに進めなくなるため、shutdown トランザクションの対象から外しておく。

---

## 5. 動作シーケンス

### 5.1 発動

```mermaid
sequenceDiagram
    autonumber
    participant P as iPhone
    participant CF as Cloudflare DNS
    participant AM as agent (media server)
    participant FM as fire (media server)
    participant AV as agent (vault vps)
    participant FV as fire (vault vps)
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

    par Phase 1 (media server, 10s 上限)
        FM->>FM: docker kill → umount -l → cryptsetup close
    and Phase 1 (vault vps, 10s 上限)
        FV->>V: PUT /v1/sys/seal（失敗なら docker stop）
        Note over V: barrier key を RAM から消去
    end

    FM->>FM: Phase 2: sync, SysRq s,u → systemctl poweroff -ff
    FV->>FV: Phase 2: sync, SysRq s,u → systemctl poweroff -ff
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

### 7.1 Phase 1: ノードスクリプト

Phase 1 全体を 10 秒で打ち切り、Phase 2 へ進む。以下は現在のノードスクリプトの内容。

#### `local-media-server.sh` — 自宅のメディアサーバー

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
- Vault の seal はこのノードでは行わない。Vault VPS 自身のエージェントが同じフラグを見て seal する（§3「ノード間」）。

#### `vps-hashicorp-vault.sh` — Vault VPS

```
PUT http://<NetBird IP>:8200/v1/sys/seal   (seal 専用トークン, timeout 5s)
  失敗なら docker stop -t 5 hashicorp-vault
```

- Vault のリスナーは NetBird の IP にしかバインドしていないため、`127.0.0.1` ではなくそのノードの NetBird IP を使う。

- seal を優先する理由: barrier key を即座に RAM から消す、Vault として正規の操作である。
- `docker stop` は API が応答しない場合の保険。プロセス終了によって同じ効果を得る。

#### `generic.sh` — その他

Phase 1 は空。Phase 2 のみ実行する。

### 7.2 Phase 2: 電源断（全ノード共通）

```
sync
echo s > /proc/sysrq-trigger                        # 緊急 sync
echo u > /proc/sysrq-trigger                        # 全ファイルシステムを読み取り専用で再マウント
systemctl poweroff -ff                              # 主経路: reboot(2) を直接呼ぶ
--- ここから下は上が失敗した場合のフォールバック（各 3〜5 秒待って次へ） ---
poweroff -f                                         # 非 systemd ホスト向け
echo /nonexistent > /proc/sys/kernel/poweroff_cmd   # SysRq o を純カーネル強制電源断にする仕込み
echo o > /proc/sysrq-trigger                        # 強制電源断（下記）
echo b > /proc/sysrq-trigger                        # 最終手段: 即時再起動
```

- **graceful shutdown を行わない理由**: 押収シナリオでは秒単位の速さと確実さが最優先である。Postgres は WAL、S3 ストレージは fsync により電源断に対して crash-safe であり、データは壊れない。通常の `systemctl poweroff` は停止に失敗した unit を最大 90 秒待つため採用しない。
- **`systemctl poweroff -ff` を主経路にする理由**: systemd (PID 1) を経由せず `reboot(2)` を直接呼ぶ唯一の標準的な手段であり、即座にカーネルが電源を切る。その前に SysRq `s`/`u` でファイルシステムを同期・読み取り専用にしておくことで、次回起動時の fsck を軽くする。
- **`poweroff -f`**: systemd 環境では `systemctl poweroff -f`（`-f` 1 つ）と同じで、unit の停止は飛ばすが PID 1 に依頼する。主経路が失敗した状況で効く見込みは薄いが、systemd でないホスト（busybox / sysvinit）では直接の syscall になるため、`generic.sh` を使う雑多なノードのために残す。
- **SysRq `o` と `kernel.poweroff_cmd`**: `o` は「orderly poweroff」で、カーネルはまず `kernel.poweroff_cmd`（既定 `/sbin/poweroff`、systemd 環境では `systemctl poweroff`）を起動する。そのままでは通常の graceful shutdown になり、速さの要件を満たさない。カーネルが自ら `emergency_sync()` → `kernel_power_off()` を実行するのは、このコマンドの exec に失敗したときだけなので、存在しないパスを書いてから `o` を送ることで、ユーザー空間（`systemctl` バイナリ、PID 1）に一切依存しない即時電源断の経路にする。
- **SysRq `b`**: `emergency_restart()` を直接呼ぶ、カーネル内で最も無条件な操作。電源断ではなく再起動なので RAM は通電したままだが、root も media HDD も LUKS なので再起動後はパスフレーズ待ちで止まり、データは読めない。動き続けるよりは良いので最終手段として置く。
- `kernel.sysrq` が `s` (16), `u` (32), `o`/`b` (128) を許可している必要がある（Ubuntu 既定値 176 は全て許可）。許可されていなくても `systemctl poweroff -ff` は動くので、電源断自体は成立する。
- **残る限界**: `reboot(RB_POWER_OFF)` はカーネルに `pm_power_off` が無い環境（ACPI 電源断に非対応の VM 等）では halt になり、CPU は止まるが RAM は通電したままになる。一般的な x86 サーバーと VPS では起きない。

---

## 8. セキュリティ考察

| 観点 | 評価 |
|---|---|
| Edit トークンの漏洩（iPhone 盗難等） | 全台停止の DoS が可能。**データ漏洩には至らない**（むしろ保護される）。ただし Cloudflare のトークンはレコード単位ではなく**ゾーン単位**でしかスコープできないため、フラグと同じゾーンにある他のレコード（VPN 管理サーバーの名前等）も書き換えられる。専用ゾーンに分離すればこの影響は消えるが、本設計では同一ゾーンを許容し、Shortcut の確認ダイアログ、定期ローテーション、Client IP 制限・短い TTL（テスト用トークン）で緩和する |
| Read トークンの漏洩（ノード押収等） | フラグの値が読めるだけ。実害なし |
| 偽の KILL の注入 | API・DoH ともに TLS で Cloudflare を認証しているため、Cloudflare アカウント侵害が必要。署名検証は不要と判断 |
| レコード名の露出 | 誰でも値を読めるようになるが、値に秘密は含まれない |
| ノードの攻撃面 | 受信ポートを一切開けない。外向き HTTPS のみ |
| フラグ置き場の可用性 | Cloudflare DNS / API に依存。自前 VPS より遥かに高い。API 障害時は DoH（エッジ）にフォールバック |
| 電源断後の RAM | コールドブート攻撃は対象外 |
| 未暗号化 swap | 鍵素材が swap に残りうる。swap を無効化するか暗号化する（scuttle の範囲外だがノード側の前提条件） |

---

## 9. 設定

設定は 2 か所に分かれる。

| 置き場所 | 内容 | git 管理 |
|---|---|---|
| `profiles/<node>.sh` | ノード固有の**手順と値**（マウント先、mapper 名、コンテナ名、アドレス） | する |
| `/etc/scuttle.env`（root, 0600） | 全ノード共通の設定と、**秘密** | しない（`.env.example` のみコミット） |

`.env` の変数:

| 変数 | 用途 |
|---|---|
| `SCUTTLE_PROFILE` | 使うノードスクリプト名（`profiles/<この値>.sh`）。必須。存在しなければ `install.sh` は中止する |
| `SCUTTLE_CF_ZONE_ID` | API 読取り対象ゾーン |
| `SCUTTLE_CF_RECORD_ID` | API 読取り対象レコード |
| `SCUTTLE_CF_READ_TOKEN` | `Zone.DNS: Read` のみのトークン |
| `SCUTTLE_RECORD_NAME` | DoH 用のレコード FQDN |
| `SCUTTLE_DRY_RUN` | `1` で発動せずログのみ |
| `SCUTTLE_POLL_INTERVAL` `SCUTTLE_HTTP_TIMEOUT` `SCUTTLE_DOH_REQUIRE_AD` `SCUTTLE_PHASE1_TIMEOUT` | 調整値（通常は既定のまま） |
| `SCUTTLE_VAULT_SEAL_TOKEN` | `vps-hashicorp-vault.sh` が要求する秘密。`sys/seal` のみ許可されたトークン |

ノードスクリプトが新たな秘密を要求する場合は、`.env.example` の「ノードスクリプトが要求する秘密」の節に、どのスクリプトが使うかを添えて追記する。

---

## 10. リポジトリ構成

```
scuttle/
  agent.sh                  検出器（全ノード共通、--dry-run 対応）
  fire.sh                   執行器の枠組み（Phase 1 をノードスクリプトに委譲、Phase 2 は共通）
  lib.sh                    log / run（dry-run 時は表示のみ）/ need / require_vars などの共通関数
  profiles/                 generic.sh と、ノード 1 台につき 1 ファイル
    generic.sh              phase1: なし
    local-media-server.sh   phase1: docker kill → fuser -km → umount -lf → luksClose (失敗時 dmsetup --force)
    vps-hashicorp-vault.sh  phase1: sys/seal → 失敗なら docker stop
  scuttle-agent.service     systemd unit
  install.sh                /usr/local/lib/scuttle/ へ配置、.env → /etc/scuttle.env、unit 有効化（冪等）
  .env.example              全変数の用途と取得方法
  README.md                 手作業手順（レコード作成、トークン発行、Shortcut、実機テスト、復旧）
  tests/                    開発用 e2e（Lima VM）。手順は tests/README.md
  DESIGN.md                 本書
```

- 全ノードに同じディレクトリ一式を配布し、どのノードスクリプトを使うかは `.env` の `SCUTTLE_PROFILE` が決める。ノード別ブランチは持たない。
- ノードを追加するときは `profiles/<node>.sh` を 1 つ書き、そのノードの `.env` で `SCUTTLE_PROFILE` を指す。秘密が必要なら `.env.example` に追記する。既存ノードには影響しない。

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
| 1 | 本番ノードで `SCUTTLE_DRY_RUN=1` のまま導入し、本番レコードに KILL を書いて判定とログを確認。`fire --dry-run` で Phase 1 の手順を確認 | なし |
| 2 | Mac 上の Linux VM に使い捨ての環境（loop デバイス上の LUKS ボリューム、Vault dev インスタンス）を作り、VM 用のノードスクリプトで発動 → 実際の電源断 → 再起動後に古い KILL を無視することまで通す。フラグは本番ゾーンに追加した**テスト専用の TXT レコード**を使い、本物の API / DoH 経路を検証する | VM のみ |
| 3 | 各本番ノードで実際に電源断まで通し、復旧手順を検証 | 本番。計画停止として実施 |

段階 2 のテスト用 Edit トークンは、Cloudflare がレコード単位のスコープを持たないためゾーン全体を編集できる。Client IP 制限と短い TTL を付け、Mac 側にだけ置き、VM には Read トークンしか渡さない。

---

## 12. 非目標と将来の拡張

### 非目標

- **デッドマンスイッチ**（一定時間フラグが読めなければ自動発動）— fail-open の原則と矛盾する。停電やネットワーク断で全台が落ちる事故を招くため、scuttle には含めない。必要なら別のスイッチとして明示的に設計する。
- ノードへの push 通知、コーディネーターサーバー、mTLS 入口 — サーバーレス・pull 型で不要になった。

### 将来の拡張候補

- **副経路の追加**: Cloudflare 以外のフラグ置き場（別 DNS プロバイダ、オブジェクトストレージ）を agent が併読し、いずれかが KILL なら発動する。Cloudflare 障害時の冗長化。
- **ack の記録**: fire が電源断直前に外部へ通知を送り、どのノードが落ちたかを後から確認できるようにする。復旧時の状況把握に使う。
- **権威 NS 直接問い合わせ**: 鮮度最優先で第 3 の読取り経路として追加する場合は、偽 KILL が DoS に留まることを許容した上で導入する。
