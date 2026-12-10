# /out_bound経由の通知テスト

通常はダッシュボードの左メニュー「通知テスト」を使います。
実送信の経路は `Dashboard → nginx → POST /out_bound → 通常のOA/空電送信処理` です。
外部APIへの直接送信テストは削除しました。CLIも同じ `/out_bound` を呼びます。
APIの入力形式と応答の意味は [OUT_BOUND_API.md](OUT_BOUND_API.md) を参照してください。

## 操作

1. iOSプッシュでは加盟店loginidと本文、SMSでは電話番号と本文を指定します。
2. 「①宛先を確認」は送信しません。APNsは加盟店を照合してトークン数を表示し、SMSは番号形式を確認します。
3. 確認チェックを付け、「②テスト送信する」で実際の `/out_bound` へ認証付きPOSTを行います。
4. HTTPステータスと `/out_bound` のAPI応答を確認し、端末で着信を確認します。

確認は認証ユーザーごとに2分間・1回限り。入力変更で確認をやり直します。
送信の自動再試行は行いません。通信断後はAPIが受付済みの可能性があり、安易に再送しません。
APNsは登録トークン全件（空欄・重複除外、上限1,000件）が対象です。

## 結果

| outcome | 意味 |
|---|---|
| preview | 未送信。宛先・入力内容の確認まで |
| submitted（APNs） | `/out_bound` がOA通知を受付。APNs送信は非同期で、個別の受理結果はAPI応答に含まれない |
| accepted（SMS） | `/out_bound` 経由で取得した空電statusが100。空電は受付済み、着信確認は別 |
| rejected | `/out_bound` の認証・入力・送信許可で拒否、または空電APIが受付失敗を返した |
| unknown | 通信等で結果を確定できない。自動再送しない |

`request_path` は `/out_bound`、`out_bound_response` は実際のAPI応答です。
空電201は認証エラー（Token/SecurityCode/送信元IP等）で、HTTP 200とは別の判定です。
業務の送信許可が0ならDashboardも503となります。今回のユーザー指示で送信許可を1に変更します。

## CLI

サーバーでsu後、配置済みの専用環境から使えます。`--help` は説明表示だけです。

```bash
runuser -u weblink -- /opt/weblink/venv/bin/python -B /opt/weblink/notification-tools/scripts/test_notifications.py --help
runuser -u weblink -- /opt/weblink/venv/bin/python -B /opt/weblink/notification-tools/scripts/test_notifications.py --env-file /etc/weblink/weblink.env apns --loginid MERCHANT_LOGIN_ID
runuser -u weblink -- /opt/weblink/venv/bin/python -B /opt/weblink/notification-tools/scripts/test_notifications.py --env-file /etc/weblink/weblink.env sms
```

実送信には `--send` を付けます。SMS本文は非表示の対話入力、`--text-file` または `--text-stdin` で指定します。
電話番号を省略すれば非表示で入力します。引数はshell履歴等に残り得るため実宛先の対話入力も利用できます。
CLIのAPNsは既定100件までで、必要なら `--max-targets 1000` を指定します。
設定ファイルはrootまたは実行ユーザー所有の0600/0640にし、実値をGitへ入れません。
`source` 等のshell実行はせず、プロセス環境や元ファイルへ書き戻しません。

ローカルcloneでは、必ずリポジトリルートに移動してから、依存を入れたPythonで
`python scripts/test_notifications.py --help` を実行してください。
Macのホームディレクトリには `scripts/test_notifications.py` はありません。

## 検証

`tests/test_outbound_gateway_integration.py` は実際のOutBoundHandlerを起動し、
Dashboardのリクエスト生成から認証・送信許可・入力検証・OA/SMS送信処理を通します。
外部プロバイダー境界だけをモック化し、実通知を送らず検証します。
