# shellcheck shell=bash
# profiles/local-media-server.sh — 自宅のメディアサーバー
#
# 役割:  LUKS2 で暗号化した媒体 HDD の上で、S3 互換ストレージ (silo) と写真管理アプリ (immich-server) を動かす
# 秘密:  なし
# 依存:  docker, fuser (psmisc), umount, cryptsetup, dmsetup
#
# このファイルがこのノードの発動手順の唯一の定義。値は .env ではなくここに書く。
# fire.sh から source され phase1 が、install.sh から source され profile_check が呼ばれる。

MEDIA_MOUNT="/mnt/external-hdd"                # LUKS ボリュームのマウント先
LUKS_MAPPER="external-hdd"               # /dev/mapper/<名前>。/dev/sdX は起動ごとに変わりうるので使わない
KILL_CONTAINERS="silo immich-server"    # LUKS ボリュームを使っているコンテナ (空白区切り)

# インストール時の検証。mapper 名の typo は発動時まで気付けないので、ここで存在を確認する。
# ただし LUKS を閉じた状態でインストールすることもあるので、警告に留める。
profile_check() {
  need docker fuser umount cryptsetup dmsetup || return 1
  [[ -e "/dev/mapper/$LUKS_MAPPER" ]] \
    || log "warning: /dev/mapper/$LUKS_MAPPER does not exist right now (typo? or not unlocked yet)"
  mountpoint -q "$MEDIA_MOUNT" \
    || log "warning: $MEDIA_MOUNT is not a mountpoint right now"
}

# LUKS ボリュームを使っているプロセスを止め、umount し、dm-crypt の mapping を外す。
# どの段が失敗しても続行する。電源断で RAM 上の鍵は消えるので、ここでの失敗は致命ではない。
# 各段に個別の timeout を付けているのは、dockerd の応答待ちなど 1 つの段が Phase 1 全体の
# 時間予算 (既定 10 秒) を食い潰し、肝心の luksClose に到達しないのを防ぐため。
phase1() {
  # 1. LUKS ボリュームを使う既知のコンテナを SIGKILL する。
  #    graceful stop を待つ余裕は無く、S3 ストレージも DB も電源断相当の停止に耐える設計 (crash-safe)。
  # shellcheck disable=SC2086  # 空白区切りの複数コンテナ名を意図的に単語分割する
  run timeout 3 docker kill $KILL_CONTAINERS

  # 2. 殺し損ねた利用者 (シェル、バックアップジョブ等) を SIGKILL する。
  #    利用者が居ないと fuser は非ゼロを返すが、それは正常なので無視する。
  run timeout 1 fuser -km "$MEDIA_MOUNT"

  # 3. lazy (-l) + force (-f) で切り離す。
  #    -l により、まだ開いているファイルがあってもマウントツリーからは即座に外れる。
  run timeout 1 umount -lf "$MEDIA_MOUNT"

  # 4. 正規の手順で mapping を外す。利用者が残っていると Device busy で失敗する。
  if run timeout 2 cryptsetup close "$LUKS_MAPPER"; then
    return 0
  fi

  # 5. 強制。テーブルを error target に差し替えるので、利用者が残っていても crypt target は
  #    即座に破棄され、鍵はこの時点で解放される。デバイス自体は最後の利用者が閉じたら消える (--deferred)。
  #    cryptsetup close --deferred を使わないのは、それだと最後の利用者が閉じるまで鍵が残るため。
  run timeout 2 dmsetup remove --force --deferred "$LUKS_MAPPER"
}
