# WebLink11 本番用nginx設定の準備

確認日: 2026-12-08 JST。
本番設定は未読込の状態で準備し、業務アプリ起動・通知送信許可・切替とは分けて扱います。

## 既存2台の比較

SSH後suで両台の `nginx -T` と待受を確認しました。nginx.confはコメント・空白を除くと一致。
実行中サーバーの設定変更・reloadは行っていません。

| 項目 | 既存WebLink1・2 | WebLink11の本番用候補 |
|---|---|---|
| nginx版 | WebLink1: 1.23.2 / WebLink2: 1.23.3 | 1.26.3、適用済みAlmaLinux修正版RPMを維持 |
| 受信 | HTTP、IPv4 80番、Host指定なし | HTTP 80番、server_name _ |
| Python上流 | 127.0.0.1:59100 | 127.0.0.1:59100 |
| 転送先URL | location / → upstream frontends | /out_bound完全一致 → 専用upstream、URIを保持 |
| 転送ヘッダー | Host=$http_host、X-Real-IP、X-Scheme、proxy_redirect off | 同じ設定 |
| プロキシHTTP版 | 旧nginxの既定1.0 | 1.0を明示 |
| 接続・送受信timeout | 既定60秒 | 60秒を明示 |
| クライアントkeepalive | 65秒 | 65秒 |
| nginx本文上限 | 50M | 50Mを維持 |
| 静的ファイル | /static/から業務Webルート配下を配信 | 専用の公開asset領域から配信 |
| query付きstaticのexpires | max | maxを維持 |
| Serverヘッダー | 上流Serverの通過を明示 | バージョン通過を追加せず、server_tokens off |
| ログ | request・referer・UA・送信元などを記録 | 通知ルート固定の結果・時間・サイズのみ。本文・query・認証値は記録しない |
| 管理画面 | 対応なし | 本番用80番では/opsを404、別の管理経路で扱う |
| firewalld | 両台とも停止 | 新サーバーの現行制限を維持。停止・開放しない |

既存はnginxの / がすべてPythonへ転送する構成ですが、移行アプリが提供する業務routeは
/out_boundです。候補ではこのrouteと静的assetだけを公開し、それ以外は404にしています。
通知の二重送信を避けるため、upstreamへの自動再試行もoffにしています。
旧ノード自体は59100を全IPv4で待ち受けていますが、新アプリのloopback限定は維持します。

## 管理するファイル

- `deploy/nginx/weblink-production.conf`: httpコンテキストへ将来追加する本番用設定。
- `scripts/prepare_weblink_production_nginx.py`: 候補の配置・静的asset準備・構文検査だけを行うroot用スクリプト。
- `tests/test_nginx_production_preparation.py`: 候補生成、静的asset制限、転送・ログ・非有効化の検証。

スクリプトはWebLink11のホスト名と引数で指定した両IPv4を照合します。実IPはGit管理する
テンプレートへ埋め込みません。各候補を内容hash付きのディレクトリへ置きます。

```text
/etc/nginx/prepared/production-<設定hash先頭12桁>/
  weblink-production.conf        本番用候補（通常のconf.dから未読込）
  nginx-production-check.conf    現行設定＋候補を検査する一時用途のmain設定
  prepared.json                  配置元commit、hash、検査結果、保全先
```

`/var/lib/weblink-nginx/static/` は公開用の静的asset専用です。root:nginx、dir0750/file0640。
業務コード・env・APNs鍵の権限をnginxへ広げず、許可拡張子の通常ファイルだけをコピーします。
symlink・隠しファイル・Pythonやenvファイルは公開対象にしません。
今後Gitから通知アプリを更新する際は、変更したstaticもこの領域へ同期して検査します。

配置前の現行mainと比較用hash・サービス・待受・firewall状態は、root専用の
`/var/lib/weblink-nginx/preparation-backups/` に保全します。
検査失敗時に戻す対象は候補だけであり、業務env・unit・実行中のnginx設定は書き換えません。

## 今回の準備では有効化しないもの

conf.dへの本番設定追加、nginx reload/restart、80/443のfirewall許可、WebFrontの呼出し先、
LB/DNS/NAT、Pythonアプリの起動・自動起動、通知送信の許可は変更しません。
TLS/443は既存2台にもなく、今回は追加しません。
Dashboardを本番80番に公開することもありません。

スクリプトは通常の `nginx -t` に加えて、検査用mainへ候補を含めた
`nginx -t -c <nginx-production-check.conf>` を実行します。
検査用mainは稼働用ではなく、`nginx -c` や `nginx -s reload -c` に使用しないでください。
本番候補が通常の `nginx -T` に含まれないことも確認します。

## 切替前に確認する差分

**nginxの50Mに対して、移行済みTornadoのmax_body_sizeは1MiBです。**
今回nginxは旧値を維持し、Pythonコードは変更していません。
1MiBを超える通知リクエストが必要なら、実際の最大サイズ・用途を確認し、アプリ側上限を
変更して試験する必要があります。nginxを50Mにするだけで、アプリも50Mを受理するわけではありません。

本番のHTTP受信元・管理/サービスNICでの許可、WebFront呼出し先、LB/NATの経路も
有効化作業時に確定します。旧ノードのfirewalld停止を新サーバーへコピーしません。
通知APIの実リクエストや実送信は今回の検査に使用しません。

## 将来の有効化と切戻し

実施には本番切替の別指示が必要です。最新Gitの候補を現行nginx設定に対して再検査し、
承認済みの受信元制限、業務アプリの起動・送信許可・接続先切替をそれぞれ確認して進めます。
候補をconf.dへ追加する場合も、検査用mainを丸ごと稼働設定へ上書きしません。

切戻しは追加した本番includeだけを外してnginx -t後にreloadする方式とし、
業務env・DB・cronを古いバックアップへ戻す作業と混同しません。
設定準備だけを行った現段階では、稼働経路を変更していないため業務の切戻しは不要です。
