# WebLink cron確認・無効状態での保管

確認日: 2026-12-08 JST。
既存2台の全ローカルユーザーのcrontab、/etc/crontab、/etc/anacrontab、
/etc/cron.d、cron.hourly/daily/weekly/monthlyとsystemd timerを読み取り確認しました。
旧サーバーの設定・プロセスは変更していません。

## WebLink固有の登録

両台とも、rootのcrontabにMAILTO設定と次の1件があり、内容は一致しました。
ほかのローカルユーザーにはcrontab登録がありませんでした。

```cron
@reboot python /var/www/html/WebLinkApp/main.py
```

これは定期的な通知送信バッチではなく、crond起動時に常駐アプリを立ち上げる登録です。
独自の毎分・毎時バッチなどは見つかりませんでした。
秘密値や通知先になり得るMAILTOの実値は、このリポジトリへ転記しません。

## 管理者が設置した定期処理（変更・移設対象外）

以下はサーバー管理者が設置・管理する処理です。今回の作業では停止・変更・移設しません。
確認一覧として記録し、WebLink11への保管対象にも含めません。

| 場所 | 内容 | 旧2台 |
|---|---|---|
| /etc/crontab | SHELL/PATH/MAILTOのみ。直接のjobなし | 共通 |
| /etc/cron.d/0hourly | 毎時01分にrun-parts /etc/cron.hourly | 共通 |
| /etc/cron.hourly/0anacron | anacron起動・既実行確認 | 共通 |
| /etc/anacrontab | cron.daily/weekly/monthlyを実行。遅延・時間帯設定あり | 共通 |
| /etc/cron.daily/logrotate | 日次のログローテーション | 共通 |
| /etc/cron.d/raid-check | 日曜01:00に/usr/sbin/raid-check | 共通 |
| cron.weekly / cron.monthly | 配下の追加スクリプトなし | 共通 |

旧2台のこれらの設定・スクリプトはファイルhashも一致しました。
anacronはdailyの基本遅延5分、weekly25分、monthly45分、ランダム遅延最大45分、
実行時間帯3〜22時の設定です。電源停止などで未実行だった処理を補うため、
厳密な毎日の固定時刻と同一視しません。

cronとは別に、旧2台にはdnf-makecache / mlocate-updatedb / unbound-anchor /
systemd-tmpfiles-cleanの4つのsystemd timerもありました。

## WebLink11への持込み方法

保管するのはWebLink固有の起動登録1件だけです。管理者のシステムcron・periodicスクリプト・
timer・MAILTO設定を移設しません。root専用の `/etc/weblink/prepared-cron/` 配下に、
全行コメントの `.disabled.txt` として保管します。元ファイルへの書込み・crontab登録・
cron.dへの追加・実行権限付与は行いません。調査記録はローカルの権限を絞った領域に保全します。

Gitには安全な共通の参照例だけを
`deploy/cron/weblink-legacy-root.crontab.disabled` として含めています。

WebLink11には既に新OSの0hourly/anacronと、logrotate、raid-check等を含む
systemd timerが存在します。これらの管理者設定は維持し、旧OSの設定を重ねて有効化しません。
旧OSのcron.daily/logrotateやraid-check cronを登録すると、新OSのtimerと重複するおそれがあります。

## 起動方式と将来の有効化

通知アプリの起動は、専用ユーザー・専用venv・EnvironmentFileを使う既存の
`weblink.service` へ統一します。旧root cronをそのまま有効化すると、rootで環境依存の
`python` を実行することになり、systemdとの二重起動や資格情報の読込み漏れにつながります。

本番移行まで、weblink.serviceはinactive/disabled、通知送信設定は0のまま維持します。
今回の保管ファイルは再起動後も自動実行されません。
将来起動を指示された場合も、コメントを外して旧cronを登録せず、承認されたsystemd方式で
起動・自動起動・送信許可をそれぞれ確認して扱います。

## 2026-12-10のユーザー指示

アプリの自動起動を有効化する明示指示を受領しました。rootのアプリ用@rebootブロックから
weblink.serviceとweblink-ops-dashboard.serviceをstartします。既存管理者cronはそのまま維持し、
旧python直接起動の行は有効化しません。登録にはscripts/install_weblink_app_cron.pyを使用します。
