# /out_boundと通知テスト

ダッシュボード・CLIの実送信は、nginxの `http://127.0.0.1:8080/out_bound` へ
通常の認証付きJSON POSTを行います。APNs・空電APIをテスト側から直接呼ぶ経路は削除しました。
受信認証、送信許可判定、入力検証、OA/SMS送信は稼働中のWebLinkアプリで処理します。

`id` と `password` は `/etc/weblink/weblink.env` の `WEBLINK_INBOUND_ID` /
`WEBLINK_INBOUND_PASSWORD` から読みます。値や本文をURL・監査ログへ保存しません。
HTTPで受け取ったAPI応答の公開項目だけを画面に表示します。

## SMS

既存のKクラス・mode=2を使用します。

```json
{"id":"CONFIGURED_ID","password":"CONFIGURED_PASSWORD","class":"K","mode":"2","body":"SMS本文","distribution_list":[{"number":"PHONE_NUMBER"}]}
```

`sendKaradenPush` が空電へ送信し、既存の `karaden_status` / `karaden_message_id` を返します。
API応答の `result=ok,response=ok` と空電の受付成功は別です。空電status=100のみ受付成功、
201等は受付失敗として表示します。実際の着信は端末で確認します。

## 加盟店OA通知

既存のAクラス・`TO_OA_MESSAGE` に、mode=2で `merchant_loginid` を指定する入力を追加しました。
注文IDを指定する従来のOA通知経路は維持します。

```json
{"id":"CONFIGURED_ID","password":"CONFIGURED_PASSWORD","class":"A","mode":"2","title":"TO_OA_MESSAGE","merchant_loginid":"MERCHANT_LOGIN_ID","body":"通知本文"}
```

`/out_bound` 内で加盟店を完全一致で1件に特定し、登録トークンと通知音を取得します。
従来のOA通知と同じ `asyncPushToiPad` / `pushMsgToiPad2` / OA資格情報で送信します。
加盟店loginid指定では、既存のOAテスト状態101010101010・注文ID空欄と指定本文を使います。
本番/開発環境の扱いも既存OA処理に従います。テスト画面から別の送信方式には切り替えません。

`recipient_fingerprint` は任意の宛先事前条件です。Dashboardは確認したトークン・通知音の
fingerprintを送信し、`/out_bound` でも一致を確認します。不一致や重複加盟店では送信前に拒否します。
空欄・重複トークンは除外し、上限は1,000件です。DBの書換えは行いません。

この入力の正常応答には `notification_target_count` を追加します。
既存のOA送信は非同期のため、API受付はAPNs受理・端末着信の確認ではありません。
DashboardはAPNsの個別受理件数を推測表示せず、API応答と非同期であることを表示します。

## 送信許可と起動

`WEBLINK_ENABLE_DELIVERY=0` の間はDashboardも通常のHTTP 503拒否を受けます。迂回しません。
今回のユーザー指示により、WebLink11は1へ変更して通常の送信処理を有効化します。
本番受信元・DNS/LBの切替や公開nginx候補の有効化は別の作業です。

再起動時はrootのアプリ用cronブロックから、次のコマンドで既存unitを起動します。

```cron
@reboot /usr/bin/systemctl start weblink.service
@reboot /usr/bin/systemctl start weblink-ops-dashboard.service
```

venv・専用ユーザー・JST等は各unitで維持し、Pythonをrootで直接二重起動しません。
登録には `scripts/install_weblink_app_cron.py --check-only` と本実行を使います。
既存の管理者cronを保持し、アプリ用ブロックだけを追加・更新します。
