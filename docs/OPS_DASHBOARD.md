# WebLink Operations Dashboard

実装日: 2026-12-08 JST。2026-12-09にAPNs・SMSの個別通知テストを追加しました。

通知アプリとこのDashboardは、WebLink11のアプリケーション群として同じリポジトリで管理します。
管理cloneは共通の `/opt/weblink/source` を使用し、各アプリをそれぞれのユーザー・venv・unit・
コード配置先へ配備します。リポジトリ全体の構成は [README](../README.md) を参照してください。

## 実装範囲と現在の導入状態

2026-12-09にGitHub経由でWebLink11へ配備し、監視機能を起動しました。その後、ユーザーの依頼で個別通知テストを追加しています。
nginxはloopbackで待ち受け、SSH転送とBasic認証を経由してアクセスします。
実行コードのSHAと受入結果は [DEPLOYMENT_STATUS.md](DEPLOYMENT_STATUS.md) を参照してください。
本書の導入コマンドは、今後の作業手順として記載しています。

業務アプリの起動・停止・再起動、業務の送信許可変更、DB書込み、cron編集、
任意URLへの疎通、peer接続は実装していません。操作用の設定をtrueにしても利用できません。

| 画面 | 表示内容 |
|---|---|
| 概要 | ノード、ホスト、取得・最終成功日時、配備SHA、送信許可の真偽値／不明、負荷・メモリ・ディスク・稼働時間・chrony、待受と固定GETの応答 |
| サービス・プロセス | WebLink/nginx/crond/Dashboardの状態・自動起動・PID・終了情報・再起動数・unitメモリ、cgroup内のPID/親PID/プロセス名 |
| ログ | 固定4unitのJournal、最大500行、最大256KiBの読込、表示文の手動検索 |
| データベース | 専用read資格情報によるping、明示的に許可したDB・Collection・fieldへの完全一致find、初期30／最大100件 |
| 通知テスト | 加盟店loginid指定のAPNs、電話番号・本文指定のSMS。宛先確認後の明示操作で個別送信 |
| 定期処理 | root/mcsuserのcrontab、timerの前回・次回・有効状態。値・引数は表示しない |

概要・サービスだけを15秒ごとに更新し、背面では停止します。DB検索・ログ・定期処理は
手動更新です。取得失敗時は前の内容を「古い表示」と明示し、失敗を0や正常に置き換えません。

## 権限とデータの境界

Dashboard専用ユーザーは `weblink-dashboard`。業務 `weblink` や `systemd-journal` の
グループには加えません。業務コード・env・APNs鍵を直接読む権限はありません。
個別通知テストだけ、固定のPython・スクリプトをsudoで `weblink` として実行します。
宛先・本文は引数にせずJSONの標準入力で渡します。業務のmain.pyはimportしません。

コードと専用venvはroot所有のcommit別releaseに配置し、次の固定パスから参照します。

| パス | 用途 |
|---|---|
| /opt/weblink/dashboard | Dashboardコードのroot管理symlink |
| /opt/weblink/dashboard-venv | Tornado 6.6 / PyMongo 4.19.0専用venvのroot管理symlink |
| /etc/weblink-dashboard/dashboard.env | 専用資格情報・公開origin・公開範囲。root:weblink-dashboard 0640、親0750 |
| /usr/local/sbin/weblink-dashboard-admin | stdlibのみのroot helper、root:root 0755、Python -Iで実行 |
| /etc/sudoers.d/weblink-dashboard | helperの固定読取りコマンドだけを許可 |
| /var/lib/weblink-dashboard/deploy/current.json | SHAと配備ファイル・ハッシュの記録 |
| /var/lib/weblink-dashboard/config-backups/ | 導入前設定のroot専用保全、0700 |

root helperは独立したallowlistを持ち、start/stop/restartや任意パス・コマンドを一切受け付けません。
業務envからは送信許可の1値と外部連携の設定有無だけを返します。送信許可を読めない・
解釈できない場合は不明です。ファイルをshellとしてsourceしません。

サービスの `NoNewPrivileges=false` は限定sudoを使うための選択です。
ProtectSystem=strict / ProtectHome / PrivateTmpを設定し、sudoのtimestamp領域だけを
`ReadWritePaths=/run/sudo` としています。実機のsystemd sandbox内から、
概要・サービス・ログ・定期処理のhelperが利用できることを確認しました。

## 認証とブラウザーの保護

backendは127.0.0.1:64800、nginxも正式公開前は127.0.0.1:8080だけで待ち受けます。
nginxの `/ops/` 以下はHTML・API・静的ファイル・healthもBasic認証必須です。
`X-Remote-User` はnginxの `$remote_user` で上書きし、backendはヘッダーなしを拒否します。
直接backendのloopback GET healthだけは認証不要で、DBや送信処理を呼びません。

POSTは署名付き・ユーザーに紐付く30分cookie、CSRF token、設定済みの公開originとの
完全一致が必要です。CookieはHttpOnly/SameSite=Strict、HTTPS originならSecureです。
クライアント由来のX-Forwarded-Protoからoriginを組み立てません。

初期originは `http://127.0.0.1:18080`。SSH転送後もブラウザーはこのoriginでアクセスします。
別ポート・localhost名・HTTPS管理URLに変更する場合は、root管理envの
`WEBLINK_DASHBOARD_PUBLIC_ORIGIN` を正確に設定し、Dashboardだけを再起動します。
HTTP originはloopback IPのみを許可し、正式公開時はHTTPSの管理originを設定します。

CSP、no-store、frame拒否、nosniffを設定し、外部CDNは使用しません。
ログ・DB値はtextContentで描画します。検索値をアクセスログ・監査ログへ記録せず、
nginxのDashboard locationでもaccess/errorログへのリクエストURIの保存を抑制しています。
監査は認証ユーザー、時刻、許可済み機能・対象、HTTP結果だけをJournalへ記録します。

## ログと個人情報

初期ログはJournalのみです。`python_applogs/` の存在だけではファイルログを有効にしません。
検索やAPIからファイルパスを指定することもできません。

自由文から、ラベルのない氏名・住所・端末tokenを確実に検出することはできません。
このため初期版は、既知の定型メッセージだけを全文一致で許可し、それ以外の本文を非表示にします。
時刻・重要度・マスク有無は残します。秘匿された本文の検索や生ログexportは提供しません。
cronは実行予定と許可した実行ファイル名だけを表示し、引数・環境値・コメントは隠します。

DBはMongoDB側projectionに加えて返却前にも列を限定します。電話・token・氏名・住所・
本文などを持つ列は初期候補に含めず、値にも追加マスクを行います。入れ子、バイナリ、
自由文は表示しません。加盟店の参照は承認したID/コードの範囲に限定します。
加盟店表示名や追加列は、実スキーマと公開目的の確認後に別途追加します。

## 専用DBの設定

初期envはURI、DB/Collection allowlist、field/index policyがすべて空です。
空allowlistは全公開ではなく、閲覧なしです。DB.*、PersonData、任意aggregate、operator、
ネストしたquery、skip、count、exportは受け付けません。

DB管理者がDashboard専用のread資格情報を作成し、業務用やWebFrontのDashboard資格情報を
流用せず、root管理envへ直接保存してください。built-in readはDB全体への権限です。
Collection単位のDB境界が必要なら、管理者が専用custom roleを設計します。
書込み拒否の確認に本番Collectionへの試験書込みを使用しません。

表示field、検索field、ソートfield、実在し承認したindex名を、対象ごとに設定します。
次は形式の例であり、実DBへ適用済みの設定ではありません。

```dotenv
WEBLINK_DASHBOARD_ALLOWED_DATABASES="APPROVED_DB"
WEBLINK_DASHBOARD_ALLOWED_COLLECTIONS="APPROVED_DB.MerchantBaseData"
WEBLINK_DASHBOARD_COLLECTION_POLICY_JSON='{"APPROVED_DB.MerchantBaseData":{"fields":["_id","merchant_code"],"query_fields":["_id"],"sort":"_id","index":"CONFIRMED_INDEX"}}'
```

加盟店のfield・索引の実在と公開範囲を確認してから設定します。インデックスをDashboardが自動作成することは
ありません。検索可能fieldは公開したfieldの部分集合で、_idは検証済みObjectId文字列だけです。

接続・選択3秒、ソケット5秒、query maxTimeMS 3秒、応答1MiB、DBワーカー2枠、
OSワーカー4枠としています。実行待ちキューは増やさず、満杯時は503を返します。
HTTP側が時間切れになっても、実処理が終わるまで枠を開放しません。
ping結果は失敗も含め30秒cacheし、業務用資格情報の正常性とは区別します。

## GitHubからの導入

GitHub URL、レビュー済み40桁SHA、管理経路、専用DB担当を確定してから実施します。
新しい機能はローカルからscp/rsyncで導入しません。サーバー側のroot管理cloneを使用し、
読み取り専用Deploy KeyとGitHubのホスト鍵検証を用意します。

1. GitHub mainへレビュー済みコードを反映し、CIの通常試験・Dashboard専用試験の成功を確認する。
2. Webルート外cloneをfetchし、対象SHAへdetach checkoutする。作業ツリーはcleanにする。
3. SSH後suでホストと両NICのIPを実測し、構築記録と照合する。業務サービスの状態も保全する。
4. `scripts/install_weblink_dashboard.py` をrootでcheck-only、本実行の順に使用する。

```bash
/usr/bin/python3.12 -I scripts/install_weblink_dashboard.py \
  --source /opt/weblink/source \
  --ref <REVIEWED_40_CHARACTER_SHA> \
  --expected-host WebLink11 \
  --expected-address <CONFIRMED_MANAGEMENT_IP> \
  --expected-address <CONFIRMED_SERVICE_IP> \
  --check-only
```

本実行ではcheck-onlyだけを外します。インストーラーはホスト・両IP・AlmaLinux 10.2、
GitHub origin、origin/main内の対象commit、clean checkout、root所有のソースを確認します。
sudo/visudo/nginx/openssl/python3.12がなければ停止します。OS更新やfirewall変更は行いません。

既存のDashboard envとBasic認証の内容は維持し、権限だけを設定します。
初回のcookie secretとBasicパスワードは自動生成し、Basic平文はroot専用の
`/etc/weblink-dashboard/bootstrap-basic-credentials.json` にだけ保存します。画面・stdout・Gitには出しません。
運用担当がroot管理経路で確認し、必要なら独自の認証管理へ移してください。

nginx includeは既存loopback serverへ1回だけ追加します。事前保全とhash付き復元記録を残し、
nginx / unit / sudoers検証に失敗したら自分が書いた差分だけを戻します。
途中で別作業が同じ設定を変更していた場合は、上書き復元せず要確認とします。
新しいcode/venv releaseは失敗時も原因調査用に残り、同一SHAへの再導入は明示的に拒否します。
確認後に管理者が不要releaseを整理するか、新しい修正commitで導入し直します。

**インストーラーはDashboardを起動・有効化せず、nginxもreloadしません。**
unit、sudoers、nginx、限定sudoによる読み取り、業務ファイルの読取り拒否、code/helper/envの
書換え拒否を検査し、業務アプリの状態が前後で変わっていないことを確認します。

## 配備後の起動と受入確認

検証・権限確認後、Dashboard unitだけを起動し、loopback healthを確認します。
nginx -t成功後にnginxをreloadし、SSH転送でBasic認証を検証します。業務アプリは操作しません。
自動起動の有効化や管理URLの公開は、それぞれの運用判断で別に行います。

実機では次を確認し、実施時刻・SHA・対象・合否を記録してください。

- `/ops` のredirect後、HTML/API/assets/healthは未認証401。偽装X-Remote-Userでは通過しない。
- 64800と初期nginxがloopbackだけで待受。管理ブラウザーのoriginとenv設定が一致する。
- Dashboardのsystemd sandbox内でもsudo helperが成功し、業務env/鍵/コードは直接読めない。
- POSTのcookie/token/Originが欠ける・異なる場合に拒否。操作API・helper操作は常に拒否。
- systemctlと画面のPID・cgroup・状態が一致し、取得失敗と停止・ログなしを区別できる。
- 未設定DBでも他機能が動き、DB設定後は専用read資格情報のpingと承認済み少数データだけを確認。
- 導入前後で業務サービス、自動起動、送信許可、業務env・unit・cronの内容が変わらない。
- Dashboard切戻しで業務経路が変わらない。実通知・課金APIは呼ばない。

## 切戻し

Dashboardだけを停止・自動起動無効化し、nginxから追加includeだけを取り除きます。
nginx -tが通った場合だけreloadします。必要なら同時にDashboard用sudoersを無効化し、
daemon-reloadします。業務unit・env・鍵・DB・cronをバックアップから戻してはいけません。

導入前バックアップのmanifestには各設定の導入前・導入後fingerprintと保全ファイル番号が
あります。現行ファイルが導入後fingerprintと一致することを確認してから対象だけを戻し、
別作業が変更した設定全体を古いコピーで上書きしないでください。code、env、保全物、
readアカウントは原因調査が終わるまで保護して保持し、DB資格情報の無効化はDB管理者が行います。

## 検証と未実施項目

ローカルのPython 3.12.9、Tornado 6.6、PyMongo 4.19.0、dnspython 2.9.2で56件の
Dashboard試験に成功しています。ブラウザーのデスクトップ・390px幅で、合成データの
画面表示・タブ・詳細・未設定DB・取得失敗表示を確認しています。実DBや稼働ログは使用していません。

2026-12-09に実機のGitHub配備、全105件のオフライン試験、systemd/sudoers/nginx構文、
Basic認証、helperの権限境界、CSRF・操作拒否、PIDと実プロセスの一致を確認しました。
通知送信は無効で、業務envと管理者・ユーザーの定期処理は維持しています。

専用readアカウント・業務データ・索引、正式TLS管理URL、実機切戻しは未実施です。
DB閲覧は未設定のままです。初期のSSH転送版として利用できる状態であり、
ガイドに記載された正式公開を含む全完了条件はまだ満たしていません。

## 日時は日本時間

業務の処理日時、Dashboardの取得・監査・Journal・Timerの日時、ブラウザー表示はJSTを使います。
Dashboard APIは明示的な `+09:00` 付きで返し、専用unitにも `TZ=Asia/Tokyo` を指定しています。

既存DBの保存済み日時を、未確認のまま一律9時間加算しません。
旧コードのnaiveな `datetime.now()` をPyMongoに渡したレコードでは、BSONのUTC表現に
日本時間の壁時計値が入っている可能性があります。通常のUTC時点として変換すると9時間ずれます。
専用readアカウントで保存基準を確認した後、次をroot管理envで設定してください。

- `WEBLINK_DASHBOARD_DB_DATE_MODE=unconfirmed`: 初期値。DBのdatetimeは「日時基準未確認」として隠します。
- `jst_wall_clock`: 既存の数値が日本時間の壁時計値なら、時分秒を変えず `+09:00` を明示。
- `utc_instant`: 実際のUTC時点として保存されている場合だけ、日本時間へ変換して `+09:00` を明示。

いずれもDBは読取りのみで、保存済みデータを変更しません。

## ダッシュボードの通知テスト

左メニューの「通知テスト」を使います。注文・関連履歴画面およびその専用APIは削除しました。
DBの一般参照でもOrderData・OrderActionDataは許可しません。業務通知アプリの注文参照処理は変更していません。

1. A: iOSプッシュでは、加盟店のloginid・本番/開発端末・本文を指定します（登録トークン全件・空欄と重複を除外）。
2. B: 空電プッシュSMSでは、電話番号と本文を指定します。
3. 「宛先を確認」で未送信のプレビューを取得します。APNsだけDBを読取り、SMSは入力検証だけです。
4. 宛先と本文を確認してチェックを付け、「テスト送信する」で送信します。

確認内容は認証ユーザーに紐付け、2分間・1回だけ有効です。送信前にAPNsトークン・通知音の
再照合を行い、変更があれば再確認を要求します。同時実送信は1件までで、自動再送しません。
プレビュー・送信は独立した上限付きジョブで処理し、OS監視を止めません。
結果は15分間メモリで保持し、送信中の再読込みではジョブIDだけから結果取得を再開します。
Dashboard再起動等で結果が失われた場合は不明として扱い、再送しません。

業務 `WEBLINK_ENABLE_DELIVERY=0` は維持します。手動テストは業務アプリの許可設定から独立して
直接APNs/空電APIへ送るため、確定操作では実際に通知が送信されます。
APNs受理・空電API応答と、実端末への着信は区別して表示します。

機能は `WEBLINK_DASHBOARD_NOTIFICATION_TESTS_ENABLED=true` の明示設定時だけ利用できます。
専用DB閲覧アカウントが未設定でも、固定senderが業務の資格情報を使って加盟店を完全一致照合します。
Dashboardプロセス自体には業務env・鍵の読取り権限を与えません。
本文・電話番号・loginid・tokenをURLや監査ログへ保存せず、送信内容の原文を履歴に保存しません。

2026-12-09追記: Dashboardの10件制限を撤廃し、登録トークンの空欄・重複を除いた
送信先数を確認してから送る方式にしました。宛先は「端末数」ではなく「送信先トークン数」と
表示します。処理上限は既存ツールと同じ1,000件で、APNsは最大4並列・再送なしです。
送信先件数に応じた実行時間と結果容量を確保し、ブラウザーは3分で結果待ちを打ち切りません。
