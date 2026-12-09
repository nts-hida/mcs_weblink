# WebLink11 GitHub配備・起動記録

実施日: 2026-12-09 JST

## 取得元と配備コード

- リポジトリ: [nts-hida/mcs_weblink](https://github.com/nts-hida/mcs_weblink)
- 実行コードの配備SHA: `7af0f5aeafdd6619f79e02973ef9f3c5959bcf11`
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
| Dashboard | `weblink-ops-dashboard.service` active、127.0.0.1:64800、閲覧専用 |
| nginx | active、127.0.0.1:8080、`/ops/` 以下はBasic認証必須 |
| ブラウザーの入口 | SSH転送先の `http://127.0.0.1:18080/ops/` |
| DB閲覧・注文検索 | 専用read資格情報・公開範囲・日時型の確認待ちで無効 |
| 通知テストツール | `/opt/weblink/notification-tools` に配置。実送信未実施 |
| 自動起動 | 通知アプリとDashboardはdisabledを維持。今回はstartのみ |

通知アプリ用unitに、リポジトリの `TZ=Asia/Tokyo` を含む版を適用しました。
OSはAlmaLinux 10.2、OS・アプリの日時は日本時間を維持しています。

正式な管理URL・TLS終端が未確定のため、SSH転送で閲覧します。
グローバルIPのHTTP/HTTPS公開や本番用nginx候補の有効化は行っていません。
Basic認証のパスワードは、権限を制限した管理用ファイルから確認してください。
GitHubへパスワードや認証付きURLを保存しません。

## 検証結果

- WebLink11のPython 3.12.15・既存lock依存で全94件のオフライン試験とpip checkに成功。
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
