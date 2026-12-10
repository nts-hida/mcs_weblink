# WebLink11 GitHub配備・起動記録

初回実施日: 2026-12-09 JST

現在の稼働状態は末尾「2026-12-10」を参照してください。以下の12月9日の記録は当時の状態です。

## 取得元と配備コード

- リポジトリ: [nts-hida/mcs_weblink](https://github.com/nts-hida/mcs_weblink)
- 通知アプリの配備SHA: `7af0f5aeafdd6619f79e02973ef9f3c5959bcf11`
- Dashboardの配備SHA: `4abc05e424e30543b9f326bbef2bb0008ff2f7fb`
- Dashboard更新CI: [GitHub Actions / success](https://github.com/nts-hida/mcs_weblink/actions/runs/48316306713)
- [GitHub Actions](https://github.com/nts-hida/mcs_weblink/actions/runs/48312447944): success
- ローカル・サーバー側cloneのGit設定: `yumoto-aivision` / `y.yumoto@ai-vt.co.jp`
- 取得方法: サーバー専用の読み取り専用Deploy Key、GitHubホスト鍵の検証あり
- 管理clone: `/opt/weblink/source`。実行対象SHAをdetach checkoutし、作業ツリーはclean

ソースをGitHubへpushした後、サーバー自身がGitHubからcloneして配備しました。
秘密env・APNs鍵・管理パスワードはリポジトリに含めていません。
この記録を追加した文書commitと、実行コードの配備SHAは区別します。

## 稼働状態

| 対象 | 状態・配置 |
|---|---|
| 通知アプリ | `weblink.service` active、127.0.0.1:59100、6ワーカーと親1プロセス |
| 通知送信 | `WEBLINK_ENABLE_DELIVERY=0` を維持。認証済みPOSTも503で拒否 |
| Dashboard | `weblink-ops-dashboard.service` active、127.0.0.1:64800、監視・個別通知テスト |
| nginx | active、127.0.0.1:8080、`/ops/` 以下はBasic認証必須 |
| ブラウザーの入口 | SSH転送先の `http://127.0.0.1:18080/ops/` |
| DB閲覧 | 専用read資格情報・公開範囲・日時型の確認待ちで無効 |
| 通知テストツール | `/opt/weblink/notification-tools` に配置。実送信未実施 |
| 自動起動 | 通知アプリとDashboardはdisabledを維持。今回はstartのみ |

通知アプリ用unitに、リポジトリの `TZ=Asia/Tokyo` を含む版を適用しました。
OSはAlmaLinux 10.2、OS・アプリの日時は日本時間を維持しています。

正式な管理URL・TLS終端が未確定のため、SSH転送で閲覧します。
グローバルIPのHTTP/HTTPS公開や本番用nginx候補の有効化は行っていません。
Basic認証のパスワードは、権限を制限した管理用ファイルから確認してください。
GitHubへパスワードや認証付きURLを保存しません。

## 検証結果

- WebLink11のPython 3.12.15・既存lock依存で全105件のオフライン試験とpip checkに成功。
- Dashboard専用ユーザー・venv・helper・sudoers・unit・nginxを導入し、構文・権限を検証。
- 未認証のHTML・API・assets・healthを401で拒否し、偽装ユーザーヘッダーも拒否。
- 実機のsystemd sandbox内から概要・サービス・ログ・定期処理を取得できることを確認。
- DashboardのMainPIDとsystemctlの値を照合。通知アプリ・Dashboard・nginx・crondはactive。
- CSRF不備・不正Origin・アプリ操作を拒否。DB設定なしでも監視機能は動作。
- 認証済みの業務POSTが `503 delivery_disabled` となることを確認。
- 業務env、管理者・ユーザーのcronは、配備前後で内容・所有者・権限が一致。
- コード配備SHAとファイルハッシュをサーバー側manifestに記録。

実通知、業務DBの照会・書込み、本番経路の切替は実施していません。

## 保全と残る確認

通知アプリ配備前のコードとunit、Dashboard導入前の設定はサーバーのroot専用領域に保全しました。
Dashboardの復元manifestも保存しています。実機での切戻し操作は未実施です。

専用readアカウントによるDB参照、日時の保存基準・索引、正式TLS管理URL・管理元制限、
再起動後の自動起動方針、本番切替は今後の運用作業として残っています。

## 通知テスト画面への更新

ユーザーの依頼により、注文・関連履歴の画面・専用APIと、DashboardからのOrderData/OrderActionData参照を削除しました。
左メニューに「通知テスト」を追加し、加盟店loginid指定のAPNs・電話番号/本文指定のSMSを
宛先確認後に個別送信できるようにしています。FCMの表示・テストは提供しません。

確認は2分間・1回有効で、APNsの確認後にトークン・通知音が変われば再確認を要求します。
送信は上限付きの独立ジョブで処理し、同時実送信は1件まで。タイムアウト時に自動再送しません。
業務の送信許可フラグは0を維持したまま、個別通知テストのスイッチだけを明示的に有効化しました。

Dashboardだけを更新・再起動し、業務アプリのPID・状態・envおよび管理者の定期処理が
維持されたことを確認しました。全105件の実機オフライン試験、Desktop/390pxの模擬送信フロー、
実機のSMSプレビュー（未送信）を確認しています。実機ブラウザー検証で送信要求は0件です。

業務env・鍵をDashboard自身が直接読むこと、およびsudo経由の任意Python実行は拒否されます。
個別テストだけ、固定スクリプトをweblinkとして実行します。詳細は [OPS_DASHBOARD.md](OPS_DASHBOARD.md) を参照してください。

2026-12-09追記: Dashboardの10件制限を撤廃し、登録トークンの空欄・重複を除いた
送信先数を確認してから送る方式にしました。宛先は「端末数」ではなく「送信先トークン数」と
表示します。処理上限は既存ツールと同じ1,000件で、APNsは最大4並列・再送なしです。
送信先件数に応じた実行時間と結果容量を確保し、ブラウザーは3分で結果待ちを打ち切りません。

## 2026-12-10: 通常API経由への修正と起動設定

外部APIへ直接送るテスト経路を削除しました。ダッシュボード・CLIから実際のnginxの
POST /out_boundへ通常の認証情報で送信し、受信認証・入力検証・OA/空電送信処理を通します。
OAは既存のTO_OA_MESSAGEにmode=2/merchant_loginidの入力を追加し、既存のOA送信関数を使用します。
OA送信は非同期のため、画面はAPI受付と着信を区別します。詳細はOUT_BOUND_API.mdを参照してください。

通知送信を有効化する明示指示に基づきWEBLINK_ENABLE_DELIVERY=1を設定しました。
再起動時はrootのアプリ用@rebootブロックからweblink.serviceとDashboard unitをstartします。
管理者の定期処理は保持し、Pythonをrootで直接起動する旧cronは有効化しません。
実際のOS再起動や本番公開nginxの有効化・WebFront切替はこの作業に含めません。


配備済みのアプリ・Dashboardはいずれも `ee135929d28c85fb756c3cd3dcadb6736a87ae92` です。
[GitHub Actions](https://github.com/nts-hida/mcs_weblink/actions/runs/48442698289) は成功し、
WebLink11のPython 3.12.15・lock依存で全116件の試験とpip checkに成功しています。

rootのcrontabには次のアプリ専用ブロックを登録しました。

```cron
# BEGIN WEBLINK11 APPLICATION STARTUP
@reboot /usr/bin/systemctl start weblink.service
@reboot /usr/bin/systemctl start weblink-ops-dashboard.service
# END WEBLINK11 APPLICATION STARTUP
```

自動起動はcronが担当するため、上記2つのsystemd unitのUnitFileStateはdisabledのままです。
両サービスはactiveで、nginx・crondはactive/enabledです。同じstartコマンドを実行しても
MainPIDが変わらず、二重起動しないことを確認しました。OS再起動試験は行っていません。

業務envは送信許可フラグ以外の値が維持され、既存の管理者・ユーザーcronと
/etc/cron.*、/etc/crontab、/etc/anacrontabは配備前後のハッシュが一致しました。
秘密env・APNs鍵のDashboardユーザーによる直接読取りと、任意Pythonのsudo実行は引き続き拒否されます。

本番実機では、固定ブリッジから通常認証付きでnginxの/out_boundへPOSTし、
空本文の入力エラー1002を確認しました。不正classの1000も確認しています。
いずれも外部通知を行わない検証です。ブラウザーでは通知送信有効の状態、更新SHA、
SMSの宛先確認までを確認し、送信要求は0件・JavaScriptエラーは0件でした。
APNs/SMSの実送信は利用者が画面から行います。OAは非同期で、API受付と端末着信は別の確認です。
