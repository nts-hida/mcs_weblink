# 加盟店APNs・SMSの通知テスト

このCLIは、A（加盟店OA端末への配車関連APNs）とB（空電プッシュSMS）の宛先を指定して
テストするためのものです。FCMは対象外です。ツールを作成した段階で実通知は送信していません。

## ダッシュボードから実行する

通常はダッシュボードの左メニュー「通知テスト」を使ってください。コマンド操作は不要です。
Aは加盟店loginid、Bは電話番号と本文を入力し、「宛先を確認」→確認チェック→「テスト送信する」
の順に操作します。業務の通知許可設定は無効のまま、確定した手動テストだけを送信します。
プレビュー・送信結果の読み方と制限は [OPS_DASHBOARD.md](OPS_DASHBOARD.md) を参照してください。
以下はCLIを利用する運用担当者向けの手順です。

## 実行環境と設定

依存は既存の業務アプリ用 `requirements.lock` を使います。アプリをimport・起動せずに動作します。
CLI本体は `notification_test_tool.py`、入口は `scripts/test_notifications.py` です。
実値を持つenvとAPNs鍵はGitへ入れません。

```bash
python scripts/test_notifications.py --help
python scripts/test_notifications.py apns --help
python scripts/test_notifications.py sms --help
```

`--env-file` に既存の `/etc/weblink/weblink.env`、またはテスト専用の秘密設定ファイルを指定します。
指定ファイルの値はプロセス環境より優先されますが、os.environや元ファイルには書き戻しません。
設定ファイルは通常ファイル、rootまたは実行ユーザー所有、0600/0640等の制限された権限にします。
symlink、他者からの読取り/書込み、重複キー、未対応の複数行形式は拒否します。
単一行の `NAME=value` と引用符に対応し、shellとしてsource・実行しません。

AはMONGODB_*とAPNS_OA_*、BはKARADEN_API_URL / KARADEN_PUSH_ACCESS_KEY /
KARADEN_SECURITY_CODEを使います。BはMongoDBを必要としません。
APNS_APP_*、受信APIのid/password、FCM設定は、このツールでは使用しません。

## A: 加盟店のloginidからAPNs

リポジトリ内から、まずプレビューします。プレースホルダーは対象のloginidに置き換えます。

```bash
python scripts/test_notifications.py --env-file /path/to/private/weblink.env \
  apns --loginid MERCHANT_LOGIN_ID --environment production
```

`--loginid` を省略すると、端末で非表示の対話入力を行います。
プレビューでもDBへの読取り接続が必要で、ローカルから実DBを調べる場合はVPN等の経路が必要です。
APNsへの通信や署名鍵の読込みはプレビューでは行いません。

実送信する場合だけ、同じ条件へ `--send` を付けます。

```bash
python scripts/test_notifications.py --env-file /path/to/private/weblink.env \
  apns --loginid MERCHANT_LOGIN_ID --environment production --send
```

処理は次のとおりです。

1. `MerchantBaseData.loginid` を文字列の完全一致でfindする。最大2件を取得し、0件・重複は中止する。
2. `apple_notif_token_array` と `sound_setting` だけを取得する。DBの書込みや索引作成は行わない。
3. tokenの空白・山括弧等を整形し、空欄を除外、重複をまとめる。不正な型・tokenは送信前に中止する。
4. OA用のAPNs資格情報で、各tokenへ1回ずつ送信する。

既存コードのテスト用状態 `101010101010` と本文「HTTP/2によるプッシュ送信テスト」を既定で使います。
`action_loc_key=msg`、badge=1、加盟店の通知音設定、`loc_args=[テスト状態, 空の注文ID]` というOA形式です。
実注文を指定した業務処理の再現ではなく、加盟店端末への通知試験です。OrderDataを変更・参照しません。

独自のテスト本文は `--text-file` または `--text-stdin` で指定できます。
APNsの4096byte上限を、実際のJSON形式に合わせて送信前に確認します。
加盟店の重複除外後の宛先数は既定100件まで。必要な場合だけ `--max-targets` で最大1000まで変更できます。
上限を超えた場合は一部だけ送らず、送信前に中止します。

sandbox端末には `--environment sandbox` を明示します。productionからsandboxへの自動fallbackや、
エラー時の自動再送は行いません。

## B: 電話番号・本文からSMS

電話番号や本文をshell履歴へ残さない通常の使い方は、対話入力です。
電話番号とSMS本文を非表示で入力し、プレビュー結果を確認できます。

```bash
python scripts/test_notifications.py --env-file /path/to/private/weblink.env sms
```

実送信する場合だけ `sms --send` として実行します。

ファイルを使う場合は、UTF-8の本文ファイルを権限制限した場所に作ります。
末尾の改行も指定本文の一部として保持します。

```bash
python scripts/test_notifications.py --env-file /path/to/private/weblink.env \
  sms --phone PHONE_NUMBER --text-file /path/to/private/sms-text.txt
```

同じコマンドへ `--send` を付けると送信します。電話番号を引数に渡す場合、その値はshell履歴や
プロセス引数に残り得るため、実宛先には省略時の対話入力も利用できます。
標準入力を本文にする場合は `--text-stdin` と、明示的な `--phone` を使います。

国内の0始まり10〜11桁、または+81から国内形式へ正規化できる番号を受け付けます。
これは番号形式の確認であり、キャリア・携帯契約・SMS着信可否を判定する機能ではありません。
1回の実行で電話番号1件へ1回だけ送信します。

既存の空電APIと同じToken/To/SecurityCodeと5つのキャリア別本文欄を送ります。
独自の文字変換や分割送信は行いません。ツール入力は4096文字/16KiBまでですが、これは
リソース上限であり、契約やキャリアがその長さを受理する保証ではありません。
HTTPSの証明書を検証し、redirect・環境由来proxy・自動再送は使用しません。

## 送信許可と結果

**`--send` は今回のCLI実行に対する実送信指定です。業務の送信許可設定を変更する操作ではありません。**
業務の `WEBLINK_ENABLE_DELIVERY=0` やアプリ停止状態のままでも、`--send` を指定したツール自身は
プロバイダーへ直接送信します。`/out_bound` やDashboardの送信APIを呼ぶ方式ではありません。
常駐アプリの起動、unit/cron/firewallの変更、設定ファイルの書換えは行いません。

結果はJSTの処理日時付きJSONで出力し、本文・生token・DB URI・鍵・認証情報を出力しません。
電話番号とloginidは一部だけを表示します。

| outcome | 意味 |
|---|---|
| preview | 送信していない。Aは加盟店の照合・token確認まで、Bは入力確認まで |
| accepted（A） | 全対象についてAPNsのHTTP 200を受信。実端末の表示・着信確認とは別 |
| incomplete（A） | 拒否または不明な対象あり。対象indexごとの結果を返す |
| accepted（B） | 空電status=100、リクエスト受付成功。実端末の着信とは別 |
| rejected（B） | 空電status=201〜999、リクエスト受付失敗。201は認証エラー |
| unknown / http_error（B） | 通信・応答の異常。送信済みか確定できない場合を含む |

終了コード0はプレビュー・APNs受理・空電status=100の受付成功、1は入力/設定/検索のエラー、
2は送信結果の不完全・不明、130は中断です。SMSの終了コード0だけで業務上の成功を判定しません。
SMSのstatusは、提供された空電プッシュAPI仕様書v3.1.5のP7〜8と照合しています。
HTTP 200と空電statusを区別し、受付成功は100、201〜999は受付失敗です。
201はToken・SecurityCode・送信元IP等の認証エラーで、messageIdは受付成功時だけ返る仕様です。
着信は承認されたテスト端末・電話で別に確認します。

timeoutや中断は受付後の可能性があります。ツールは再送しません。
複数APNsの途中失敗後に全体を実行し直すと、受理済みの宛先にも再送される点に注意してください。

## サーバーへの配置

2026-12-09にGitHubのcommit `7af0f5aeafdd6619f79e02973ef9f3c5959bcf11` から
WebLink11の `/opt/weblink/notification-tools` へ配置しました。
実通知や実DBでの照合は未実施です。
今後もサーバーではGitHubのレビュー済みcommitから、ツールをWebルート外へ配置します。
管理cloneのrootから実施する配置例です。サービスは起動しません。

```bash
install -d -o root -g weblink -m 0750 /opt/weblink/notification-tools/scripts
install -o root -g weblink -m 0640 notification_test_tool.py apns_client.py /opt/weblink/notification-tools/
install -o root -g weblink -m 0640 scripts/test_notifications.py /opt/weblink/notification-tools/scripts/
```

実行は業務venvを使い、秘密env・鍵を読める専用ユーザーで行います。
例えばsu後の管理シェルから、まず次のプレビューを実施します。

```bash
runuser -u weblink -- /opt/weblink/venv/bin/python -B \
  /opt/weblink/notification-tools/scripts/test_notifications.py \
  --env-file /etc/weblink/weblink.env apns --loginid MERCHANT_LOGIN_ID
```

本番運用サービスの起動・送信許可と、管理者が設置した定期処理には手を加えません。

## オフライン試験

```bash
python -B -m unittest discover -s tests -p 'test_notification_tool.py' -v
```

DBと外部サービスはモックです。実環境の資格情報・加盟店データ・電話番号を使用しません。
