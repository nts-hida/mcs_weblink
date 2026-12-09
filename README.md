# WebLink11 サーバーアプリケーション群

WebLink11へ配置するアプリケーション群を、1つのGitHubリポジトリで管理します。
WebLink1・WebLink2のPythonコードを統合した通知アプリと、運用ダッシュボードの両方を含みます。
現在のローカルフォルダ `weblink-app/` が、このリポジトリのルートです。
認証情報や鍵は外部設定へ分離し、旧ソースの原本はリポジトリ外に保全しています。

## リポジトリ全体の管理範囲

| アプリケーション | 主なコード | unit | サーバー上の配置先 |
|---|---|---|---|
| WebLink通知アプリ（旧2台の統合版） | main.py、runtime_config.py、apns_client.py、static/ | weblink.service | /var/www/html/WebLinkApp/ |
| 運用ダッシュボード | ops_dashboard.py、dashboard_core.py、dashboard_static/ | weblink-ops-dashboard.service | /opt/weblink/dashboard/ |

両アプリのコード・画面・依存lock・systemd/nginx設定例・導入スクリプト・試験・運用資料を
同じリポジトリに含め、共通のcommit履歴とCIで管理します。
今後WebLink11向けのアプリを追加する場合も、このリポジトリへ追加します。

```text
weblink-app/                     リポジトリルート（.gitはここに1つ）
├── main.py                     通知アプリ
├── runtime_config.py
├── apns_client.py
├── static/
├── requirements.in / requirements.lock
├── ops_dashboard.py            運用ダッシュボード
├── dashboard_core.py
├── dashboard_static/
├── dashboard/                  Dashboard用lock・設定例
├── deploy/                     通知アプリ用設定例
├── scripts/                    導入・検証・限定helper
├── tests/                      両アプリの試験
├── docs/                       共通の運用資料
└── .github/workflows/           共通CI
```

サーバー上では各アプリを専用ユーザー・専用venv・専用unitで実行します。
1つの管理cloneから、各アプリに必要なファイルを所定の配置先へ配備し、配備SHAをアプリごとに記録します。
実際のenv、認証情報、秘密鍵、ログ、DBデータ、venv本体はサーバー側で管理します。

## 通知の業務上の用途

運用上の位置付けは次のとおりです。「A/B」の呼び方と、既存APIのclass値を区別します。

| 業務上の区分 | 用途 | /out_boundのclass |
|---|---|---|
| A: APNsプッシュ | タクシー会社側の配車注文引受処理に関する通知を、加盟店側のOA端末へ送る | A |
| B: 空電プッシュ | NTTドコモビジネスXが提供するSMSサービスを使い、指定携帯電話へキャリアごとのメッセージ仕様に合わせて本文を送る | K |
| 旧Firebase/FCM | 現在は使用していない認識。実利用の最終確認は未了で、互換コードを残している | F |

Aの加盟店向け送信では `MerchantBaseData` の `apple_notif_token_array` と
`sound_setting` を参照し、`APNS_OA_*` の資格情報を使います。
配車受付・引受完了・キャンセル等の状態を通知します。
通常のAPP端末向け分岐も既存互換コードとして残っていますが、今回の加盟店テストはOA向けです。

Bの既存実装は、同じ本文を `DocomoMessage` / `SoftbankMessage` / `RakutenMessage` /
`AuMessage` / `OptionMessage` に設定して送信します。テストツールもこの形式を使います。
キャリア仕様の独自推測による本文の変換・分割は行いません。

## A/Bの通知テストツール

ダッシュボードの「通知テスト」から、コマンドを使わずにA/Bのテストを実施できます。
[scripts/test_notifications.py](scripts/test_notifications.py) は同じ送信処理を使う独立したCLIです。

- A: `loginid`の完全一致で加盟店を1件に特定し、そのレコードのプッシュトークンへ送信。
- B: 指定電話番号1件へ、指定した本文をSMS送信。
- 通常はプレビュー。`--send`を付けた実行だけが実送信する。
- 業務アプリ・Dashboardを起動せず、`WEBLINK_ENABLE_DELIVERY`、DB、cron、unitを変更しない。
- FCMのテスト機能は提供しない。

APNsのプレビューは加盟店検索のためDBへ接続します。実DBを使う際はその接続経路が必要です。
使い方・配備先・送信結果の意味は [NOTIFICATION_TEST_TOOL.md](docs/NOTIFICATION_TEST_TOOL.md) を参照してください。

## 実行環境

- AlmaLinux 10.2、Python 3.12.15
- 業務日時・画面表示・運用メタデータは日本時間（Asia/Tokyo / JST）。既存DBの日時は保存基準を確認し、未確認の時差変換を行わない
- Tornado 6.6、PyMongo 4.19.0、Requests 2.34.2
- 依存の正本は、weblink11で試験した `requirements.lock`
- アプリは `weblink` ユーザー、`127.0.0.1:59100` で実行
- 検証用nginxは `127.0.0.1:8080` のみで受信

```bash
/opt/weblink/venv/bin/python -m pip install -r requirements.lock
/opt/weblink/venv/bin/python -m pip check
/opt/weblink/venv/bin/python -B -m unittest discover -s tests -v
```

## 認証情報と設定

`.env.example` を設定名の一覧として使用してください。これはsystemdの
`EnvironmentFile` 形式で、アプリが `.env` ファイルを直接読む方式ではありません。

実際の値は `/etc/weblink/weblink.env`、APNs秘密鍵は
`/etc/weblink/credentials/apns-auth-key.p8` に配置します。
いずれも `root:weblink`、0640、親ディレクトリは0750です。
設定ファイルと秘密鍵はGit管理しません。ログにも認証情報・宛先・通知本文を出力しません。

`WEBLINK_ENABLE_DELIVERY=0` が初期値です。この状態では認証済みPOSTも
HTTP 503 / `delivery_disabled` となり、DB参照やプロバイダー呼び出しに進みません。
`GET /out_bound` は従来の文字列を返すだけで送信しません。
実送信試験の宛先・環境を決定するまで、この設定を変更しないでください。

MongoDBのTLSは既存構成に合わせて既定値0です。TLSを使用する場合は
`MONGODB_TLS=1` と接続先の証明書・名前解決を別途確認します。

## 旧コードからの変更

- 受信認証、MongoDB、SMS、APNs、旧FCMの設定を環境変数へ分離。
- MongoClientをモジュール読込み時に作らず、fork後の各ワーカーで作成。
- IPv4へのグローバルな名前解決の書換えと、TLS検証の無効化を撤去。
- PyMongoの `count()` / `insert()` を `count_documents()` / `insert_one()` へ変更。
- 未使用のBeautifulSoup・pykfなどのimportと依存を除去。
- モバイルAPNs送信メソッドの `self` とトークン整形呼出しを修正。
- 古い `gobiko.apns` / `hyper` を、HTTPX HTTP/2とES256署名のAPNs処理へ置換。
- サイレント通知にはbackground / priority 5のAPNsヘッダーを指定。
- sandboxへの再試行は明示的なトークン・環境拒否時だけに限定。タイムアウト時は再送しない。
- 不正JSON・型・ObjectIdを検証し、受信本文の上限を1MiBに制限。

正常な入力と従来の業務エラーでは、既存のJSON項目と応答コードを維持しています。
不正JSON・型はHTTP 400、送信無効時はHTTP 503となります。
通知プロバイダーが実際に受理したことを保証するAPIへ変更したわけではありません。
従来の非同期送信と応答タイミングは維持しています。

## GitHubと配備

共通リポジトリは [nts-hida/mcs_weblink](https://github.com/nts-hida/mcs_weblink) です。
通知アプリ・運用ダッシュボードと付属ファイルをまとめて管理します。
元サーバーごとの原本、実際の設定ファイル、
APNs鍵、サーバー構成書は含めません。

サーバー側はWebルート外の `/opt/weblink/source` に、読み取り専用Deploy Keyで
cloneする方式を使用します。GitHub Actionsは構文・依存・オフライン試験を実行し、
サーバーへのSSHや通知送信は行いません。

配備はレビュー済みの40桁commit SHAと対象アプリを指定します。
通知アプリの配備は次の順序で行います。

1. GitHub上の対象commitとCI成功を確認し、サーバー側cloneで取得する。
2. 停止状態のアプリに対し、対象commitを一時ディレクトリへ展開して試験する。
3. `requirements.lock` でvenvを再現する。
4. `main.py`・`runtime_config.py`・`apns_client.py`・`static/` とlockを配備する。
5. `/etc/weblink/` とログは配備対象にせず、`.git` をWebルートへ置かない。
6. 配備SHAを記録し、送信無効のままローカル確認を行う。
7. 本番切替と実送信試験は、承認済みの環境・宛先・接続元が決まってから実施する。

2026-12-09にGitHub経由で通知アプリ・Dashboard・通知テストツールを配備しました。
通知送信を無効にして通知アプリとDashboardを起動しています。
配備SHA・確認結果・接続方式は [DEPLOYMENT_STATUS.md](docs/DEPLOYMENT_STATUS.md) を参照してください。

nginxの本番用候補と未有効化での準備方法は [NGINX_PRODUCTION.md](docs/NGINX_PRODUCTION.md)
を参照してください。旧2台の設定を基に用意し、検証用listenerとは別に管理します。

旧2台のcronと無効状態での保管は [CRON_MIGRATION.md](docs/CRON_MIGRATION.md) を参照してください。
通知アプリの起動はsystemdに統一し、旧rootの@reboot cronとの二重起動を避けます。

## 運用ダッシュボード

業務アプリとは別のユーザー・venv・プロセスで動くダッシュボードを追加しています。
概要、固定4サービスとプロセス、Journal、cron/Timer、許可DBの完全一致検索を提供します。
「通知テスト」では、宛先確認後に加盟店OA端末へのAPNs・電話番号指定のSMSを個別送信できます。
業務アプリの操作・送信許可変更・DB公開・peerは無効です。業務 `main.py` はimportしません。

導入・権限・未設定項目・切戻しは [OPS_DASHBOARD.md](docs/OPS_DASHBOARD.md) を参照してください。
ダッシュボード追加からはGitHub経由で配備し、ローカルコピーで導入しません。

```bash
python3.12 -m venv .venv-dashboard
.venv-dashboard/bin/python -m pip install -r dashboard/requirements.lock
.venv-dashboard/bin/python -B -m unittest discover -s tests -p 'test_dashboard_*.py' -v
```

## 本番稼働前に残る確認

- APNsは署名・TLS・HTTP/2・モック試験まで。実端末への着信は未確認。
- SMSはTLS到達とモックの要求・応答まで。実宛先への送信は未確認。
- FCMは現在未使用の認識で互換コードを保持。実利用を最終確認し、再利用する場合にHTTP v1対応要否を確認する。
- MongoDBは認証付きpingとバージョン取得まで。業務データの参照・書込み試験は未実施。
- WebFront側からの到達・本番受信元・切替URL・LBの構成と切戻し手順を確定する。

元コードの比較結果は [SOURCE_COMPARISON.md](docs/SOURCE_COMPARISON.md) を参照してください。
